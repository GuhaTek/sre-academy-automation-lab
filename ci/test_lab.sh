#!/usr/bin/env bash
# ci/test_lab.sh — end-to-end dry-run of the SRE Academy automation lab
# against a real `kind` cluster. Meant to run on a self-hosted ARC
# runner (needs real internet access for Docker Hub + Helm charts),
# not on a restricted sandbox.
#
# Exits non-zero on the first failed assertion, so this is safe to use
# as a CI gate.

set -euo pipefail
cd "$(dirname "$0")/.."

CLUSTER=sre-lab-ci
NAMESPACE=petclinic
OPS_NAMESPACE=ops

fail() {
  echo "FAIL: $1" >&2
  echo "--- diagnostics (pods across all namespaces) ---" >&2
  kubectl get pods -A -o wide || true
  echo "--- diagnostics (events, all namespaces, newest last) ---" >&2
  kubectl get events -A --sort-by=.lastTimestamp || true
  echo "--- diagnostics (crashing pod logs, kube-system + local-path-storage) ---" >&2
  for ns in kube-system local-path-storage; do
    for pod in $(kubectl get pods -n "$ns" -o jsonpath='{.items[*].metadata.name}' 2>/dev/null); do
      echo "--- logs: $ns/$pod (current) ---" >&2
      kubectl logs -n "$ns" "$pod" --tail=30 2>&1 || true
      echo "--- logs: $ns/$pod (previous, if crashed) ---" >&2
      kubectl logs -n "$ns" "$pod" --tail=30 --previous 2>&1 || true
    done
  done
  exit 1
}
pass() { echo "PASS: $1"; }

cleanup() {
  echo "--- tearing down ---"
  kind delete cluster --name "$CLUSTER" || true
}
trap cleanup EXIT

echo "--- 1. cluster ---"
kind create cluster --name "$CLUSTER"
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl patch deployment metrics-server -n kube-system --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
kubectl wait --for=condition=available --timeout=120s deployment/metrics-server -n kube-system \
  || fail "metrics-server did not become available"
pass "cluster up, metrics-server available"

echo "--- 2. sample app (real spring-petclinic, vendored manifests) ---"
kubectl create namespace "$NAMESPACE"
kubectl apply -f manifests/petclinic-db.yml
kubectl wait --for=condition=available --timeout=180s deployment/demo-db -n "$NAMESPACE" \
  || fail "demo-db (Postgres) did not become ready"
kubectl apply -f manifests/petclinic-app.yml
kubectl wait --for=condition=available --timeout=180s deployment/petclinic -n "$NAMESPACE" \
  || fail "petclinic deployment did not become ready (check readiness against /readyz)"
pass "sample app deployed (petclinic + demo-db)"

echo "--- 3. automation scripts (L6) ---"
cd scripts
pip install --break-system-packages -q -r requirements.txt

python scale.py "$NAMESPACE" petclinic 3 --dry-run | grep -q "Would scale" \
  || fail "scale.py --dry-run did not print expected output"
python scale.py "$NAMESPACE" petclinic 3 --apply
REPLICAS=$(kubectl get deployment petclinic -n "$NAMESPACE" -o jsonpath='{.spec.replicas}')
[ "$REPLICAS" = "3" ] || fail "scale.py --apply did not actually scale to 3 (got $REPLICAS)"
pass "scale.py dry-run and apply"

python restart_unhealthy_pods.py "$NAMESPACE" | grep -q "No unhealthy" \
  || fail "restart_unhealthy_pods.py behaved unexpectedly on a healthy namespace"
pass "restart_unhealthy_pods.py no-op on healthy pods"

python cleanup.py "$NAMESPACE" | grep -q "Nothing to clean up" \
  || fail "cleanup.py behaved unexpectedly on a clean namespace"
pass "cleanup.py no-op when nothing to clean"
cd ..

echo "--- 4. probes / CPU requests (L7.1) ---"
# Liveness/readiness already ship in petclinic-app.yml; this just adds
# the CPU requests HPA needs. Confirms the patch actually matches the
# real container name ("workload"), not a guessed one.
kubectl patch deployment petclinic -n "$NAMESPACE" --patch-file manifests/probes-patch.yaml \
  || fail "probes-patch.yaml failed to apply — check the container name matches petclinic-app.yml"
kubectl get deployment petclinic -n "$NAMESPACE" \
  -o jsonpath='{.spec.template.spec.containers[?(@.name=="workload")].resources.requests.cpu}' \
  | grep -q "100m" || fail "CPU request was not actually set on the workload container"
pass "probes-patch.yaml applied CPU requests to the correct container"

echo "--- 5. HPA + load generator (L7.2) ---"
kubectl apply -f manifests/hpa.yaml
kubectl get hpa petclinic-hpa -n "$NAMESPACE" || fail "HPA was not created"
pass "HPA applied"

kubectl apply -f manifests/load-generator.yaml
kubectl wait --for=condition=available --timeout=60s deployment/load-generator -n "$NAMESPACE" \
  || fail "load-generator did not become ready"
sleep 20
LOAD_POD=$(kubectl get pods -n "$NAMESPACE" -l app=load-generator -o jsonpath='{.items[0].metadata.name}')
LOGS=$(kubectl logs "$LOAD_POD" -n "$NAMESPACE" --tail=20)
echo "$LOGS"
echo "$LOGS" | grep -q "HTTP/.*200" \
  || fail "load-generator isn't getting HTTP 200s from the petclinic Service — check port/path (manifests/load-generator.yaml)"
kubectl delete -f manifests/load-generator.yaml
pass "load-generator reaches the petclinic Service and gets real 200s"

echo "--- 6. kube-prometheus-stack + remediator (L7.3) ---"
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm install kps prometheus-community/kube-prometheus-stack \
  -n "$NAMESPACE" --create-namespace \
  --set grafana.enabled=false \
  --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false \
  --wait --timeout 5m
kubectl get prometheusrules -n "$NAMESPACE" -o yaml | grep -q KubePodNotReady \
  || fail "KubePodNotReady default rule not found — kube-prometheus-stack version mismatch?"
pass "kube-prometheus-stack installed, KubePodNotReady rule present"

docker build -f webhook/Dockerfile -t remediator:ci .
kind load docker-image remediator:ci --name "$CLUSTER"
sed 's/remediator:lab/remediator:ci/' manifests/remediator-deployment.yaml | kubectl apply -f -
kubectl apply -f manifests/alertmanager-remediation-route.yaml
kubectl wait --for=condition=available --timeout=120s deployment/remediator -n "$OPS_NAMESPACE" \
  || fail "remediator deployment did not become ready"
pass "remediator webhook deployed"

echo "--- 7. remediator in-cluster credential fix (the bug this CI exists to catch) ---"
kubectl exec -n "$OPS_NAMESPACE" deploy/remediator -- \
  python restart_unhealthy_pods.py "$NAMESPACE" \
  || fail "restart_unhealthy_pods.py failed when run from inside the remediator Pod (in-cluster config not working)"
pass "restart_unhealthy_pods.py runs successfully in-cluster (service account auth works)"

echo "=== ALL CHECKS PASSED ==="
