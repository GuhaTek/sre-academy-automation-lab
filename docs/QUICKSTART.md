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

# You'll need: Docker, kind, kubectl, helm, Python 3.12+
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
kubectl patch deployment metrics-server -n kube-system --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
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

python scale.py petclinic petclinic 3 --dry-run
python scale.py petclinic petclinic 3 --apply

python restart_unhealthy_pods.py petclinic        # dry-run by default
python restart_unhealthy_pods.py petclinic --apply

python cleanup.py petclinic                        # dry-run by default
python cleanup.py petclinic --apply
cd ..
```

## Step 7: Probes — Break and Recover

```
kubectl patch deployment petclinic -n petclinic --patch-file manifests/probes-patch.yaml
kubectl exec -n petclinic <pod> -- kill -STOP 1    # hang it
kubectl describe pod -n petclinic <pod>             # watch readiness fail, then liveness, then a restart
```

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

```
# Hang a pod again (Step 7), then watch the remediator react:
kubectl logs -n ops deploy/remediator -f
```

You should see: alert received → remediation action taken → a second
alert for the same deployment inside 10 minutes logged as
`skipped_cooldown`.

## Step 11: Cleanup

```
kind delete cluster --name sre-lab
```
