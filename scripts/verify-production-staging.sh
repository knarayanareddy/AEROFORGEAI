#!/usr/bin/env bash
# Verify the deployed AeroForge production web gateway from outside the cluster.
#
# This script performs unauthenticated HTTP checks only (plus an optional
# authenticated intent check when a bearer token is supplied through an
# environment variable). It never prints tokens and writes a JSON evidence file
# with each check result. It does not prove ingress/TLS configuration, OIDC
# browser sign-in, Kubernetes NetworkPolicy enforcement, migration Job
# execution, or real CAD job execution. Use it together with the staging
# checklist in docs/same-origin-job-service.md and scripts/smoke-solver-pod.py.
#
# Usage:
#   scripts/verify-production-staging.sh --origin https://aeroforge.example.com \
#     [--expected-ocs-version v2026.52] [--out evidence.json] \
#     [--expect-api-enabled|--expect-api-disabled] \
#     [--bearer-token-env AEROFORGE_STAGING_TOKEN] [--allow-http-local]
set -uo pipefail

usage() {
  cat <<'EOF'
Usage: verify-production-staging.sh --origin https://host [options]

Options:
  --origin URL                 Public HTTPS origin (scheme and host only; no path).
  --expected-ocs-version TAG   Expected OpenCADStudio version tag. Default: v2026.52.
  --out FILE                   Write JSON evidence to FILE. Without it, JSON goes to stdout.
  --expect-api-enabled         Require /health/ready to return 200 with ready=true.
  --expect-api-disabled        Require /health/ready to return 503 with ready=false.
  --bearer-token-env NAME      Optional env var with a bearer token for an authenticated
                               POST /v1/cad/intent check. The token is never printed.
  --allow-http-local           Allow http:// only for loopback hostnames (tests/local use).
  -h, --help                   Show this help.

The human summary is printed on stderr. JSON evidence goes to --out or stdout.
Exit status: 0 = PASS, 1 = FAIL, 2 = usage/input error.
EOF
}

fail() {
  printf 'verify-production-staging: %s\n' "$*" >&2
  exit 2
}

ORIGIN=""
EXPECTED_OCS="v2026.52"
OUT=""
EXPECT_GATE="auto"
ALLOW_HTTP_LOCAL=0
TOKEN_ENV=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --origin)
      [[ $# -ge 2 ]] || fail "--origin requires a value"
      ORIGIN=$2
      shift 2
      ;;
    --origin=*)
      ORIGIN=${1#*=}
      shift
      ;;
    --expected-ocs-version)
      [[ $# -ge 2 ]] || fail "--expected-ocs-version requires a value"
      EXPECTED_OCS=$2
      shift 2
      ;;
    --expected-ocs-version=*)
      EXPECTED_OCS=${1#*=}
      shift
      ;;
    --out)
      [[ $# -ge 2 ]] || fail "--out requires a value"
      OUT=$2
      shift 2
      ;;
    --out=*)
      OUT=${1#*=}
      shift
      ;;
    --expect-api-enabled)
      [[ "$EXPECT_GATE" == "auto" ]] || fail "choose only one of --expect-api-enabled or --expect-api-disabled"
      EXPECT_GATE="enabled"
      shift
      ;;
    --expect-api-disabled)
      [[ "$EXPECT_GATE" == "auto" ]] || fail "choose only one of --expect-api-enabled or --expect-api-disabled"
      EXPECT_GATE="disabled"
      shift
      ;;
    --bearer-token-env)
      [[ $# -ge 2 ]] || fail "--bearer-token-env requires an environment variable name"
      TOKEN_ENV=$2
      shift 2
      ;;
    --bearer-token-env=*)
      TOKEN_ENV=${1#*=}
      shift
      ;;
    --allow-http-local)
      ALLOW_HTTP_LOCAL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      fail "unknown argument: $1 (use --help)"
      ;;
  esac
done

[[ -n "$ORIGIN" ]] || fail "--origin is required"
[[ -n "$EXPECTED_OCS" ]] || fail "--expected-ocs-version must not be empty"
command -v curl >/dev/null 2>&1 || fail "curl is required"
command -v python3 >/dev/null 2>&1 || fail "python3 is required"

# Validate and normalize the origin. Keep the check in Python so URL parsing is
# consistent and placeholders cannot slip through.
if ! ORIGIN=$(python3 - "$ORIGIN" "$ALLOW_HTTP_LOCAL" <<'PY'
import ipaddress
import re
import sys
from urllib.parse import urlsplit

raw, allow_http_local = sys.argv[1], sys.argv[2] == "1"
if not raw:
    raise SystemExit("origin must not be empty")
if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in raw):
    raise SystemExit("origin contains whitespace or control characters")
if re.search(r"REPLACE_WITH|example\.invalid|PLACEHOLDER", raw, re.IGNORECASE):
    raise SystemExit("origin still contains a placeholder value")
if "\\" in raw or any(ch in raw for ch in "\"'`"):
    raise SystemExit("origin contains unsafe characters")
parts = urlsplit(raw)
if parts.scheme not in ("https", "http"):
    raise SystemExit("origin must use https://")
if parts.scheme == "http":
    if not allow_http_local:
        raise SystemExit("origin must use https:// (use --allow-http-local only for loopback tests)")
    host = parts.hostname or ""
    try:
        is_loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback:
        raise SystemExit("--allow-http-local permits only loopback http origins")
if not parts.hostname:
    raise SystemExit("origin must include a host")
if parts.username is not None or parts.password is not None:
    raise SystemExit("origin must not contain credentials")
if parts.query or parts.fragment:
    raise SystemExit("origin must not contain a query or fragment")
if parts.path not in ("",):
    raise SystemExit("origin must not contain a path (remove any trailing /)")
if parts.port is not None and not (1 <= parts.port <= 65535):
    raise SystemExit("origin port is out of range")
print(f"{parts.scheme}://{parts.netloc}")
PY
); then
  exit 2
fi

AUTH_REQUESTED=0
if [[ -n "$TOKEN_ENV" ]]; then
  [[ "$TOKEN_ENV" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || fail "--bearer-token-env must be a valid environment variable name"
  TOKEN="${!TOKEN_ENV:-}"
  [[ -n "$TOKEN" ]] || fail "environment variable $TOKEN_ENV is empty or not set"
  # OAuth bearer tokens are printable ASCII without whitespace. Rejecting
  # newlines/control characters also prevents curl config injection.
  [[ "$TOKEN" =~ ^[A-Za-z0-9._~+/=:-]+$ ]] || fail "token in $TOKEN_ENV contains unsupported characters"
  AUTH_REQUESTED=1
else
  TOKEN=""
fi

TMP_RUN=$(mktemp -d "${TMPDIR:-/tmp}/aeroforge-staging-verify.XXXXXX") || fail "cannot create temporary directory"
cleanup() {
  rm -rf "$TMP_RUN"
}
trap cleanup EXIT

# Fetch one path. Status and curl exit code are saved to a meta file; header and
# body files are parsed later by Python. Never follow redirects: the public
# origin should answer directly.
request() {
  local name=$1
  local method=$2
  local path=$3
  local body=${4:-}
  local headers="$TMP_RUN/$name.headers"
  local bodyfile="$TMP_RUN/$name.body"
  local meta="$TMP_RUN/$name.meta"
  local errfile="$TMP_RUN/$name.err"
  local status rc=0
  local -a args=(
    --silent --show-error --max-time 30
    --dump-header "$headers"
    --output "$bodyfile"
    --write-out '%{http_code}'
    --request "$method"
  )
  if [[ "$method" == "POST" ]]; then
    args+=(--header 'Content-Type: application/json' --data-binary "$body")
  fi
  status=$(curl "${args[@]}" "$ORIGIN$path" 2>"$errfile") || rc=$?
  printf 'status=%s\nrc=%s\n' "${status:-000}" "$rc" > "$meta"
}

request healthz GET /healthz
request app_root GET /
request app_version GET /app/VERSION.json
request app_license GET /app/LICENSE
request job_config GET /job-service-config.json
request intent_unauth POST /v1/cad/intent '{"prompt":"make a 2D wedge with a 11 degree ramp"}'
request headers_meta GET /_headers
request vercel_meta GET /vercel.json
request health_live GET /health/live
request health_ready GET /health/ready

# Optional authenticated check. Read the public projectId from the served
# config, then post a valid wedge prompt with the bearer token supplied via the
# config stdin stream (not argv) so the token does not appear in process args.
if [[ "$AUTH_REQUESTED" == "1" ]]; then
  PROJECT_ID=$(python3 - "$TMP_RUN/job_config.body" <<'PY'
import json
import re
import sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    print("")
    raise SystemExit(0)
value = data.get("projectId") if isinstance(data, dict) else None
if isinstance(value, str) and re.fullmatch(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", value
):
    print(value)
else:
    print("")
PY
)
  if [[ -n "$PROJECT_ID" ]]; then
    status_rc=0
    status=$(printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" | curl \
      --silent --show-error --max-time 30 --config - \
      --dump-header "$TMP_RUN/intent_auth.headers" \
      --output "$TMP_RUN/intent_auth.body" \
      --write-out '%{http_code}' \
      --request POST \
      --header "X-Project-ID: $PROJECT_ID" \
      --header 'Content-Type: application/json' \
      --data-binary '{"prompt":"make a 2D wedge with a 11 degree ramp"}' \
      "$ORIGIN/v1/cad/intent" 2>"$TMP_RUN/intent_auth.err") || status_rc=$?
    printf 'status=%s\nrc=%s\n' "${status:-000}" "$status_rc" > "$TMP_RUN/intent_auth.meta"
  else
    printf 'status=000\nrc=2\n' > "$TMP_RUN/intent_auth.meta"
  fi
fi

set +e
python3 - "$TMP_RUN" "$ORIGIN" "$EXPECTED_OCS" "$EXPECT_GATE" "$ALLOW_HTTP_LOCAL" "$AUTH_REQUESTED" <<'PY'
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

TMP = Path(sys.argv[1])
ORIGIN = sys.argv[2]
EXPECTED_OCS = sys.argv[3]
EXPECT_GATE = sys.argv[4]
ALLOW_HTTP_LOCAL = sys.argv[5] == "1"
AUTH_REQUESTED = sys.argv[6] == "1"

PLACEHOLDER = re.compile(r"REPLACE_WITH|example\.invalid|PLACEHOLDER", re.I)
UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

checks: list[dict[str, object]] = []


def add(name: str, ok: bool, detail: str, required: bool = True) -> None:
    checks.append({"name": name, "ok": bool(ok), "required": bool(required), "detail": detail})


def read_meta(name: str) -> dict[str, str]:
    meta = {"status": "000", "rc": "1"}
    path = TMP / f"{name}.meta"
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                meta[key.strip()] = value.strip()
    return meta


def status_of(name: str) -> tuple[int, int, dict[str, str]]:
    meta = read_meta(name)
    try:
        status = int(meta.get("status") or 0)
    except ValueError:
        status = 0
    try:
        rc = int(meta.get("rc") or 1)
    except ValueError:
        rc = 1
    return status, rc, meta


def read_headers(name: str) -> dict[str, str]:
    path = TMP / f"{name}.headers"
    headers: dict[str, str] = {}
    if not path.exists():
        return headers
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.rstrip("\r")
        if not line:
            continue
        if line.startswith("HTTP/"):
            # Keep only the final response header block.
            headers = {}
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    return headers


def read_body(name: str) -> str:
    path = TMP / f"{name}.body"
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def forbidden_config_keys(value: object, prefix: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = re.sub(r"[-_]", "", str(key).lower())
            if (
                "secret" in normalized
                or "password" in normalized
                or normalized in {
                    "token",
                    "accesstoken",
                    "refreshtoken",
                    "idtoken",
                    "privatekey",
                    "sessiontoken",
                }
            ):
                found.append(f"{prefix}{key}")
            found.extend(forbidden_config_keys(child, f"{prefix}{key}."))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(forbidden_config_keys(child, f"{prefix}{index}."))
    return found


def check_url(value: object, label: str, *, require_https: bool = True) -> list[str]:
    problems: list[str] = []
    if not isinstance(value, str) or not value:
        return [f"{label} is missing"]
    if PLACEHOLDER.search(value):
        problems.append(f"{label} contains a placeholder")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        problems.append(f"{label} contains control characters")
        return problems
    parts = urlsplit(value)
    if require_https:
        if parts.scheme != "https":
            problems.append(f"{label} must use https://")
    elif parts.scheme not in ("https", "http"):
        problems.append(f"{label} must be an http(s) URL")
    if parts.username is not None or parts.password is not None:
        problems.append(f"{label} must not contain credentials")
    if not parts.hostname:
        problems.append(f"{label} must include a host")
    return problems


# 1. Container probe.
status, rc, _ = status_of("healthz")
body = read_body("healthz").strip()
add(
    "healthz",
    rc == 0 and status == 200 and body == "ok",
    f"status={status} curl_rc={rc} body={'ok' if body == 'ok' else body[:32]!r}",
)

# 2. App root and CSP.
root_headers = read_headers("app_root")
status, rc, _ = status_of("app_root")
csp = root_headers.get("content-security-policy", "")
csp_problems: list[str] = []
if rc != 0:
    csp_problems.append(f"curl_rc={rc}")
if status != 200:
    csp_problems.append(f"status={status}")
for directive in ("default-src 'none'", "connect-src 'self'", "frame-src 'self'"):
    if directive not in csp:
        csp_problems.append(f"missing CSP directive {directive}")
if not re.search(r"sha256-[A-Za-z0-9+/=]+", csp):
    csp_problems.append("CSP has no build sha256 hash")
if re.search(r"https?://", csp, re.I):
    csp_problems.append("CSP allows a remote source")
add(
    "app_root_csp",
    not csp_problems,
    "status=200 CSP has build hash and same-origin directives"
    if not csp_problems
    else "; ".join(csp_problems),
)

# 3. App security headers.
security_problems: list[str] = []
hsts = root_headers.get("strict-transport-security", "")
if not re.search(r"max-age=\d+", hsts, re.I):
    security_problems.append("missing Strict-Transport-Security max-age")
if root_headers.get("x-content-type-options", "").lower() != "nosniff":
    security_problems.append("X-Content-Type-Options is not nosniff")
if root_headers.get("x-frame-options", "").lower() != "deny":
    security_problems.append("X-Frame-Options is not DENY")
if root_headers.get("referrer-policy", "").lower() != "no-referrer":
    security_problems.append("Referrer-Policy is not no-referrer")
add(
    "app_security_headers",
    not security_problems,
    "HSTS, nosniff, DENY, no-referrer present"
    if not security_problems
    else "; ".join(security_problems),
)

# 4. OpenCADStudio version.
status, rc, _ = status_of("app_version")
version_problems: list[str] = []
version_tag = None
if rc != 0:
    version_problems.append(f"curl_rc={rc}")
if status != 200:
    version_problems.append(f"status={status}")
if read_headers("app_version").get("content-security-policy"):
    version_problems.append("/app/VERSION.json carries a Content-Security-Policy header")
try:
    version_data = json.loads(read_body("app_version"))
except json.JSONDecodeError:
    version_data = None
    version_problems.append("response is not JSON")
if isinstance(version_data, dict):
    version_tag = version_data.get("tag")
    if version_tag != EXPECTED_OCS:
        version_problems.append(f"tag={version_tag!r} expected={EXPECTED_OCS!r}")
else:
    version_problems.append("response is not a JSON object")
add(
    "app_version",
    not version_problems,
    f"status={status} tag={version_tag!r} expected={EXPECTED_OCS!r}"
    if not version_problems
    else "; ".join(version_problems),
)

# 5. OpenCADStudio LICENSE and no app CSP on /app/.
status, rc, _ = status_of("app_license")
license_headers = read_headers("app_license")
license_body = read_body("app_license")
license_problems: list[str] = []
if rc != 0:
    license_problems.append(f"curl_rc={rc}")
if status != 200:
    license_problems.append(f"status={status}")
if not license_body.strip():
    license_problems.append("LICENSE body is empty")
if license_headers.get("content-security-policy"):
    license_problems.append("/app/LICENSE carries a Content-Security-Policy header")
if license_headers.get("x-content-type-options", "").lower() != "nosniff":
    license_problems.append("/app/LICENSE is missing X-Content-Type-Options nosniff")
add(
    "app_license",
    not license_problems,
    f"status={status} LICENSE reachable without the app CSP"
    if not license_problems
    else "; ".join(license_problems),
)

# 6. Public job-service config.
status, rc, _ = status_of("job_config")
config_headers = read_headers("job_config")
config_problems: list[str] = []
config: object = None
if rc != 0:
    config_problems.append(f"curl_rc={rc}")
if status != 200:
    config_problems.append(f"status={status}")
if "application/json" not in config_headers.get("content-type", "").lower():
    config_problems.append("Content-Type is not application/json")
if "no-store" not in config_headers.get("cache-control", "").lower():
    config_problems.append("Cache-Control is missing no-store")
try:
    config = json.loads(read_body("job_config"))
except json.JSONDecodeError:
    config_problems.append("response is not valid JSON")
if not isinstance(config, dict):
    if config is not None:
        config_problems.append("response is not a JSON object")
    config = {}

if isinstance(config, dict) and config:
    if config.get("schemaVersion") != "aeroforge.job-service.v1":
        config_problems.append("schemaVersion is not aeroforge.job-service.v1")
    project_id = config.get("projectId")
    if not isinstance(project_id, str) or not UUID_RE.match(project_id):
        config_problems.append("projectId is not a UUID")
    issuer = config.get("issuer")
    config_problems.extend(check_url(issuer, "issuer", require_https=True))
    if isinstance(issuer, str) and not ALLOW_HTTP_LOCAL:
        if not (issuer == ORIGIN or issuer.startswith(ORIGIN + "/")):
            config_problems.append("issuer is not on the app origin")
    for key in ("clientId", "audience"):
        value = config.get(key)
        if not isinstance(value, str) or not value.strip() or re.search(r"\s", value):
            config_problems.append(f"{key} must be a non-empty value without whitespace")
        elif PLACEHOLDER.search(value):
            config_problems.append(f"{key} contains a placeholder")
    scopes = config.get("scopes")
    if not isinstance(scopes, list) or not scopes:
        config_problems.append("scopes must be a non-empty array")
    else:
        for scope in scopes:
            if (
                not isinstance(scope, str)
                or not scope
                or any(ord(ch) <= 0x20 or ord(ch) > 0x7E for ch in scope)
            ):
                config_problems.append("scopes contains an invalid scope token")
                break
        if "openid" not in scopes:
            config_problems.append("scopes must include openid")
    for key in ("authorizationEndpoint", "tokenEndpoint"):
        value = config.get(key)
        if (
            not isinstance(value, str)
            or not value.startswith("/")
            or value.startswith("//")
            or "\\" in value
            or "#" in value
            or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)
            or PLACEHOLDER.search(value)
        ):
            config_problems.append(f"{key} must be a same-origin absolute /oidc path")
    redirect_uri = config.get("redirectUri")
    redirect_problems = check_url(
        redirect_uri, "redirectUri", require_https=not ALLOW_HTTP_LOCAL
    )
    config_problems.extend(redirect_problems)
    if isinstance(redirect_uri, str):
        parts = urlsplit(redirect_uri)
        if f"{parts.scheme}://{parts.netloc}" != ORIGIN:
            config_problems.append("redirectUri must use the app origin")
        if parts.query or parts.fragment:
            config_problems.append("redirectUri must not contain a query or hash")
        if not parts.path.startswith("/"):
            config_problems.append("redirectUri path must start with /")
    for key in forbidden_config_keys(config):
        config_problems.append(f"public config contains a secret/token field: {key}")
else:
    config_problems.append("public config is not a populated JSON object")

config_summary = ""
if isinstance(config, dict) and config:
    config_summary = (
        f" issuer={config.get('issuer')!r} audience={config.get('audience')!r}"
        f" clientId={config.get('clientId')!r}"
    )
add(
    "job_service_config",
    not config_problems,
    f"status={status} Cache-Control=no-store{config_summary}"
    if not config_problems
    else "; ".join(dict.fromkeys(config_problems)),
)

# 7. Unauthenticated intent must be rejected with Bearer challenge.
status, rc, _ = status_of("intent_unauth")
intent_headers = read_headers("intent_unauth")
www_auth = intent_headers.get("www-authenticate", "")
auth_problems: list[str] = []
if rc != 0:
    auth_problems.append(f"curl_rc={rc}")
if status != 401:
    auth_problems.append(f"status={status} expected=401")
if not www_auth.lower().startswith("bearer"):
    auth_problems.append(f"WWW-Authenticate={www_auth!r} expected Bearer")
add(
    "intent_requires_auth",
    not auth_problems,
    f"status={status} WWW-Authenticate={www_auth!r}"
    if not auth_problems
    else "; ".join(auth_problems),
)

# 8. Static-host metadata must be hidden.
status_headers, rc_headers, _ = status_of("headers_meta")
status_vercel, rc_vercel, _ = status_of("vercel_meta")
meta_problems: list[str] = []
if rc_headers != 0 or status_headers != 404:
    meta_problems.append(f"/_headers status={status_headers} curl_rc={rc_headers} expected=404")
if rc_vercel != 0 or status_vercel != 404:
    meta_problems.append(f"/vercel.json status={status_vercel} curl_rc={rc_vercel} expected=404")
add(
    "static_metadata_hidden",
    not meta_problems,
    "/_headers=404 /vercel.json=404"
    if not meta_problems
    else "; ".join(meta_problems),
)

# 9. API live probe.
status, rc, _ = status_of("health_live")
live_body: object = None
live_problems: list[str] = []
if rc != 0:
    live_problems.append(f"curl_rc={rc}")
if status != 200:
    live_problems.append(f"status={status}")
try:
    live_body = json.loads(read_body("health_live"))
except json.JSONDecodeError:
    live_problems.append("response is not JSON")
if isinstance(live_body, dict):
    if live_body.get("status") != "ok":
        live_problems.append(f"body.status={live_body.get('status')!r} expected='ok'")
else:
    live_problems.append("response is not a JSON object")
add(
    "health_live",
    not live_problems,
    f"status={status} body.status=ok" if not live_problems else "; ".join(live_problems),
)

# 10. API readiness; always report the observed gate state.
status, rc, _ = status_of("health_ready")
ready_body: object = None
ready_problems: list[str] = []
if rc != 0:
    ready_problems.append(f"curl_rc={rc}")
if status not in (200, 503):
    ready_problems.append(f"status={status} expected 200 or 503")
try:
    ready_body = json.loads(read_body("health_ready"))
except json.JSONDecodeError:
    ready_body = None
    ready_problems.append("response is not JSON")
ready_value = None
findings_count = None
if isinstance(ready_body, dict):
    ready_value = ready_body.get("ready")
    findings = ready_body.get("findings")
    findings_count = len(findings) if isinstance(findings, list) else None
    if not isinstance(ready_value, bool):
        ready_problems.append("body.ready is not a boolean")
    elif status == 200 and ready_value is not True:
        ready_problems.append("status 200 does not have ready=true")
    elif status == 503 and ready_value is not False:
        ready_problems.append("status 503 does not have ready=false")
else:
    ready_problems.append("response is not a JSON object")
add(
    "health_ready",
    not ready_problems,
    f"status={status} ready={ready_value} findings={findings_count}"
    if not ready_problems
    else "; ".join(ready_problems),
)

if EXPECT_GATE != "auto":
    expected_status = 200 if EXPECT_GATE == "enabled" else 503
    expected_ready = EXPECT_GATE == "enabled"
    gate_ok = (
        not ready_problems
        and status == expected_status
        and ready_value is expected_ready
    )
    add(
        "api_gate_expectation",
        gate_ok,
        f"expectation={EXPECT_GATE} observed status={status} ready={ready_value}"
        if gate_ok
        else (
            f"expectation={EXPECT_GATE} requires status={expected_status} ready={expected_ready}; "
            f"observed status={status} ready={ready_value}"
        ),
    )

# 11. Optional authenticated intent parsing check.
if AUTH_REQUESTED:
    status, rc, _ = status_of("intent_auth")
    auth_body: object = None
    auth_check_problems: list[str] = []
    if rc != 0:
        auth_check_problems.append(f"curl_rc={rc}")
    if status != 200:
        auth_check_problems.append(f"status={status} expected=200")
    try:
        auth_body = json.loads(read_body("intent_auth"))
    except json.JSONDecodeError:
        auth_check_problems.append("response is not JSON")
    schema = auth_body.get("schema") if isinstance(auth_body, dict) else None
    if schema != "aeroforge.cad-intent.v1":
        auth_check_problems.append(f"schema={schema!r} expected='aeroforge.cad-intent.v1'")
    add(
        "authenticated_cad_intent",
        not auth_check_problems,
        f"status={status} schema={schema!r}"
        if not auth_check_problems
        else "; ".join(dict.fromkeys(auth_check_problems)),
    )

required_failed = [check for check in checks if check["required"] and not check["ok"]]
result = "PASS" if not required_failed else "FAIL"
evidence = {
    "schema": "aeroforge.production-staging-evidence.v1",
    "captured_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "origin": ORIGIN,
    "expected_ocs_version": EXPECTED_OCS,
    "api_gate_expectation": EXPECT_GATE,
    "checks": checks,
    "summary": {
        "result": result,
        "required_total": sum(1 for check in checks if check["required"]),
        "required_passed": sum(1 for check in checks if check["required"] and check["ok"]),
        "required_failed": len(required_failed),
        "failed_checks": [check["name"] for check in required_failed],
    },
}
summary_lines = []
for check in checks:
    marker = "PASS" if check["ok"] else "FAIL"
    summary_lines.append(f"[{marker}] {check['name']}: {check['detail']}")
summary_lines.append(
    f"RESULT: {result} ({evidence['summary']['required_passed']}/"
    f"{evidence['summary']['required_total']} checks passed)"
)
(TMP / "evidence.json").write_text(
    json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
)
(TMP / "summary.txt").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
raise SystemExit(0 if result == "PASS" else 1)
PY
PY_RC=$?
set -e

if [[ ! -s "$TMP_RUN/summary.txt" || ! -s "$TMP_RUN/evidence.json" ]]; then
  fail "evidence generation failed"
fi

if [[ -n "$OUT" ]]; then
  out_dir=$(dirname "$OUT")
  if ! mkdir -p "$out_dir"; then
    fail "cannot create output directory: $out_dir"
  fi
  if [[ -d "$OUT" ]]; then
    fail "--out must be a file path, not a directory"
  fi
  if ! cp "$TMP_RUN/evidence.json" "$OUT"; then
    fail "cannot write evidence file: $OUT"
  fi
  cat "$TMP_RUN/summary.txt" >&2
else
  cat "$TMP_RUN/summary.txt" >&2
  cat "$TMP_RUN/evidence.json"
fi

exit "$PY_RC"
