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

## 0. Prerequisites

Trainees previously had to go find install instructions for `kind`,
`kubectl`, and `helm` themselves — this section exists so QUICKSTART.md
(and this doc) are self-contained.

**Docker** — install Docker Desktop (Windows/macOS) or Docker Engine
(Ubuntu) manually; GUI installer step, not scriptable. On Windows,
enable WSL2 integration for your distro in Docker Desktop's settings.

**kind** (v0.25.0 — matching the version pinned and sha256-verified in
`.github/workflows/dry-run.yml`, so trainee laptops match CI):
```
[ $(uname -m) = x86_64 ] && curl -Lo ./kind https://github.com/kubernetes-sigs/kind/releases/download/v0.25.0/kind-linux-amd64
[ $(uname -m) = aarch64 ] && curl -Lo ./kind https://github.com/kubernetes-sigs/kind/releases/download/v0.25.0/kind-linux-arm64
chmod +x ./kind
sudo mv ./kind /usr/local/bin/kind
```

**kubectl**:
```
curl -LO "https://dl.k8s.io/release/$(curl -L -s https://dl.k8s.io/release/stable.txt)/bin/linux/amd64/kubectl"
chmod +x ./kubectl
sudo mv ./kubectl /usr/local/bin/kubectl
```
(ARM64: swap `linux/amd64` for `linux/arm64` in the URL above.)

**helm**:
```
curl https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
```

**Python 3.12+** — Ubuntu/WSL2 usually ships this already; if not,
`sudo apt install python3 python3-pip`.

Confirm everything installed correctly:
```
docker --version
kind version
kubectl version --client
helm version
python3 --version
```

## 1. Cluster

```
kind create cluster --name sre-lab
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
# kind's nodes use self-signed kubelet certs; metrics-server needs this patch to scrape them:
kubectl patch deployment metrics-server -n kube-system --type=json -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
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
helm install kps prometheus-community/kube-prometheus-stack -n petclinic --create-namespace --set grafana.enabled=false --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false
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

python3 scale.py petclinic petclinic 3 --dry-run
python3 scale.py petclinic petclinic 3 --apply

python3 restart_unhealthy_pods.py petclinic                 # dry-run by default
python3 restart_unhealthy_pods.py petclinic --apply

python3 cleanup.py petclinic                                  # dry-run by default
python3 cleanup.py petclinic --apply
```
(Ubuntu/WSL2 ships only `python3`, not a `python` symlink.)

## 5. Probes (L7.1)

The app's liveness/readiness probes (`/livez`, `/readyz`) already ship
in `manifests/petclinic-app.yml` from step 2 — nothing to add there.
This step adds the CPU requests the HPA (L7.2) needs, and a
`startupProbe` to cover the slow JVM startup that CPU limit causes
(confirmed on a real run — see Known limitations), then demonstrates
the break/recover cycle:

```
kubectl patch deployment petclinic -n petclinic --patch-file ../manifests/probes-patch.yaml
kubectl get pods -n petclinic -w     # wait for the rollout, up to 3 min per pod
```

`kubectl exec ... kill -STOP 1` does **not** work to hang the process —
confirmed on a real run (see Known limitations) that this is a universal
Linux kernel behavior, not specific to this image. Use one of these
instead:
```
# Option A — simplest, shows ReplicaSet self-healing:
kubectl delete pod -n petclinic <pod>

# Option B — breaks the real Postgres dependency instead of the process,
# so readiness fails (and stays failed) without the pod ever restarting:
kubectl scale deployment demo-db -n petclinic --replicas=0
kubectl describe pod -n petclinic <pod>      # watch readiness fail
kubectl scale deployment demo-db -n petclinic --replicas=1   # recover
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

`restart_unhealthy_pods.py` only ever acts on a crash-looping or
sustained-NotReady-while-Running pod, not one stuck `Pending` on a
scheduling constraint (restarting that wouldn't fix anything). Trigger
it with a real crash-looping pod:
```
kubectl create deployment crash-test --image=busybox -n petclinic -- sh -c "exit 1"
kubectl get pods -n petclinic -l app=crash-test -w     # watch it hit CrashLoopBackOff
kubectl logs -n ops deploy/remediator -f
```
You should see: alert received → remediation action taken
(`result=APPLIED`) → a second alert for the same source inside 10
minutes logged as a cooldown skip. Clean up afterward:
```
kubectl delete deployment crash-test -n petclinic
```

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
- **Verified 2026-12-29, end-to-end, on a real trainee's Windows 11 +
  WSL2 (Docker Desktop) laptop** — the first full run outside CI. Found
  and fixed several more real bugs beyond the CI run above, all on
  `main` now:
  - PID 1 inside a container (the "init" of its PID namespace) has any
    signal it hasn't installed a handler for silently dropped by the
    Linux kernel, except SIGKILL — and SIGSTOP can never be handled by
    any process, so it's always discarded. Confirmed this is universal
    (not JVM- or image-specific) by reproducing it against a plain
    `busybox sleep` run as PID 1. The step-5 `kill -STOP 1` demo as
    originally written cannot work for this app (or any single-process
    container with no `tini`/`dumb-init` wrapper); step 5 above now uses
    `kubectl delete pod` or scaling down the DB dependency instead.
  - The CPU `limits.cpu: 250m` added by `probes-patch.yaml` throttled
    JVM startup hard enough that new pods never finished starting within
    the existing liveness probe's 30s grace window, crash-looping
    forever. Fixed with a `startupProbe` (see `probes-patch.yaml`).
  - `manifests/alertmanager-remediation-route.yaml`'s lab-override
    `KubePodNotReady` rule matched pod *phase* only
    (`Pending|Unknown|Failed`), which a `Running`-but-unready pod never
    enters — while `restart_unhealthy_pods.py` only ever acts on
    crash-looping or sustained-NotReady-while-Running pods, never on a
    `Pending` one. These two conditions never overlapped, so no scenario
    could ever show a real remediation action end-to-end. Fixed by ORing
    in a check against the pod's actual `Ready` condition. Confirmed
    working after the fix: alert fired, webhook called, and the
    remediator actually restarted a crash-looping test pod
    (`result=APPLIED`), with the 10-minute cooldown also confirmed
    independently per alert source.
  - `python` isn't on PATH on stock Ubuntu/WSL2, only `python3` — all
    script invocations in this doc and `QUICKSTART.md` now use `python3`.
  - A PDF-rendering bug (CSS line-wrapping dropping a hyphen at the wrap
    point) caused several copy-pasted commands from the trainee PDF to
    silently corrupt in two different ways — fixed in the PDF build, not
    in this repo, but noted here since it caused real confusion during
    this run.
- PID 1 inside the `dsyer/petclinic` image is confirmed to be the JVM
  itself (`java org.springframework.boot.loader.launch.JarLauncher`),
  not a shell wrapper — verified via `ps aux` during the WSL2 run above.
- `dsyer/petclinic` is still a third-party, untagged (`latest`) image —
  pin a digest if you want the session reproducible regardless of what's
  on Docker Hub that day.
