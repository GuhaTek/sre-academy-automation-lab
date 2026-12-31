#!/usr/bin/env bash
# ci/test_lab.sh - end-to-end dry-run of the SRE Academy automation lab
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
# Shared arc-dev runner host, known issue (same as GuhaTek/gt-dev-vault's
# kind-integration-test.yml): kube-proxy/local-path-provisioner can crash with
# "too many open files" (inotify watch exhaustion) under host contention from
# concurrent kind-in-Docker jobs. The real fix needs fs.inotify.max_user_*
# raised on the ARC runner pod spec itself (infra-owned, not available from
# here) - sysctl -w from inside the job fails with "Read-only file system".
# Mitigate what's actually in our control: free up fds/watches left by a
# previous run of this same job (scoped to our own cluster name so we don't
# touch other concurrent jobs' containers on the shared host), and retry
# cluster creation a few times since the contention is timing-dependent, not
# a fixed failure.
docker container prune -f --filter "label=io.x-k8s.kind.cluster=${CLUSTER}" || true

create_stable_cluster() {
  local attempt
  for attempt in 1 2 3; do
    echo "cluster creation attempt ${attempt}/3"
    kind delete cluster --name "$CLUSTER" >/dev/null 2>&1 || true
    kind create cluster --name "$CLUSTER"
    echo "waiting 15s for kube-proxy/coredns to stabilize before trusting this attempt..."
    sleep 15
    local restarts
    restarts=$(kubectl get pods -n kube-system -l k8s-app=kube-proxy \
      -o jsonpath='{.items[*].status.containerStatuses[*].restartCount}' 2>/dev/null || echo "999")
    if [ -n "$restarts" ] && [ "$(echo "$restarts" | tr ' ' '\n' | sort -rn | head -1)" -le 1 ] \
      && kubectl wait --for=condition=Ready node --all --timeout=30s >/dev/null 2>&1; then
      echo "cluster stable on attempt ${attempt}"
      return 0
    fi
    echo "cluster unstable on attempt ${attempt} (kube-proxy restarts: ${restarts:-unknown}) - recreating"
  done
  return 1
}

create_stable_cluster \
  || fail "kind cluster did not stabilize after 3 attempts (shared arc-dev runner host contention - see comment above)"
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

SCALE_OUT=$(python scale.py "$NAMESPACE" petclinic 3 --dry-run)
echo "$SCALE_OUT"
grep -q "Would scale" <<< "$SCALE_OUT" \
  || fail "scale.py --dry-run did not print expected output"
python scale.py "$NAMESPACE" petclinic 3 --apply
REPLICAS=$(kubectl get deployment petclinic -n "$NAMESPACE" -o jsonpath='{.spec.replicas}')
[ "$REPLICAS" = "3" ] || fail "scale.py --apply did not actually scale to 3 (got $REPLICAS)"
pass "scale.py dry-run and apply"

RESTART_OUT=$(python restart_unhealthy_pods.py "$NAMESPACE")
echo "$RESTART_OUT"
grep -q "No unhealthy" <<< "$RESTART_OUT" \
  || fail "restart_unhealthy_pods.py behaved unexpectedly on a healthy namespace"
pass "restart_unhealthy_pods.py no-op on healthy pods"

CLEANUP_OUT=$(python cleanup.py "$NAMESPACE")
echo "$CLEANUP_OUT"
grep -q "Nothing to clean up" <<< "$CLEANUP_OUT" \
  || fail "cleanup.py behaved unexpectedly on a clean namespace"
pass "cleanup.py no-op when nothing to clean"
cd ..

echo "--- 4. probes / CPU requests (L7.1) ---"
# Liveness/readiness already ship in petclinic-app.yml; this just adds
# the CPU requests HPA needs. Confirms the patch actually matches the
# real container name ("workload"), not a guessed one.
kubectl patch deployment petclinic -n "$NAMESPACE" --patch-file manifests/probes-patch.yaml \
  || fail "probes-patch.yaml failed to apply - check the container name matches petclinic-app.yml"
CPU_REQUEST=$(kubectl get deployment petclinic -n "$NAMESPACE" \
  -o jsonpath='{.spec.template.spec.containers[?(@.name=="workload")].resources.requests.cpu}')
grep -q "100m" <<< "$CPU_REQUEST" || fail "CPU request was not actually set on the workload container"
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
grep -q "HTTP/.*200" <<< "$LOGS" \
  || fail "load-generator isn't getting HTTP 200s from the petclinic Service - check port/path (manifests/load-generator.yaml)"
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
# Capture into a variable before grepping, not a live pipe from kubectl:
# under `set -o pipefail`, `grep -q` exits (and closes its stdin) the moment
# it finds a match, which can SIGPIPE a still-writing kubectl before it's
# done emitting the rest of a large -o yaml dump - pipefail then reports
# kubectl's SIGPIPE death as the pipeline's failure even though grep already
# matched successfully (confirmed on a real run: the rule was genuinely
# there, per `-o name` listing, but this exact race reported FAIL anyway).
echo "--- PrometheusRule objects actually present in $NAMESPACE ---"
kubectl get prometheusrules -n "$NAMESPACE" -o name
KPS_RULES_YAML=$(kubectl get prometheusrules -n "$NAMESPACE" -o yaml)
grep -q KubePodNotReady <<< "$KPS_RULES_YAML" \
  || fail "KubePodNotReady default rule not found - kube-prometheus-stack version mismatch?"
pass "kube-prometheus-stack installed, KubePodNotReady rule present"

docker build -f webhook/Dockerfile -t remediator:ci .
kind load docker-image remediator:ci --name "$CLUSTER"
sed 's/remediator:lab/remediator:ci/' manifests/remediator-deployment.yaml | kubectl apply -f -
kubectl apply -f manifests/alertmanager-remediation-route.yaml
kubectl wait --for=condition=available --timeout=120s deployment/remediator -n "$OPS_NAMESPACE" \
  || fail "remediator deployment did not become ready"
pass "remediator webhook deployed"

echo "--- 7. remediator in-cluster credential fix (the bug this CI exists to catch) ---"
# Use $RESTART_SCRIPT (same env var remediator.py itself reads) rather than
# a hardcoded path - the Dockerfile places the script at
# /app/scripts/restart_unhealthy_pods.py, not flat under /app/.
kubectl exec -n "$OPS_NAMESPACE" deploy/remediator -- \
  sh -c 'python "$RESTART_SCRIPT" "$0"' "$NAMESPACE" \
  || fail "restart_unhealthy_pods.py failed when run from inside the remediator Pod (in-cluster config not working)"
pass "restart_unhealthy_pods.py runs successfully in-cluster (service account auth works)"

echo "=== ALL CHECKS PASSED ==="
