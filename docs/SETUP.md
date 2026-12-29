# SRE Academy — Automation Lab (L6–L7) Setup Guide

Local-laptop version: kind (Kubernetes in Docker), Windows + Ubuntu,
Spring PetClinic as the sample app.

This is the instructor-facing doc — decisions, rationale, and known gaps
before a real session. For a clean, step-by-step runbook to hand to
trainees (no caveats, just the commands), use
[QUICKSTART.md](QUICKSTART.md) instead.

UPDATE (Dec 29): Ganesh confirmed this track needs an actual Kubernetes
cluster — "kind or something else" — not docker-compose and not plain
native-Linux processes. Dharsan's observability track (branch
`sre-otel-production-linux`) has since moved to native Linux with no
Docker and no Kubernetes at all, so the two tracks are now confirmed
as separate environments by design, not an open question: this track
runs its own standalone `kind` cluster, decoupled from whatever
Dharsan's track does. This lab's alerting (L7.3) is SELF-CONTAINED —
its own minimal Prometheus/Alertmanager/kube-state-metrics, installed
by this track, independent of Dharsan's stack either way.

IMPORTANT: Ganesh linked `github.com/spring-projects/spring-petclinic` —
the single-module MONOLITH (one app, one Deployment), not the separate
`spring-petclinic-microservices` repo. Everything below targets the
monolith. There is no vets-service/customers-service/api-gateway to
choose between — just one Deployment, named `petclinic` throughout
these files.

## How the Pieces Fit Together

Everything here runs as Pods inside one standalone `kind` cluster — not
as host processes like Dharsan's native-Linux observability track, so
nothing is reachable on `localhost` directly; use `kubectl port-forward`
(or `kubectl exec`) for anything you need to reach from outside the
cluster.

| Component | Namespace / Service | Role in This Lab |
|---|---|---|
| PetClinic | `petclinic` / Service port `80` → container `8080` | Sample Java monolith app, scaled and probed by L6–L7. |
| Postgres (`demo-db`) | `petclinic`, internal only | Backing store PetClinic needs to pass readiness. |
| metrics-server | `kube-system`, no user-facing port | Feeds `kubectl top` and the HPA (step 6). |
| kube-prometheus-stack (Prometheus) | `petclinic` / Service `kps-kube-prometheus-stack-prometheus:9090` | Scrapes cluster/app metrics, evaluates the `KubePodNotReady` alert rule. |
| kube-prometheus-stack (Alertmanager) | `petclinic` / Service `kps-kube-prometheus-stack-alertmanager:9093` | Routes the pod-not-ready alert to the remediator webhook. |
| Remediator webhook | `ops` / Service port `8080` | Receives the Alertmanager alert, runs `restart_unhealthy_pods.py` in-cluster (L7.3). |

Grafana is deliberately **not** installed here (`grafana.enabled=false`)
— that's Dharsan's observability track's scope, not this one's.

## Still open — do not hand this to trainees until these are closed

1. **Ganesh's webhook decision** — `webhook/remediator.py` is built and
   ready regardless of his answer. If he says he's providing one instead,
   just skip the `manifests/remediator-deployment.yaml` step below.
2. **Laptop RAM** — PetClinic + Postgres + our own
   Prometheus/Alertmanager/kube-state-metrics (step 3 below) is heavier
   than a single app would be; reasonable on an 8GB+ laptop but worth
   confirming on the actual trainee machines beforehand.
3. **`dsyer/petclinic` is a third-party image** — step 2 below now uses
   the upstream repo's own `k8s/petclinic.yml`, which pulls a public
   Docker Hub image (untagged = `latest`) maintained by a Spring
   engineer, not something this track builds or controls. Fine for a
   lab, but pin a digest beforehand if you want the session to be
   reproducible regardless of what's on Docker Hub that day.
4. **kind on Windows** — needs Docker Desktop with the WSL2 backend;
   trainees run `kind` commands from inside a WSL2 shell (not plain
   PowerShell) so it talks to the same Docker engine.

## 1. Cluster

```
kind create cluster --name sre-lab
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
# kind's nodes use self-signed kubelet certs; metrics-server needs this patch to scrape them:
kubectl patch deployment metrics-server -n kube-system --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
```

Windows: run this inside a WSL2 shell with Docker Desktop's WSL2
backend enabled (`kind` needs the same Docker engine WSL2 and
PowerShell would otherwise see differently).
Ubuntu: works natively with Docker installed.

Verify:
```
kubectl get nodes
kubectl top nodes       # confirms metrics-server is actually working, not just installed (allow ~1 min after patching)
```

## 2. Sample app — spring-petclinic (the monolith)

The repo's own `k8s/` folder already has a ready-to-apply Deployment +
Service, using a public pre-built image (`dsyer/petclinic`) — no build
step needed. Vendored here (with `namespace: petclinic` added) as
`manifests/petclinic-db.yml` and `manifests/petclinic-app.yml`:

```
kubectl create namespace petclinic
kubectl apply -f ../manifests/petclinic-db.yml
kubectl apply -f ../manifests/petclinic-app.yml
```

The app needs Postgres (`petclinic-db.yml`) to pass its readiness
check — apply both, then confirm both pods reach Running:
```
kubectl get pods -n petclinic -w
```

Note the app's container is named `workload`, not `petclinic` —
matters for `manifests/probes-patch.yaml` below, which patches it by
name.

## 3. This track's own Prometheus + Alertmanager (self-contained, not Dharsan's)

Only what L7.3 needs to detect pod-not-ready state: Prometheus,
Alertmanager, and kube-state-metrics (the piece that actually watches
Kubernetes pod status — a docker-compose Prometheus wouldn't have this
unless separately wired up, so this track installs it directly rather
than depending on Dharsan's stack).

```
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm install kps prometheus-community/kube-prometheus-stack \
  -n petclinic --create-namespace \
  --set grafana.enabled=false \
  --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false
```

`grafana.enabled=false` because this track doesn't need dashboards —
Dharsan's observability track owns that. Release name `kps` here is
now something WE control, so `manifests/alertmanager-remediation-route.yaml`
(which expects release label `kps`) is accurate as shipped, not a guess
about someone else's install.

Confirm `KubePodNotReady` exists as a default rule:
```
kubectl get prometheusrules -n petclinic -o yaml | grep -A2 KubePodNotReady
```

Note: Ganesh also pointed Dharsan at Grafana Faro (frontend/browser-side
observability — real user monitoring, not server metrics). That's his
scope, unrelated to this track.

## 4. Automation scripts

```
cd scripts
pip install -r requirements.txt

python scale.py petclinic petclinic 3 --dry-run
python scale.py petclinic petclinic 3 --apply

python restart_unhealthy_pods.py petclinic                 # dry-run by default
python restart_unhealthy_pods.py petclinic --apply

python cleanup.py petclinic                                  # dry-run by default
python cleanup.py petclinic --apply
```

## 5. Probes (L7.1)

The app's liveness/readiness probes (`/livez`, `/readyz`) already ship
in `manifests/petclinic-app.yml` from step 2 — nothing to add there.
This step adds the CPU requests the HPA (L7.2) needs, then demonstrates
the break/recover cycle:

```
kubectl patch deployment petclinic -n petclinic --patch-file ../manifests/probes-patch.yaml
kubectl exec -n petclinic <pod> -- kill -STOP 1      # hang it
kubectl describe pod -n petclinic <pod>               # watch readiness fail, then liveness, then a restart
```

## 6. HPA + load test (L7.2)

```
kubectl apply -f ../manifests/hpa.yaml
kubectl apply -f ../manifests/load-generator.yaml
kubectl get hpa -n petclinic -w                        # watch replicas climb toward 6
kubectl delete -f ../manifests/load-generator.yaml     # stop load, watch it fall back to 2 after ~5 min
```

## 7. Alert-to-remediation webhook (L7.3)

```
cd ../webhook
docker build -f Dockerfile -t remediator:lab ..
kind load docker-image remediator:lab --name sre-lab
kubectl apply -f ../manifests/remediator-deployment.yaml
kubectl apply -f ../manifests/alertmanager-remediation-route.yaml
```

Trigger it by hanging a pod (step 5) and watching:
```
kubectl logs -n ops deploy/remediator -f
```
You should see: alert received → remediation action taken → a second
alert for the same deployment inside 10 minutes logged as
`skipped_cooldown`.

## Known limitations

- **Verified 2026-12-29, end-to-end, on a real `arc-dev` ARC runner**:
  `ci/test_lab.sh` now runs clean through all 7 sections against a real
  `kind` cluster — `.github/workflows/dry-run.yml` run
  [52502477518](https://github.com/GuhaTek/sre-academy-labs/actions/runs/52502477518)
  is the proof (cluster + metrics-server, PetClinic + Postgres, all three
  scripts, probes/CPU patch, HPA + load test, kube-prometheus-stack, and
  the remediator's in-cluster credentials all passed for real — not just
  syntax/YAML-checked). Getting there required fixing several real bugs
  along the way, all on `main` now:
  - `kind`/`kubectl` install failed writing directly to `/usr/local/bin`
    under the runner's unprivileged user — fixed via download-to-`/tmp` +
    `sudo install`.
  - The known shared-`arc-dev`-runner inotify/fd contention issue
    (`kube-proxy`/`local-path-provisioner` crash with "too many open
    files," same as `GuhaTek/gt-dev-vault`'s CI) — mitigated with scoped
    container pruning + a bounded retry around cluster creation.
  - `scale.py`/`restart_unhealthy_pods.py`/`cleanup.py`'s `load_client()`
    tried in-cluster config first, which silently targeted the wrong
    cluster when run directly in CI (an ARC runner job is itself a Pod,
    so it always has its own incidental ServiceAccount token) — flipped
    to kubeconfig-first, in-cluster fallback only.
  - Several `grep -q` checks raced against `set -o pipefail` (a match
    found early could SIGPIPE a still-writing producer, and pipefail
    would report that SIGPIPE as the check's failure even though the
    match was real) — fixed by capturing output into a variable before
    grepping it.
  - The in-cluster-credentials verification step exec'd the wrong path
    for `restart_unhealthy_pods.py` inside the remediator Pod (the
    Dockerfile nests it under `scripts/`, not flat) — fixed to use the
    same `$RESTART_SCRIPT` env var `remediator.py` itself reads.
- `manifests/alertmanager-remediation-route.yaml` targets this track's
  own self-installed kube-prometheus-stack (release `kps`), which is
  correct now that the two tracks are confirmed separate environments.
- kube-state-metrics' exact label/metric names for "pod not ready" were
  NOT separately re-verified against `alertmanager-remediation-route.yaml`'s
  rule during the 2026-12-29 run (that run only confirmed the *default*
  `KubePodNotReady` rule from kube-prometheus-stack itself, not the
  lab-override rule's actual alert-firing behavior end-to-end). Confirm
  `kubectl get prometheusrules -n petclinic` against the override rule
  before a real training session.
- Whether PID 1 inside the `dsyer/petclinic` image is the JVM itself or a
  shell wrapper is still unverified — affects the `kill -STOP 1` demo in
  step 5. Check with `kubectl exec -n petclinic <pod> -- ps aux` first.
- `dsyer/petclinic` is still a third-party, untagged (`latest`) image —
  pin a digest if you want the session reproducible regardless of what's
  on Docker Hub that day.
