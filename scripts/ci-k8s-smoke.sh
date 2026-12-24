#!/usr/bin/env bash
# Disposable Kubernetes smoke test for the production manifests.
#
# Runs on a host with Docker, kind, kubectl, curl, node, and Python 3 + PyYAML.
# It creates a throwaway kind cluster with Calico so NetworkPolicy is enforced,
# builds a minimal CI-only migration test image, renders a test-only overlay
# from deploy/k8s/production, and checks:
#   1. strict manifest validation reports PASS;
#   2. Pod Security "restricted" admits the production workloads and rejects a
#      deliberately non-compliant root pod;
#   3. Calico enforces the production NetworkPolicies (default deny, solver
#      sandbox isolation, and the reviewed web -> API allow path);
#   4. worker RBAC is scoped to batch/jobs and cannot manage pods/secrets;
#   5. the production migration Job applies 001..004 against in-cluster
#      PostgreSQL, and a second run is idempotent.
#
# The CI-only migration image is not the production runner image. This test does
# not deploy real API/worker/web processes, real OIDC sign-in, real S3 storage,
# ingress/TLS, or a real solver Job; those remain staging checks.
#
# Pinned inputs (verified 2026-12-24):
#   kind v0.30.0                          kind-linux-amd64 sha256 517ab7fc89ddeed5fa65abf71530d90648d9638ef0c4cde22c2c11f8097b8889
#   kindest/node v1.34.0                  sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a
#   kubectl v1.34.1                       sha256 7721f265e18709862655affba5343e85e1980639395d5754473dafaadcaa69e3
#   Calico v3.31.2 calico.yaml            sha256 c74c5a073af478dc841c909de708bd93242d685a6543616638c8f81b5d8daa71
#   postgres:16-alpine                    index digest sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93
#   registry:2                            index digest sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373
#   python:3.11.11-slim-bookworm          index digest sha256:081075da77b2b55c23c088251026fb69a7b2bf92471e491ff5fd75c192fd38e5
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/aeroforge-k8s-smoke.XXXXXX")"
CLUSTER="${AEROFORGE_CI_KIND_CLUSTER:-aeroforge-ci-smoke}"
REG_NAME="${AEROFORGE_CI_REGISTRY_NAME:-aeroforge-ci-registry}"
REG_PORT="${AEROFORGE_CI_REGISTRY_PORT:-5001}"
PYTHON="${PYTHON:-python3}"
KIND_NODE_IMAGE="${KIND_NODE_IMAGE:-kindest/node:v1.34.0@sha256:7416a61b42b1662ca6ca89f02028ac133a309a2a30ba309614e8ec94d976dc5a}"
POSTGRES_IMAGE="${POSTGRES_IMAGE:-postgres:16-alpine@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93}"
REGISTRY_IMAGE="${REGISTRY_IMAGE:-registry:2@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373}"
PYTHON_BASE_DIGEST="${PYTHON_BASE_DIGEST:-sha256:081075da77b2b55c23c088251026fb69a7b2bf92471e491ff5fd75c192fd38e5}"
CALICO_MANIFEST_URL="${CALICO_MANIFEST_URL:-https://raw.githubusercontent.com/projectcalico/calico/v3.31.2/manifests/calico.yaml}"
CALICO_MANIFEST_SHA256="${CALICO_MANIFEST_SHA256:-c74c5a073af478dc841c909de708bd93242d685a6543616638c8f81b5d8daa71}"
ORIGIN="${AEROFORGE_CI_ORIGIN:-aeroforge.ci.test}"
OIDC_UPSTREAM_HOST="${AEROFORGE_CI_OIDC_UPSTREAM_HOST:-idp.aeroforge.ci.test}"
POD_CIDR="${AEROFORGE_CI_POD_CIDR:-192.168.0.0/16}"
SERVICE_CIDR="${AEROFORGE_CI_SERVICE_CIDR:-10.96.0.0/12}"

CLUSTER_CREATED=0
REGISTRY_CREATED=0

fail() {
  printf 'ci-k8s-smoke: FAIL - %s\n' "$*" >&2
  exit 1
}

cleanup() {
  status=$?
  trap - EXIT
  set +e
  if [ "$CLUSTER_CREATED" = 1 ]; then
    kind delete cluster --name "$CLUSTER" >/dev/null 2>&1 || true
  fi
  if [ "$REGISTRY_CREATED" = 1 ]; then
    docker rm -f "$REG_NAME" >/dev/null 2>&1 || true
  fi
  rm -rf "$WORK"
  exit "$status"
}
trap cleanup EXIT

need() {
  command -v "$1" >/dev/null 2>&1 || fail "required command not found: $1"
}

wait_ready() {
  local name=$1
  if ! kubectl -n aeroforge wait --for=condition=Ready "pod/${name}" --timeout=120s >/dev/null; then
    kubectl -n aeroforge describe "pod/${name}" || true
    kubectl -n aeroforge logs "pod/${name}" || true
    fail "pod aeroforge/${name} did not become Ready"
  fi
}

wait_pod_ip() {
  local namespace=$1 name=$2
  local ip=""
  for _ in $(seq 1 60); do
    ip="$(kubectl -n "$namespace" get pod "$name" -o jsonpath='{.status.podIP}' 2>/dev/null || true)"
    if [ -n "$ip" ]; then
      printf '%s\n' "$ip"
      return 0
    fi
    sleep 1
  done
  kubectl -n "$namespace" describe "pod/${name}" || true
  fail "pod ${namespace}/${name} has no pod IP"
}

wait_pod_phase() {
  local namespace=$1 name=$2 wanted=$3
  local phase=""
  for _ in $(seq 1 90); do
    phase="$(kubectl -n "$namespace" get pod "$name" -o jsonpath='{.status.phase}' 2>/dev/null || true)"
    if [ "$phase" = "$wanted" ]; then
      printf '  %s/%s -> %s\n' "$namespace" "$name" "$phase"
      return 0
    fi
    if [ "$phase" = "Failed" ] || [ "$phase" = "Succeeded" ]; then
      kubectl -n "$namespace" describe "pod/${name}" || true
      kubectl -n "$namespace" logs "pod/${name}" || true
      fail "pod ${namespace}/${name} ended in ${phase}, expected ${wanted}"
    fi
    sleep 2
  done
  kubectl -n "$namespace" describe "pod/${name}" || true
  kubectl -n "$namespace" logs "pod/${name}" || true
  fail "pod ${namespace}/${name} did not reach phase ${wanted}"
}

wait_for_component_pod() {
  local component=$1
  for _ in $(seq 1 60); do
    if kubectl -n aeroforge get pods -l "app.kubernetes.io/component=${component}" -o name 2>/dev/null | grep -q .; then
      return 0
    fi
    sleep 2
  done
  kubectl -n aeroforge get deployment,replicaset,pods -o wide || true
  kubectl -n aeroforge describe replicaset -l "app.kubernetes.io/component=${component}" || true
  fail "no pod was admitted for production component ${component} under Pod Security restricted"
}

create_listener_pod() {
  local name=$1 component=$2 port=$3
  cat <<EOF | kubectl apply -f - >/dev/null
apiVersion: v1
kind: Pod
metadata:
  name: ${name}
  namespace: aeroforge
  labels:
    app.kubernetes.io/name: aeroforge
    app.kubernetes.io/component: ${component}
spec:
  automountServiceAccountToken: false
  restartPolicy: Never
  securityContext:
    runAsNonRoot: true
    runAsUser: 10001
    runAsGroup: 10001
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: listener
      image: ${IMAGE_REF}
      imagePullPolicy: IfNotPresent
      command: ["python", "-c"]
      args:
        - |
          import http.server, os, socketserver
          class Handler(http.server.BaseHTTPRequestHandler):
              def do_GET(self):
                  self.send_response(200)
                  self.end_headers()
                  self.wfile.write(b"ok")
              def log_message(self, *args):
                  pass
          socketserver.TCPServer.allow_reuse_address = True
          with socketserver.TCPServer(("0.0.0.0", int(os.environ["LISTEN_PORT"])), Handler) as server:
              server.serve_forever()
      env:
        - name: LISTEN_PORT
          value: "${port}"
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
EOF
}

create_client_pod() {
  local name=$1 namespace=$2 component=$3 expect=$4 host=$5 port=$6
  cat <<EOF | kubectl apply -f - >/dev/null
apiVersion: v1
kind: Pod
metadata:
  name: ${name}
  namespace: ${namespace}
  labels:
    app.kubernetes.io/name: aeroforge
    app.kubernetes.io/component: ${component}
spec:
  automountServiceAccountToken: false
  restartPolicy: Never
  securityContext:
    runAsNonRoot: true
    runAsUser: 10001
    runAsGroup: 10001
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: client
      image: ${IMAGE_REF}
      imagePullPolicy: IfNotPresent
      command: ["python", "-c"]
      args:
        - |
          import os, socket, sys
          host = os.environ["TARGET_HOST"]
          port = int(os.environ["TARGET_PORT"])
          expect = os.environ["EXPECT"] == "allow"
          sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
          sock.settimeout(5)
          try:
              sock.connect((host, port))
              connected = True
          except OSError as exc:
              print("connect failed:", type(exc).__name__, exc)
              connected = False
          finally:
              sock.close()
          print("RESULT:", "PASS" if connected == expect else "FAIL", "connected=" + str(connected))
          sys.exit(0 if connected == expect else 1)
      env:
        - name: TARGET_HOST
          value: "${host}"
        - name: TARGET_PORT
          value: "${port}"
        - name: EXPECT
          value: "${expect}"
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
EOF
}

wait_migration_job() {
  local timeout=$1
  if ! kubectl -n aeroforge wait --for=condition=complete job/aeroforge-migrate --timeout="$timeout" >/dev/null; then
    kubectl -n aeroforge get job,pods -o wide || true
    kubectl -n aeroforge describe job aeroforge-migrate || true
    kubectl -n aeroforge logs job/aeroforge-migrate 2>&1 || true
    fail "migration Job aeroforge-migrate did not complete within ${timeout}"
  fi
}

expect_can_i() {
  local want=$1
  shift
  local got
  got="$(kubectl auth can-i "$@" -n aeroforge --as=system:serviceaccount:aeroforge:aeroforge-worker 2>/dev/null || true)"
  if [ "$got" != "$want" ]; then
    fail "RBAC check failed for worker: kubectl auth can-i $* returned '${got}', expected '${want}'"
  fi
}

for command_name in docker kind kubectl curl node "$PYTHON"; do
  need "$command_name"
done
"$PYTHON" -c 'import yaml' 2>/dev/null || fail "PyYAML is required for ${PYTHON}"
docker info >/dev/null 2>&1 || fail "Docker daemon is not reachable"
kind version
kubectl version --client
printf 'ci-k8s-smoke: workdir %s\n' "$WORK"

if docker inspect "$REG_NAME" >/dev/null 2>&1; then
  fail "container ${REG_NAME} already exists; remove it or set AEROFORGE_CI_REGISTRY_NAME"
fi

printf 'ci-k8s-smoke: starting local registry %s on 127.0.0.1:%s\n' "$REG_NAME" "$REG_PORT"
docker run -d --restart=always -p "127.0.0.1:${REG_PORT}:5000" --name "$REG_NAME" "$REGISTRY_IMAGE" >/dev/null
REGISTRY_CREATED=1
registry_ready=0
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${REG_PORT}/v2/" >/dev/null 2>&1; then
    registry_ready=1
    break
  fi
  sleep 1
done
[ "$registry_ready" = 1 ] || fail "local registry did not become ready"

LOCAL_TAG="localhost:${REG_PORT}/aeroforge-ci-migrate:ci"
LOCAL_REPO="localhost:${REG_PORT}/aeroforge-ci-migrate"
printf 'ci-k8s-smoke: building CI-only migration test image %s\n' "$LOCAL_TAG"
docker build --pull \
  --build-arg "PYTHON_BASE_DIGEST=$PYTHON_BASE_DIGEST" \
  -f "$ROOT/deploy/k8s/ci/migrate.Dockerfile" \
  -t "$LOCAL_TAG" "$ROOT"
docker push "$LOCAL_TAG" >/dev/null
IMAGE_DIGEST="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$LOCAL_TAG" \
  | grep -F "${LOCAL_REPO}@" | head -1 | sed 's/.*@//' || true)"
if ! [[ "$IMAGE_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]; then
  IMAGE_DIGEST="$(curl -fsSI \
    -H 'Accept: application/vnd.docker.distribution.manifest.v2+json, application/vnd.oci.image.manifest.v1+json' \
    "http://127.0.0.1:${REG_PORT}/v2/aeroforge-ci-migrate/manifests/ci" \
    | awk 'tolower($1)=="docker-content-digest:" {print $2}' | tr -d '\r')"
fi
[[ "$IMAGE_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "could not resolve the pushed CI test image digest"
IMAGE_REF="${LOCAL_REPO}@${IMAGE_DIGEST}"
printf 'ci-k8s-smoke: test image %s\n' "$IMAGE_REF"

if kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  fail "kind cluster ${CLUSTER} already exists; remove it or set AEROFORGE_CI_KIND_CLUSTER"
fi
printf 'ci-k8s-smoke: creating kind cluster %s (Kubernetes node pinned by digest)\n' "$CLUSTER"
CLUSTER_CREATED=1
# Do not wait for node Ready here: the default CNI is disabled and the node
# stays NotReady until Calico is installed below.
kind create cluster --name "$CLUSTER" --image "$KIND_NODE_IMAGE" \
  --config "$ROOT/deploy/k8s/ci/kind-config.yaml" --wait 0s
kubectl taint nodes --all node-role.kubernetes.io/control-plane:NoSchedule- >/dev/null 2>&1 || true

NODE="$(kind get nodes --name "$CLUSTER" | head -1)"
[ -n "$NODE" ] || fail "kind cluster has no nodes"
CLUSTER_NETWORK="$(docker inspect -f '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}' "$NODE")"
[ -n "$CLUSTER_NETWORK" ] || fail "could not find the kind Docker network"
docker network connect "$CLUSTER_NETWORK" "$REG_NAME"
for node_name in $(kind get nodes --name "$CLUSTER"); do
  hosts_dir="/etc/containerd/certs.d/localhost:${REG_PORT}"
  docker exec "$node_name" mkdir -p "$hosts_dir"
  printf 'server = "http://%s:5000"\n\n[host."http://%s:5000"]\n  capabilities = ["pull", "resolve"]\n' \
    "$REG_NAME" "$REG_NAME" \
    | docker exec -i "$node_name" cp /dev/stdin "${hosts_dir}/hosts.toml"
done

printf 'ci-k8s-smoke: installing pinned Calico manifest\n'
curl -fsSL --retry 8 --retry-delay 3 --retry-all-errors \
  "$CALICO_MANIFEST_URL" -o "$WORK/calico.yaml"
printf '%s  %s\n' "$CALICO_MANIFEST_SHA256" "$WORK/calico.yaml" | sha256sum -c -
kubectl apply -f "$WORK/calico.yaml" >/dev/null
if ! kubectl -n kube-system rollout status daemonset/calico-node --timeout=300s; then
  kubectl -n kube-system get pods -o wide || true
  fail "Calico node DaemonSet did not become ready"
fi
kubectl wait --for=condition=Ready nodes --all --timeout=180s >/dev/null
kubectl -n kube-system rollout status deployment/calico-kube-controllers --timeout=180s
kubectl -n kube-system rollout status deployment/coredns --timeout=180s
kubectl api-resources --api-group=networking.k8s.io --no-headers \
  | grep -q '^networkpolicies[[:space:]]' \
  || fail "Kubernetes API did not expose networking.k8s.io NetworkPolicy resources"

printf 'ci-k8s-smoke: rendering and strictly validating test overlay\n'
"$PYTHON" "$ROOT/deploy/k8s/ci/render-overlay.py" \
  --source "$ROOT/deploy/k8s/production" \
  --dest "$WORK/overlay" \
  --image-ref "$IMAGE_REF" \
  --digest "$IMAGE_DIGEST" \
  --origin "$ORIGIN" \
  --oidc-upstream-host "$OIDC_UPSTREAM_HOST" \
  --pod-cidr "$POD_CIDR" \
  --service-cidr "$SERVICE_CIDR"
check_output="$("$PYTHON" "$ROOT/scripts/check-production-manifests.py" "$WORK/overlay")"
printf '%s\n' "$check_output"
grep -q '^production manifests: PASS' <<<"$check_output" \
  || fail "strict production manifest validation did not PASS"
kubectl kustomize "$WORK/overlay" >/dev/null

printf 'ci-k8s-smoke: applying namespace, test secrets, and test PostgreSQL\n'
kubectl apply -f "$WORK/overlay/namespace.yaml" >/dev/null
namespace_active=0
for _ in $(seq 1 30); do
  if [ "$(kubectl get namespace aeroforge -o jsonpath='{.status.phase}' 2>/dev/null || true)" = "Active" ]; then
    namespace_active=1
    break
  fi
  sleep 1
done
[ "$namespace_active" = 1 ] || fail "namespace aeroforge did not become Active"

cat > "$WORK/prod-secrets.env" <<'EOF'
AEROFORGE_STORAGE_URL=postgresql://aeroforge:aeroforge-ci@postgres.aeroforge.svc.cluster.local:5432/aeroforge
AEROFORGE_S3_ACCESS_KEY=ci-access-key
AEROFORGE_S3_SECRET_KEY=ci-secret-key
AEROFORGE_S3_REGION=us-east-1
EOF
kubectl -n aeroforge create secret generic aeroforge-production-secrets \
  --from-env-file="$WORK/prod-secrets.env" >/dev/null

node - "$WORK/jwks.json" <<'NODE'
const fs = require('node:fs');
const { generateKeyPairSync } = require('node:crypto');
const { publicKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const jwk = publicKey.export({ format: 'jwk' });
const document = {
  keys: [{ kty: 'RSA', kid: 'aeroforge-ci-key', alg: 'RS256', use: 'sig', n: jwk.n, e: jwk.e }],
};
fs.writeFileSync(process.argv[2], `${JSON.stringify(document, null, 2)}\n`);
NODE
kubectl -n aeroforge create secret generic aeroforge-oidc-jwks \
  --from-file=jwks.json="$WORK/jwks.json" >/dev/null

sed "s|__POSTGRES_IMAGE__|${POSTGRES_IMAGE}|g" "$ROOT/deploy/k8s/ci/ci-postgres.yaml" > "$WORK/ci-postgres.yaml"
kubectl apply -f "$WORK/ci-postgres.yaml" >/dev/null
kubectl -n aeroforge rollout status deployment/ci-postgres --timeout=180s

printf 'ci-k8s-smoke: applying production manifests under Pod Security restricted (API/worker gates false)\n'
for manifest in \
  networkpolicy.yaml \
  serviceaccount.yaml \
  rbac.yaml \
  work-volume.yaml \
  configmap.yaml \
  web-configmap.yaml \
  api-service.yaml \
  api-deployment.yaml \
  worker-deployment.yaml \
  web-service.yaml \
  web-deployment.yaml \
  ingress.yaml; do
  kubectl apply -f "$WORK/overlay/$manifest" >/dev/null
done

psa_enforce="$(kubectl get namespace aeroforge -o jsonpath='{.metadata.labels.pod-security\.kubernetes\.io/enforce}')"
[ "$psa_enforce" = "restricted" ] || fail "aeroforge Pod Security enforce label is '${psa_enforce}', expected 'restricted'"
for component in api worker web; do
  wait_for_component_pod "$component"
  printf '  admitted production pod for component=%s\n' "$component"
done

cat > "$WORK/psa-negative.yaml" <<EOF
apiVersion: v1
kind: Pod
metadata:
  name: ci-psa-negative
  namespace: aeroforge
spec:
  containers:
    - name: bad
      image: ${IMAGE_REF}
      command: ["python", "-c", "print('should not run')"]
      securityContext:
        runAsNonRoot: false
        runAsUser: 0
        allowPrivilegeEscalation: true
EOF
if kubectl apply -f "$WORK/psa-negative.yaml" >"$WORK/psa-negative.out" 2>&1; then
  kubectl -n aeroforge delete pod ci-psa-negative --ignore-not-found >/dev/null 2>&1 || true
  fail "Pod Security restricted admitted a root, privilege-escalating pod"
fi
grep -q 'violates PodSecurity' "$WORK/psa-negative.out" \
  || { cat "$WORK/psa-negative.out"; fail "Pod Security rejection did not report a PodSecurity violation"; }
printf '  Pod Security restricted rejected the negative root pod\n'

printf 'ci-k8s-smoke: testing NetworkPolicy enforcement through Calico\n'
create_listener_pod ci-probe-listener ci-probe 8080
create_listener_pod ci-api-listener api 8000
create_listener_pod ci-solver-listener solver-sandbox 8080
for listener in ci-probe-listener ci-api-listener ci-solver-listener; do
  wait_ready "$listener"
done
probe_ip="$(wait_pod_ip aeroforge ci-probe-listener)"
api_ip="$(wait_pod_ip aeroforge ci-api-listener)"
solver_ip="$(wait_pod_ip aeroforge ci-solver-listener)"

create_client_pod ci-default-to-probe default ci-default-client block "$probe_ip" 8080
create_client_pod ci-solver-to-probe aeroforge solver-sandbox block "$probe_ip" 8080
create_client_pod ci-solver-to-solver aeroforge solver-sandbox block "$solver_ip" 8080
create_client_pod ci-web-to-probe aeroforge web block "$probe_ip" 8080
create_client_pod ci-web-to-api aeroforge web allow "$api_ip" 8000

wait_pod_phase default ci-default-to-probe Succeeded
wait_pod_phase aeroforge ci-solver-to-probe Succeeded
wait_pod_phase aeroforge ci-solver-to-solver Succeeded
wait_pod_phase aeroforge ci-web-to-probe Succeeded
wait_pod_phase aeroforge ci-web-to-api Succeeded
printf '  default namespace blocked; solver isolation blocked both paths; web -> api:8000 allowed\n'

printf 'ci-k8s-smoke: testing worker RBAC scope\n'
expect_can_i yes create jobs.batch
expect_can_i yes get jobs.batch
expect_can_i no delete pods
expect_can_i no get secrets
expect_can_i no create serviceaccounts
expect_can_i no create pods/exec
got_default="$(kubectl auth can-i create jobs.batch -n default --as=system:serviceaccount:aeroforge:aeroforge-worker 2>/dev/null || true)"
[ "$got_default" = "no" ] || fail "worker can create Jobs outside aeroforge namespace"
printf '  worker can manage batch/jobs only in aeroforge\n'

printf 'ci-k8s-smoke: running the production migration Job against in-cluster PostgreSQL\n'
kubectl apply -f "$WORK/overlay/migration-job.yaml" >/dev/null
wait_migration_job 240s
kubectl -n aeroforge logs job/aeroforge-migrate > "$WORK/migration-run1.log"
cat "$WORK/migration-run1.log"
grep -q 'applying 001_initial.sql' "$WORK/migration-run1.log" \
  || fail "first migration run did not apply 001_initial.sql"
grep -q 'migrations complete:' "$WORK/migration-run1.log" \
  || fail "first migration run did not report completion"

db_query() {
  kubectl -n aeroforge exec deployment/ci-postgres -- \
    psql -U aeroforge -d aeroforge -tAc "$1" | tr -d '[:space:]'
}
migration_count="$(db_query 'SELECT count(*) FROM schema_migrations;')"
[ "$migration_count" = "4" ] || fail "expected 4 schema_migrations rows, got '${migration_count}'"
table_count="$(db_query "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_name IN ('tenants','users','projects','project_members','jobs','job_events','idempotency_keys','artifacts','audit_events','schema_migrations');")"
[ "$table_count" = "10" ] || fail "expected 10 core tables, got '${table_count}'"
printf '  first migration run created schema and recorded 4 checksummed migrations\n'

kubectl -n aeroforge delete job aeroforge-migrate --wait=true --timeout=120s >/dev/null
for _ in $(seq 1 60); do
  if [ -z "$(kubectl -n aeroforge get pods -l job-name=aeroforge-migrate -o name 2>/dev/null || true)" ]; then
    break
  fi
  sleep 1
done
kubectl apply -f "$WORK/overlay/migration-job.yaml" >/dev/null
wait_migration_job 240s
kubectl -n aeroforge logs job/aeroforge-migrate > "$WORK/migration-run2.log"
cat "$WORK/migration-run2.log"
grep -q '0 applied, 4 already up to date' "$WORK/migration-run2.log" \
  || fail "second migration run was not idempotent"
migration_count_after="$(db_query 'SELECT count(*) FROM schema_migrations;')"
[ "$migration_count_after" = "4" ] \
  || fail "schema_migrations row count changed after idempotent rerun: '${migration_count_after}'"
printf '  second migration run was idempotent (0 applied, 4 already up to date)\n'

printf 'production Kubernetes smoke: PASS\n'
printf '  verification: strict manifests, Pod Security restricted, Calico NetworkPolicy, worker RBAC, migration Job + idempotency\n'
printf '  test image (CI-only, not production): %s\n' "$IMAGE_REF"
