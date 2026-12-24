#!/usr/bin/env bash
# Build-time/runtime verification for the production web image.
#
# This script expects the image to be built already. It starts the web image
# with a read-only root filesystem and a stub API, checks nginx config, routes,
# security headers, OIDC runtime config, and same-origin proxying, and checks
# that unsafe startup values fail closed.
#
# Required environment:
#   IMAGE       local image tag or immutable reference to verify
#   STUB_IMAGE  local image reference with Node.js for the stub API container,
#               for example node:22.12.0-alpine@sha256:<resolved-digest>
#
# Optional environment:
#   WEB_UID_GID expected container user, default 101:101
set -euo pipefail

IMAGE="${IMAGE:-}"
STUB_IMAGE="${STUB_IMAGE:-}"
WEB_UID_GID="${WEB_UID_GID:-101:101}"

fail() {
    printf 'verify-production-web-image: FAIL - %s\n' "$*" >&2
    exit 1
}

[[ -n "$IMAGE" ]] || fail "set IMAGE to the built production web image"
[[ -n "$STUB_IMAGE" ]] || fail "set STUB_IMAGE to a Node.js base image reference"
command -v docker >/dev/null 2>&1 || fail "docker is required"
command -v curl >/dev/null 2>&1 || fail "curl is required"
command -v python3 >/dev/null 2>&1 || fail "python3 is required"

WEB_NAME="aeroforge-web-verify-$$-$RANDOM"
STUB_NAME="aeroforge-web-stub-$$-$RANDOM"
NET_NAME="aeroforge-web-net-$$-$RANDOM"
TMPDIR="$(mktemp -d)"
TMPDIR="${TMPDIR%/}"
PORT=""
CLEANUP_DONE=0

cleanup() {
    if [[ "$CLEANUP_DONE" = "1" ]]; then
        return
    fi
    CLEANUP_DONE=1
    docker rm -f "$WEB_NAME" >/dev/null 2>&1 || true
    docker rm -f "$STUB_NAME" >/dev/null 2>&1 || true
    docker network rm "$NET_NAME" >/dev/null 2>&1 || true
    rm -rf "$TMPDIR"
}
trap cleanup EXIT

chmod 0755 "$TMPDIR"
CONFIG_FILE="$TMPDIR/job-service-config.json"
PUBLIC_ORIGIN="https://aeroforge.test"
OIDC_UPSTREAM="https://idp.aeroforge.test"
OIDC_HOST="idp.aeroforge.test"
API_UPSTREAM="http://api:8000"

cat > "$CONFIG_FILE" <<'JSON'
{
  "schemaVersion": "aeroforge.job-service.v1",
  "projectId": "11111111-1111-4111-8111-111111111111",
  "issuer": "https://aeroforge.test/oidc",
  "clientId": "aeroforge-web",
  "audience": "aeroforge-api",
  "scopes": ["openid", "profile", "email"],
  "authorizationEndpoint": "/oidc/auth",
  "tokenEndpoint": "/oidc/token",
  "redirectUri": "https://aeroforge.test/"
}
JSON
chmod 0644 "$CONFIG_FILE"

request() {
    local method="$1"
    local path="$2"
    local name="$3"
    HTTP_STATUS="$(curl -sS --noproxy '*' --max-time 30 \
        -X "$method" \
        -D "$TMPDIR/$name.headers" \
        -o "$TMPDIR/$name.body" \
        -w '%{http_code}' \
        "http://127.0.0.1:${PORT}${path}")"
}

assert_status() {
    local expected="$1"
    local actual="$2"
    local label="$3"
    if [[ "$actual" != "$expected" ]]; then
        fail "$label: expected HTTP $expected, got $actual"
    fi
    printf 'PASS: %s -> HTTP %s\n' "$label" "$actual"
}

get_header() {
    local file="$1"
    local name="$2"
    grep -i "^${name}:" "$file" | head -n 1 | sed -E 's/^[^:]+:[[:space:]]*//' | tr -d '\r' || true
}

assert_header_eq() {
    local file="$1"
    local name="$2"
    local expected="$3"
    local label="$4"
    local actual
    actual="$(get_header "$file" "$name")"
    if [[ "$actual" != "$expected" ]]; then
        fail "$label: $name expected '$expected', got '$actual'"
    fi
    printf 'PASS: %s -> %s: %s\n' "$label" "$name" "$actual"
}

assert_header_contains() {
    local file="$1"
    local name="$2"
    local needle="$3"
    local label="$4"
    local actual
    actual="$(get_header "$file" "$name")"
    case "$actual" in
        *"$needle"*) ;;
        *) fail "$label: $name does not contain '$needle' (got '$actual')" ;;
    esac
    printf 'PASS: %s -> %s contains %s\n' "$label" "$name" "$needle"
}

assert_header_absent() {
    local file="$1"
    local name="$2"
    local label="$3"
    local actual
    actual="$(get_header "$file" "$name")"
    if [[ -n "$actual" ]]; then
        fail "$label: $name must not be present (got '$actual')"
    fi
    printf 'PASS: %s -> %s absent\n' "$label" "$name"
}

expect_startup_failure() {
    local label="$1"
    shift
    local output status
    set +e
    output="$(timeout 20 docker run --rm \
        --network "$NET_NAME" \
        --add-host "${OIDC_HOST}:127.0.0.1" \
        --read-only \
        --cap-drop ALL \
        --security-opt no-new-privileges \
        --user "$WEB_UID_GID" \
        --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
        "$@" \
        "$IMAGE" nginx -g 'daemon off;' 2>&1)"
    status=$?
    set -e
    if [[ "$status" -eq 0 ]]; then
        fail "$label: container started but should have failed"
    fi
    if [[ "$status" -eq 124 ]]; then
        fail "$label: container hung instead of failing closed"
    fi
    if ! printf '%s\n' "$output" | grep -q 'aeroforge-entrypoint:'; then
        printf '%s\n' "$output" >&2
        fail "$label: container did not fail in entrypoint validation"
    fi
    printf 'PASS: startup rejected %s\n' "$label"
}

EXPECTED_USER="$(docker image inspect --format '{{.Config.User}}' "$IMAGE")"
if [[ "$EXPECTED_USER" != "$WEB_UID_GID" ]]; then
    fail "image user is '$EXPECTED_USER', expected '$WEB_UID_GID'"
fi
printf 'PASS: image user is %s\n' "$EXPECTED_USER"

docker network create "$NET_NAME" >/dev/null

# The stub API runs from the same Node base image digest used by the web
# Dockerfile. It answers the routes exercised through the nginx proxy and
# forwards WWW-Authenticate on the unauthenticated API response.
docker run -d --name "$STUB_NAME" \
    --network "$NET_NAME" \
    --network-alias api \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges \
    --user 1000:1000 \
    --tmpfs /tmp \
    --entrypoint node "$STUB_IMAGE" -e '
const http = require("node:http");
const server = http.createServer((req, res) => {
  if (req.url === "/health/live") {
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end("{\"status\":\"ok\"}");
    return;
  }
  if (req.url.startsWith("/v1/")) {
    res.writeHead(401, {
      "Content-Type": "application/json",
      "WWW-Authenticate": "Bearer",
    });
    res.end("{\"detail\":\"unauthorized\"}");
    return;
  }
  res.writeHead(404, { "Content-Type": "text/plain" });
  res.end("not found");
});
server.listen(8000, "0.0.0.0");
' >/dev/null

# Validate nginx -t through the real entrypoint path. The entrypoint renders
# the template and runs nginx -t before exec'ing the supplied command.
NGINX_TEST_OUTPUT="$(docker run --rm \
    --network "$NET_NAME" \
    --add-host "${OIDC_HOST}:127.0.0.1" \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges \
    --user "$WEB_UID_GID" \
    --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
    -e "AEROFORGE_PUBLIC_ORIGIN=$PUBLIC_ORIGIN" \
    -e "AEROFORGE_API_UPSTREAM=$API_UPSTREAM" \
    -e "AEROFORGE_OIDC_UPSTREAM=$OIDC_UPSTREAM" \
    "$IMAGE" nginx -t -c /etc/nginx/nginx.conf 2>&1)"
printf '%s\n' "$NGINX_TEST_OUTPUT" | grep -q 'syntax is ok' \
    || fail "nginx -t did not report syntax is ok: $NGINX_TEST_OUTPUT"
printf '%s\n' "$NGINX_TEST_OUTPUT" | grep -q 'test is successful' \
    || fail "nginx -t did not report test is successful: $NGINX_TEST_OUTPUT"
printf 'PASS: entrypoint rendered config and nginx -t succeeded\n'

docker run -d --name "$WEB_NAME" \
    --network "$NET_NAME" \
    --add-host "${OIDC_HOST}:127.0.0.1" \
    --read-only \
    --cap-drop ALL \
    --security-opt no-new-privileges \
    --user "$WEB_UID_GID" \
    --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
    -p 127.0.0.1::8080 \
    -e "AEROFORGE_PUBLIC_ORIGIN=$PUBLIC_ORIGIN" \
    -e "AEROFORGE_API_UPSTREAM=$API_UPSTREAM" \
    -e "AEROFORGE_OIDC_UPSTREAM=$OIDC_UPSTREAM" \
    -v "$CONFIG_FILE:/etc/aeroforge/job-service-config.json:ro" \
    "$IMAGE" >/dev/null

RUN_UID="$(docker exec "$WEB_NAME" id -u)"
RUN_GID="$(docker exec "$WEB_NAME" id -g)"
EXPECTED_UID="${WEB_UID_GID%%:*}"
EXPECTED_GID="${WEB_UID_GID##*:}"
[[ "$RUN_UID" = "$EXPECTED_UID" && "$RUN_GID" = "$EXPECTED_GID" ]] \
    || fail "running process is ${RUN_UID}:${RUN_GID}, expected ${WEB_UID_GID}"
printf 'PASS: container process runs as UID/GID %s:%s\n' "$RUN_UID" "$RUN_GID"

PORT_LINE="$(docker port "$WEB_NAME" 8080/tcp | head -n 1)"
PORT="${PORT_LINE##*:}"
[[ "$PORT" =~ ^[0-9]+$ ]] || fail "could not resolve published port from '$PORT_LINE'"

READY=0
for _ in $(seq 1 80); do
    STATE="$(docker inspect --format '{{.State.Running}}' "$WEB_NAME" 2>/dev/null || echo false)"
    if [[ "$STATE" != "true" ]]; then
        docker logs "$WEB_NAME" >&2 || true
        fail "web container exited before /healthz became ready"
    fi
    if curl -fsS --noproxy '*' --max-time 2 "http://127.0.0.1:${PORT}/healthz" >/dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 0.5
done
[[ "$READY" = "1" ]] || fail "web container did not become ready on /healthz"

# Wait for the stub API through the same-origin proxy.
PROXY_READY=0
for _ in $(seq 1 40); do
    PROXY_CODE="$(curl -sS --noproxy '*' --max-time 2 -o /dev/null -w '%{http_code}' \
        "http://127.0.0.1:${PORT}/health/live" 2>/dev/null || true)"
    if [[ "$PROXY_CODE" = "200" ]]; then
        PROXY_READY=1
        break
    fi
    sleep 0.5
done
[[ "$PROXY_READY" = "1" ]] || fail "stub API was not reachable through the web proxy"
printf 'PASS: web container ready and API upstream reachable through proxy\n'

request GET /healthz healthz
assert_status 200 "$HTTP_STATUS" "GET /healthz"
grep -qx 'ok' "$TMPDIR/healthz.body" || fail "GET /healthz body is not 'ok'"
printf 'PASS: GET /healthz returns ok\n'

request GET / root
assert_status 200 "$HTTP_STATUS" "GET /"
CSP="$(get_header "$TMPDIR/root.headers" 'Content-Security-Policy')"
[[ -n "$CSP" ]] || fail "GET /: Content-Security-Policy is missing"
case "$CSP" in
    *sha256-*) ;;
    *) fail "GET /: CSP has no build-specific sha256- hash" ;;
esac
for directive in "default-src 'none'" "connect-src 'self'" "frame-src 'self'"; do
    case "$CSP" in
        *"$directive"*) ;;
        *) fail "GET /: CSP is missing required directive: $directive" ;;
    esac
done
if printf '%s' "$CSP" | grep -Eq 'https?://'; then
    fail "GET /: CSP must not allow remote script or connect sources"
fi
printf 'PASS: GET / serves app with build-specific CSP hashes and same-origin directives\n'
assert_header_contains "$TMPDIR/root.headers" 'Strict-Transport-Security' 'max-age=31536000' "GET /"
assert_header_eq "$TMPDIR/root.headers" 'X-Content-Type-Options' 'nosniff' "GET /"
assert_header_eq "$TMPDIR/root.headers" 'X-Frame-Options' 'DENY' "GET /"
assert_header_eq "$TMPDIR/root.headers" 'Referrer-Policy' 'no-referrer' "GET /"
assert_header_contains "$TMPDIR/root.headers" 'Cache-Control' 'no-store' "GET /"

request GET /_headers headers_meta
assert_status 404 "$HTTP_STATUS" "GET /_headers"
request GET /vercel.json vercel_meta
assert_status 404 "$HTTP_STATUS" "GET /vercel.json"

request GET /app app_redirect
assert_status 308 "$HTTP_STATUS" "GET /app"
assert_header_contains "$TMPDIR/app_redirect.headers" 'Location' '/app/' "GET /app"

request GET /app/ app_index
assert_status 200 "$HTTP_STATUS" "GET /app/"
test -s "$TMPDIR/app_index.body" || fail "GET /app/ body is empty"
assert_header_absent "$TMPDIR/app_index.headers" 'Content-Security-Policy' "GET /app/"

request GET /app/VERSION.json version_json
assert_status 200 "$HTTP_STATUS" "GET /app/VERSION.json"
assert_header_contains "$TMPDIR/version_json.headers" 'Content-Type' 'application/json' "GET /app/VERSION.json"
assert_header_absent "$TMPDIR/version_json.headers" 'Content-Security-Policy' "GET /app/VERSION.json"
python3 - "$TMPDIR/version_json.body" <<'PY'
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
if data.get("schema") != "aeroforge.opencadstudio-web.v1":
    raise SystemExit(f"unexpected VERSION.json schema: {data.get('schema')!r}")
if data.get("tag") != "v2026.52":
    raise SystemExit(f"unexpected OpenCADStudio version: {data.get('tag')!r}")
print("PASS: /app/VERSION.json reports OpenCADStudio v2026.52")
PY

request GET /app/LICENSE app_license
assert_status 200 "$HTTP_STATUS" "GET /app/LICENSE"
test -s "$TMPDIR/app_license.body" || fail "GET /app/LICENSE body is empty"
assert_header_absent "$TMPDIR/app_license.headers" 'Content-Security-Policy' "GET /app/LICENSE"

request GET /job-service-config.json job_config
assert_status 200 "$HTTP_STATUS" "GET /job-service-config.json"
assert_header_contains "$TMPDIR/job_config.headers" 'Content-Type' 'application/json' "GET /job-service-config.json"
assert_header_contains "$TMPDIR/job_config.headers" 'Cache-Control' 'no-store' "GET /job-service-config.json"
python3 - "$TMPDIR/job_config.body" <<'PY'
import json
import sys

raw = open(sys.argv[1], encoding="utf-8").read()
data = json.loads(raw)
if data.get("schemaVersion") != "aeroforge.job-service.v1":
    raise SystemExit("job-service-config.json schemaVersion mismatch")
if data.get("redirectUri") != "https://aeroforge.test/":
    raise SystemExit("job-service-config.json redirectUri mismatch")
if "client_secret" in raw or "clientSecret" in raw:
    raise SystemExit("job-service-config.json must not contain a client secret")
print("PASS: /job-service-config.json serves valid public configuration without secrets")
PY

request POST /v1/cad/intent intent_unauth
assert_status 401 "$HTTP_STATUS" "POST /v1/cad/intent"
assert_header_contains "$TMPDIR/intent_unauth.headers" 'WWW-Authenticate' 'Bearer' "POST /v1/cad/intent"

request GET /health/live health_live
assert_status 200 "$HTTP_STATUS" "GET /health/live"
python3 - "$TMPDIR/health_live.body" <<'PY'
import json
import sys

if json.load(open(sys.argv[1], encoding="utf-8")).get("status") != "ok":
    raise SystemExit("GET /health/live did not return status ok")
print("PASS: /health/live is proxied to the API upstream")
PY

# Fail-closed startup checks. Each invocation must exit non-zero from the
# entrypoint validation, not start nginx.
expect_startup_failure "placeholder public origin" \
    -e "AEROFORGE_PUBLIC_ORIGIN=https://REPLACE_WITH_REVIEWED_ORIGIN" \
    -e "AEROFORGE_API_UPSTREAM=$API_UPSTREAM" \
    -e "AEROFORGE_OIDC_UPSTREAM=$OIDC_UPSTREAM"
expect_startup_failure "plaintext HTTP public origin" \
    -e "AEROFORGE_PUBLIC_ORIGIN=http://aeroforge.test" \
    -e "AEROFORGE_API_UPSTREAM=$API_UPSTREAM" \
    -e "AEROFORGE_OIDC_UPSTREAM=$OIDC_UPSTREAM"
expect_startup_failure "plaintext HTTP OIDC upstream" \
    -e "AEROFORGE_PUBLIC_ORIGIN=$PUBLIC_ORIGIN" \
    -e "AEROFORGE_API_UPSTREAM=$API_UPSTREAM" \
    -e "AEROFORGE_OIDC_UPSTREAM=http://idp.aeroforge.test"
expect_startup_failure "path-bearing API upstream" \
    -e "AEROFORGE_PUBLIC_ORIGIN=$PUBLIC_ORIGIN" \
    -e "AEROFORGE_API_UPSTREAM=http://api:8000/v1" \
    -e "AEROFORGE_OIDC_UPSTREAM=$OIDC_UPSTREAM"
expect_startup_failure "path-bearing OIDC upstream" \
    -e "AEROFORGE_PUBLIC_ORIGIN=$PUBLIC_ORIGIN" \
    -e "AEROFORGE_API_UPSTREAM=$API_UPSTREAM" \
    -e "AEROFORGE_OIDC_UPSTREAM=https://idp.aeroforge.test/oidc"

printf 'verify-production-web-image: PASS - production web image checks succeeded\n'
