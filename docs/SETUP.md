# SRE Academy — Automation Lab (L6–L7) Setup Guide

Local-laptop version: kind (Kubernetes in Docker), Windows + Ubuntu,
Spring PetClinic as the sample app.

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

## Known limitations of this draft

- None of this has been run against a real `kind` cluster yet (this
  sandbox can't reach Docker Hub, so `ci/test_lab.sh` hasn't been
  cluster-tested here either) — it's been syntax/YAML-checked only.
  Run `ci/test_lab.sh` on a real machine (or via the ARC-runner CI
  workflow) end-to-end before the actual training session.
- `ci/test_lab.sh` currently still stands in `nginx` for the app in
  one spot — update it to use `manifests/petclinic-db.yml` +
  `manifests/petclinic-app.yml` (now that those exist) before relying
  on it as a full pre-training gate.
- `manifests/alertmanager-remediation-route.yaml` targets this track's
  own self-installed kube-prometheus-stack (release `kps`), which is
  correct now that the two tracks are confirmed separate environments.
- Haven't verified kube-state-metrics' exact label/metric names for
  "pod not ready" match 1:1 with what the PrometheusRule in
  `alertmanager-remediation-route.yaml` expects — kube-prometheus-stack
  versions vary here. Check `kubectl get prometheusrules -n petclinic`
  against the actual installed version before trusting the lab-override
  rule as written.
