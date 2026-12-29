# SRE Academy — Automation Lab (L6–L7) Quickstart

Hands-on runbook to install, wire up, and run the Spring PetClinic + `kind`
automation lab (scaling, self-healing, HPA, alert-to-remediation).

> **Overview:** You run Spring PetClinic inside a standalone `kind`
> (Kubernetes-in-Docker) cluster, alongside a self-contained
> Prometheus + Alertmanager stack and a webhook that auto-restarts
> unhealthy pods. No shared cluster, no dependency on any other track.

## Components at a Glance

| Component | Where it runs | Role |
|---|---|---|
| PetClinic | `petclinic` namespace, Service port `80` → `8080` | Sample Java app under test |
| Postgres | `petclinic` namespace, internal only | Backing DB PetClinic needs |
| metrics-server | `kube-system` | Powers `kubectl top` + the HPA |
| Prometheus / Alertmanager | `petclinic` namespace (`kps-*` services) | Detects pod-not-ready, fires alerts |
| Remediator webhook | `ops` namespace, Service port `8080` | Auto-restarts unhealthy pods on alert |

## Step 1: Install Prerequisites

```
# Ubuntu — works natively
# Windows — Docker Desktop with the WSL2 backend; run everything below
#           from inside a WSL2 shell, not plain PowerShell
```

**Docker** — install Docker Desktop (Windows/macOS) or Docker Engine
(Ubuntu) yourself; this is a GUI installer step, not scriptable here.
On Windows, make sure WSL2 integration is enabled for your distro in
Docker Desktop's settings.

**kind** (v0.25.0 — matching the version this lab's CI is pinned to and
validated against):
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

## Step 2: Get the Lab Files

```
git clone https://github.com/GuhaTek/sre-academy-labs.git
cd sre-academy-labs
```

## Step 3: Create the Cluster

```
kind create cluster --name sre-lab
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml

# kind's nodes use self-signed kubelet certs — metrics-server needs this patch to scrape them:
kubectl patch deployment metrics-server -n kube-system --type=json -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
```

Verify:
```
kubectl get nodes
kubectl top nodes       # confirms metrics-server is actually working (allow ~1 min)
```

## Step 4: Deploy the Sample App

```
kubectl create namespace petclinic
kubectl apply -f manifests/petclinic-db.yml
kubectl apply -f manifests/petclinic-app.yml
kubectl get pods -n petclinic -w     # wait for both to reach Running
```

## Step 5: Install Prometheus + Alertmanager

```
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm install kps prometheus-community/kube-prometheus-stack -n petclinic --create-namespace --set grafana.enabled=false --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false
```

Confirm the default `KubePodNotReady` rule exists:
```
kubectl get prometheusrules -n petclinic -o yaml | grep -A2 KubePodNotReady
```

## Step 6: Run the Automation Scripts

```
cd scripts
pip install -r requirements.txt

python3 scale.py petclinic petclinic 3 --dry-run
python3 scale.py petclinic petclinic 3 --apply

python3 restart_unhealthy_pods.py petclinic        # dry-run by default
python3 restart_unhealthy_pods.py petclinic --apply

python3 cleanup.py petclinic                        # dry-run by default
python3 cleanup.py petclinic --apply
cd ..
```
(Ubuntu/WSL2 ships only `python3`, not a `python` symlink.)

## Step 7: Probes — Break and Recover

```
kubectl patch deployment petclinic -n petclinic --patch-file manifests/probes-patch.yaml
kubectl get pods -n petclinic -w     # wait for the rollout — the patch adds a startupProbe
                                      # that needs up to 3 min under the new CPU limit
```

To simulate an unhealthy pod, pick one:

```
# Option A — simplest, shows ReplicaSet self-healing:
kubectl delete pod -n petclinic <pod>
kubectl get pods -n petclinic -w

# Option B — breaks the real Postgres dependency instead of the process,
# so readiness fails (and stays failed) without the pod ever restarting:
kubectl scale deployment demo-db -n petclinic --replicas=0
kubectl describe pod -n petclinic <pod>      # watch readiness fail
kubectl scale deployment demo-db -n petclinic --replicas=1   # recover
```
(`kubectl exec ... kill -STOP 1` does **not** work here — the Linux kernel
silently drops any signal a container's PID 1 hasn't installed a handler
for, except SIGKILL, and SIGSTOP can never be handled by any process. This
is universal, not image- or OS-specific.)

## Step 8: HPA + Load Test

```
kubectl apply -f manifests/hpa.yaml
kubectl apply -f manifests/load-generator.yaml
kubectl get hpa -n petclinic -w                     # watch replicas climb toward 6
kubectl delete -f manifests/load-generator.yaml     # stop load, watch it fall back to 2 after ~5 min
```

## Step 9: Alert-to-Remediation Webhook

```
cd webhook
docker build -f Dockerfile -t remediator:lab ..
kind load docker-image remediator:lab --name sre-lab
cd ..
kubectl apply -f manifests/remediator-deployment.yaml
kubectl apply -f manifests/alertmanager-remediation-route.yaml
```

## Step 10: Trigger and Verify End-to-End

`restart_unhealthy_pods.py` only ever acts on a crash-looping or
sustained-NotReady-while-Running pod — not a pod stuck `Pending` on a
scheduling constraint, since restarting it wouldn't fix that. Create a
real crash-looping pod so there's something to actually remediate:

```
kubectl create deployment crash-test --image=busybox -n petclinic -- sh -c "exit 1"
kubectl get pods -n petclinic -l app=crash-test -w     # watch it hit CrashLoopBackOff
```

Then watch the remediator react (allow 1-3 minutes for the alert's
`for: 1m` plus evaluation lag):

```
kubectl logs -n ops deploy/remediator -f
```

You should see: alert received → remediation action taken
(`result=APPLIED`) → a second alert within 10 minutes for the same
source logged as a cooldown skip.

Clean up the test deployment afterward:
```
kubectl delete deployment crash-test -n petclinic
```

## Step 11: Cleanup

```
kind delete cluster --name sre-lab
```
