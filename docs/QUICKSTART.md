# SRE Academy - Automation Lab (L6-L7) Quickstart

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

**Docker**

*Ubuntu (native, or inside WSL2 without Docker Desktop):*
```
curl -fsSL https://get.docker.com -o get-docker.sh
sudo sh get-docker.sh
sudo usermod -aG docker $USER
newgrp docker
docker run hello-world
```

*Windows + WSL2 (using Docker Desktop):* this one step is a GUI
installer, not scriptable:
1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/)
   on Windows (not inside WSL2).
2. Open Docker Desktop -> Settings -> Resources -> WSL Integration ->
   enable integration for your distro.
3. Run everything else in this guide from inside a WSL2 shell, not
   plain PowerShell.
4. Confirm from WSL2: `docker run hello-world`.

**kind** (v0.25.0 - matching the version this lab's CI is pinned to and
validated against):
```
[ $(uname -m) = x86_64 ] && curl -Lo ./kind https://kind.sigs.k8s.io/dl/v0.25.0/kind-linux-amd64
[ $(uname -m) = aarch64 ] && curl -Lo ./kind https://kind.sigs.k8s.io/dl/v0.25.0/kind-linux-arm64
chmod +x ./kind
sudo mv ./kind /usr/local/bin/kind
```

**kubectl**:
```
K8S_VERSION=$(curl -L -s https://dl.k8s.io/release/stable.txt)
curl -LO "https://dl.k8s.io/release/${K8S_VERSION}/bin/linux/amd64/kubectl"
chmod +x ./kubectl
sudo mv ./kubectl /usr/local/bin/kubectl
```
(ARM64: swap `linux/amd64` for `linux/arm64` in the URL above.)

**helm**:
```
curl https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
```
This script looks up the latest release and verifies a checksum before
installing - it can take a minute or two with no output. Let it finish;
don't Ctrl+C unless it's been stuck for several minutes.

**Python 3.12+** - Ubuntu/WSL2 usually ships this already; if not,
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
git clone https://github.com/GuhaTek/sre-academy-automation-lab.git
cd sre-academy-automation-lab
```

## Step 3: Create the Cluster

```
kind create cluster --name sre-lab
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
```
If this command looks split across two lines after you paste it, join
them into one unbroken line before running it.

```
# kind's nodes use self-signed kubelet certs - metrics-server needs this patch to scrape them:
cat > metrics-patch.json <<'EOF'
[
  {
    "op": "add",
    "path": "/spec/template/spec/containers/0/args/-",
    "value": "--kubelet-insecure-tls"
  }
]
EOF
kubectl patch deployment metrics-server -n kube-system \
  --type=json --patch-file=metrics-patch.json
```

Verify:
```
kubectl get nodes
kubectl get deployment metrics-server -n kube-system
kubectl top nodes
```
1 node is expected (single-node `kind` cluster). `get deployment`
showing `READY 1/1` confirms the patch applied. `top nodes` may print
`error: metrics not available yet` for up to ~1 min - normal, just
re-run it; past ~2 min, check `kubectl get pods -n kube-system` for a
crashing/pending `metrics-server` pod.

## Step 4: Deploy the Sample App

```
kubectl create namespace petclinic
kubectl apply -f manifests/petclinic-db.yml
kubectl apply -f manifests/petclinic-app.yml
kubectl get pods -n petclinic -w     # wait for both to reach Running
```

Patch in the `startupProbe` fix now, before scaling to multiple
replicas in Step 6. The app's CPU limit throttles JVM boot past the
default 30s liveness grace period - scaling first would create new
replicas from the unpatched spec, which crash-loop under the extra CPU
contention and only recover unpredictably (if ever) via Kubernetes'
own backoff retries, since a running pod never gets retrofitted with
the fixed spec:
```
kubectl patch deployment petclinic -n petclinic --patch-file manifests/probes-patch.yaml
kubectl get pods -n petclinic -w     # wait for the rollout - the patch adds a startupProbe
                                      # that needs up to 5 min under the new CPU limit
```

## Step 5: Install Prometheus + Alertmanager

```
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm install kps prometheus-community/kube-prometheus-stack \
  -n petclinic --create-namespace \
  --set grafana.enabled=false \
  --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false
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
```

Watch the 2 new replicas come up before continuing:
```
kubectl get pods -n petclinic -w
```
`0/1 Running` with 0 restarts for a couple minutes is normal under the
CPU limit (5-min budget, see Step 4) - only an issue if restarts climb
or it hits `CrashLoopBackOff`. Optional: `kubectl get rs -n petclinic`
shows the same rollout by ReplicaSet; done once the old one reads
`0 0 0`. Continue once all 3 pods show `1/1 Running`:

```
python3 restart_unhealthy_pods.py petclinic        # dry-run by default
python3 restart_unhealthy_pods.py petclinic --apply

python3 cleanup.py petclinic                        # dry-run by default
python3 cleanup.py petclinic --apply
cd ..
```
(Ubuntu/WSL2 ships only `python3`, not a `python` symlink.)

## Step 7: Break and Recover

The `startupProbe` patch was already applied back in Step 4. Pick a
petclinic pod name below first - not `demo-db`, which neither option
targets directly - then pick an option:
```
kubectl get pods -n petclinic -l app=petclinic
```

```
# Option A - simplest, shows ReplicaSet self-healing:
kubectl delete pod -n petclinic <petclinic-pod-name>
kubectl get pods -n petclinic -w

# Option B - breaks the real Postgres dependency instead of the process,
# so readiness fails (and stays failed) without the pod ever restarting:
kubectl scale deployment demo-db -n petclinic --replicas=0
kubectl describe pod -n petclinic <petclinic-pod-name>   # watch readiness fail
kubectl scale deployment demo-db -n petclinic --replicas=1   # recover
```
In Option B's Events, look for `Readiness probe failed .../readyz` -
that's what it's demonstrating. Other probe warnings around the same
time are expected too, as long as `Restart Count` doesn't climb.

(`kubectl exec ... kill -STOP 1` does **not** work here - the Linux kernel
silently drops any signal a container's PID 1 hasn't installed a handler
for, except SIGKILL, and SIGSTOP can never be handled by any process. This
is universal, not image- or OS-specific.)

## Step 8: HPA + Load Test

These commands need to run from the repo root, not from `scripts/`.
Step 6 already ended with `cd ..`, but check first - running `cd ..`
again if you're already at the root will take you one level too far:
```
ls manifests          # if this errors, you're in the wrong directory - run: cd ..
```

```
kubectl apply -f manifests/hpa.yaml
kubectl apply -f manifests/load-generator.yaml
kubectl get hpa -n petclinic -w                     # watch replicas climb toward 6
kubectl delete -f manifests/load-generator.yaml     # stop load, then watch it fall back to 2
```
CPU drops fast after deleting the load generator, but `REPLICAS` can
stay at 6 for **~10 minutes** before stepping down (6 -> 3 -> 2, not
straight to 2) - the HPA's 5-min downscale stabilization window plus
its sync delay, not a stuck state.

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
sustained-NotReady-while-Running pod - not a pod stuck `Pending` on a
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
