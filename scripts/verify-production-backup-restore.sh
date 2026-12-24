#!/usr/bin/env bash
# Verify an AeroForge PostgreSQL backup and restore drill.
#
# This script dumps the source database with pg_dump, restores the custom-format
# dump into a disposable scratch target with pg_restore, and then verifies the
# migration ledger, key schema columns, and key table row-count queries.
#
# Connection strings are read only from environment variables:
#   AEROFORGE_BACKUP_SOURCE_DSN  source PostgreSQL URI
#   AEROFORGE_BACKUP_TARGET_DSN  disposable scratch PostgreSQL URI
#
# Optional:
#   AEROFORGE_BACKUP_MIGRATIONS_DIR  local migration SQL directory
#                                    (default: <repo>/integration/migrations)
#
# Usage:
#   AEROFORGE_BACKUP_SOURCE_DSN=postgresql://... \
#   AEROFORGE_BACKUP_TARGET_DSN=postgresql://... \
#   scripts/verify-production-backup-restore.sh [--allow-overwrite] [--dry-run]
#
# Security rules:
# - DSNs and passwords are never accepted as command-line arguments.
# - DSNs and passwords are never printed. Child connection settings are passed
#   through libpq environment variables in a private temporary directory.
# - The fixed target is refused when it already has tables unless
#   --allow-overwrite is explicit.
# - The temporary dump directory is mode 700 and is removed on exit, success or
#   failure (umask 077).
#
# Exit status: 0 = PASS/plan, 1 = backup/restore/verification failure,
#              2 = usage or safety precondition failure.
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SOURCE_ENV_NAME="AEROFORGE_BACKUP_SOURCE_DSN"
TARGET_ENV_NAME="AEROFORGE_BACKUP_TARGET_DSN"
MIGRATIONS_DIR="${AEROFORGE_BACKUP_MIGRATIONS_DIR:-$REPO_ROOT/integration/migrations}"

ALLOW_OVERWRITE=0
DRY_RUN=0

usage() {
    cat <<'EOF'
Usage: verify-production-backup-restore.sh [--allow-overwrite] [--dry-run]

Required environment (never pass connection strings as arguments):
  AEROFORGE_BACKUP_SOURCE_DSN   PostgreSQL URI for the source database.
  AEROFORGE_BACKUP_TARGET_DSN   PostgreSQL URI for an empty disposable scratch database.

Options:
  --allow-overwrite   Allow restoring into a target that already has tables.
                      The target must still be a disposable scratch database.
  --dry-run           Validate configuration and target emptiness, then stop
                      before creating a backup or restoring.
  -h, --help          Show this help.

Optional environment:
  AEROFORGE_BACKUP_MIGRATIONS_DIR  Migration SQL directory used to verify the
                                   restored schema_migrations ledger.

Exit status: 0 = PASS/plan, 1 = backup/restore/verification failure,
             2 = usage or safety precondition failure.
EOF
}

fail_usage() {
    printf 'verify-production-backup-restore: %s\n' "$*" >&2
    exit 2
}

fail_run() {
    printf 'verify-production-backup-restore: FAIL - %s\n' "$*" >&2
    exit 1
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --allow-overwrite)
            ALLOW_OVERWRITE=1
            shift
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            # Do not echo an argument here: a caller might accidentally pass a
            # DSN or password as a positional argument.
            fail_usage "unsupported argument; pass connection strings only through $SOURCE_ENV_NAME and $TARGET_ENV_NAME (use --help)"
            ;;
    esac
done

SOURCE_DSN="${!SOURCE_ENV_NAME:-}"
TARGET_DSN="${!TARGET_ENV_NAME:-}"
[[ -n "$SOURCE_DSN" ]] || fail_usage "set $SOURCE_ENV_NAME to the source PostgreSQL URI"
[[ -n "$TARGET_DSN" ]] || fail_usage "set $TARGET_ENV_NAME to the scratch PostgreSQL URI"

for tool in python3 pg_dump pg_restore psql; do
    command -v "$tool" >/dev/null 2>&1 || fail_usage "$tool is required"
done

[[ -d "$MIGRATIONS_DIR" ]] || fail_usage "migration directory does not exist: $MIGRATIONS_DIR"

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/aeroforge-backup-restore.XXXXXX")"
chmod 700 "$WORKDIR"
cleanup() {
    if [[ -n "${WORKDIR:-}" && -d "$WORKDIR" ]]; then
        rm -rf -- "$WORKDIR" || true
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Convert one PostgreSQL URI into libpq environment assignments without passing
# the URI or password in a child process argument list.
parse_dsn_env() {
    local dsn="$1"
    local env_out="$2"
    local id_out="$3"
    local label="$4"
    if ! DSN_INPUT="$dsn" python3 - "$env_out" "$id_out" 2>"$WORKDIR/parse-${label}.log" <<'PY'
import os
from pathlib import Path
import shlex
import sys
from urllib.parse import parse_qsl, unquote, urlsplit

env_out = Path(sys.argv[1])
id_out = Path(sys.argv[2])
raw = os.environ.get("DSN_INPUT", "").strip()
if not raw:
    raise SystemExit("empty DSN")
if not (raw.startswith("postgresql://") or raw.startswith("postgres://")):
    raise SystemExit("DSN must use postgres:// or postgresql://")
try:
    parts = urlsplit(raw)
    netloc_port = parts.port
except ValueError:
    raise SystemExit("DSN is malformed")

ALLOWED_QUERY = {
    "host": "PGHOST",
    "hostaddr": "PGHOSTADDR",
    "port": "PGPORT",
    "user": "PGUSER",
    "password": "PGPASSWORD",
    "dbname": "PGDATABASE",
    "sslmode": "PGSSLMODE",
    "sslrootcert": "PGSSLROOTCERT",
    "sslcert": "PGSSLCERT",
    "sslkey": "PGSSLKEY",
    "sslpassword": "PGSSLPASSWORD",
    "connect_timeout": "PGCONNECT_TIMEOUT",
    "application_name": "PGAPPNAME",
    "options": "PGOPTIONS",
    "channel_binding": "PGCHANNELBINDING",
    "gssencmode": "PGGSSENCMODE",
    "target_session_attrs": "PGTARGETSESSIONATTRS",
}
query = {}
for key, value in parse_qsl(parts.query, keep_blank_values=True):
    if key not in ALLOWED_QUERY:
        raise SystemExit("unsupported DSN query parameter")
    if key in query:
        raise SystemExit("duplicate DSN query parameter")
    query[key] = value

netloc_host = parts.hostname
netloc_user = unquote(parts.username) if parts.username is not None else None
netloc_password = unquote(parts.password) if parts.password is not None else None
path_db = unquote(parts.path[1:]) if parts.path.startswith("/") else ""

def choose(netloc_value, query_key, label):
    query_value = query.get(query_key)
    if netloc_value and query_value and netloc_value != query_value:
        raise SystemExit(f"conflicting DSN {label}")
    return query_value if query_value else netloc_value

host = choose(netloc_host, "host", "host")
hostaddr = query.get("hostaddr")
user = choose(netloc_user, "user", "user")
password = choose(netloc_password, "password", "password")
dbname = choose(path_db, "dbname", "database name")
port = choose(str(netloc_port) if netloc_port is not None else None, "port", "port")

if not host and not hostaddr:
    raise SystemExit("DSN must specify a host or hostaddr")
if not dbname:
    raise SystemExit("DSN must specify a database name")
if port is not None:
    if not port.isdigit() or not (1 <= int(port) <= 65535):
        raise SystemExit("DSN port is invalid")
    port = str(int(port))
else:
    port = "5432"

env = {}
if host:
    env["PGHOST"] = host
if hostaddr:
    env["PGHOSTADDR"] = hostaddr
env["PGPORT"] = port
if user:
    env["PGUSER"] = user
if password:
    env["PGPASSWORD"] = password
env["PGDATABASE"] = dbname
for key, value in query.items():
    if key in ("host", "hostaddr", "port", "user", "password", "dbname"):
        continue
    if value:
        env[ALLOWED_QUERY[key]] = value

env_out.write_text(
    "".join(f"export {key}={shlex.quote(value)}\n" for key, value in env.items()),
    encoding="utf-8",
)
os.chmod(env_out, 0o600)
identity = "|".join(
    (
        env.get("PGHOST", "").lower(),
        env.get("PGHOSTADDR", ""),
        env.get("PGPORT", ""),
        env.get("PGDATABASE", ""),
    )
)
id_out.write_text(identity + "\n", encoding="utf-8")
os.chmod(id_out, 0o600)
PY
    then
        fail_usage "invalid $label DSN; use a PostgreSQL URI with supported parameters"
    fi
}

parse_dsn_env "$SOURCE_DSN" "$WORKDIR/source.env" "$WORKDIR/source.id" "source"
parse_dsn_env "$TARGET_DSN" "$WORKDIR/target.env" "$WORKDIR/target.id" "target"

if [[ "$(cat "$WORKDIR/source.id")" == "$(cat "$WORKDIR/target.id")" ]]; then
    fail_usage "source and target point to the same database; use a disposable scratch target"
fi

print_redacted_log() {
    local title="$1"
    local log="$2"
    printf 'verify-production-backup-restore: FAIL - %s\n' "$title" >&2
    [[ -s "$log" ]] || return 0
    python3 - "$log" <<'PY' >&2
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote, unquote, urlsplit

text = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
secrets = set()
for name in ("AEROFORGE_BACKUP_SOURCE_DSN", "AEROFORGE_BACKUP_TARGET_DSN"):
    raw = os.environ.get(name, "").strip()
    if not raw:
        continue
    secrets.add(raw)
    try:
        password = urlsplit(raw).password
    except ValueError:
        password = None
    if password:
        decoded = unquote(password)
        secrets.update((password, decoded, quote(decoded, safe="")))
for secret in sorted((item for item in secrets if item), key=len, reverse=True):
    text = text.replace(secret, "<redacted>")
text = re.sub(r"postgres(?:ql)?://[^\s'\"]+", "<redacted-dsn>", text, flags=re.IGNORECASE)
text = re.sub(r"(?i)(password\s*=\s*)\S+", r"\1<redacted>", text)
lines = [line for line in text.splitlines() if line.strip()]
for line in lines[-20:]:
    print(line)
PY
}

run_psql_query() {
    local env_file="$1"
    local sql="$2"
    local out_file="$3"
    local log_file="$4"
    if ! ( set -a; . "$env_file"; set +a; psql -X -A -t -q -w -v ON_ERROR_STOP=1 <<<"$sql" ) >"$out_file" 2>"$log_file"; then
        return 1
    fi
}

TARGET_TABLE_COUNT_SQL="SELECT count(*) FROM information_schema.tables WHERE table_schema NOT LIKE 'pg%' AND table_schema <> 'information_schema' AND table_type = 'BASE TABLE';"
if ! run_psql_query "$WORKDIR/target.env" "$TARGET_TABLE_COUNT_SQL" "$WORKDIR/target-tables.out" "$WORKDIR/target-tables.log"; then
    print_redacted_log "could not inspect the scratch target; check connectivity and privileges" "$WORKDIR/target-tables.log"
    exit 1
fi
TARGET_TABLE_COUNT="$(tr -d '[:space:]' < "$WORKDIR/target-tables.out")"
if [[ ! "$TARGET_TABLE_COUNT" =~ ^[0-9]+$ ]]; then
    fail_run "scratch target inspection returned an invalid table count"
fi
if [[ "$TARGET_TABLE_COUNT" != "0" && "$ALLOW_OVERWRITE" != "1" ]]; then
    fail_usage "target database is not empty ($TARGET_TABLE_COUNT existing base table(s)); use a disposable scratch database or pass --allow-overwrite"
fi

if [[ "$DRY_RUN" == "1" ]]; then
    printf 'verify-production-backup-restore: DRY RUN PASS\n'
    printf '  source and target are distinct\n'
    printf '  target base table count: %s\n' "$TARGET_TABLE_COUNT"
    printf '  migration directory: %s\n' "$MIGRATIONS_DIR"
    printf '  no backup or restore was run\n'
    exit 0
fi

BACKUP_FILE="$WORKDIR/aeroforge.dump"
if ! ( set -a; . "$WORKDIR/source.env"; set +a
    pg_dump --format=custom --no-owner --no-privileges --no-password --file="$BACKUP_FILE" ) >"$WORKDIR/pg_dump.log" 2>&1; then
    print_redacted_log "pg_dump failed; backup was not created" "$WORKDIR/pg_dump.log"
    exit 1
fi

if [[ ! -s "$BACKUP_FILE" ]]; then
    fail_run "pg_dump did not create a non-empty backup file"
fi
if [[ -n "$(find "$BACKUP_FILE" -perm /077 -print -quit)" ]]; then
    fail_run "backup file permissions are too open; expected owner-only access"
fi
BACKUP_BYTES="$(wc -c < "$BACKUP_FILE" | tr -d '[:space:]')"

if ! ( set -a; . "$WORKDIR/target.env"; set +a
    pg_restore --clean --if-exists --no-owner --no-privileges --file=- "$BACKUP_FILE" | psql -X -q -w -v ON_ERROR_STOP=1 ) >"$WORKDIR/restore.log" 2>&1; then
    print_redacted_log "pg_restore or psql restore failed on the scratch target" "$WORKDIR/restore.log"
    exit 1
fi

MIGRATION_SQL="SELECT version || '|' || checksum FROM schema_migrations ORDER BY version;"
if ! run_psql_query "$WORKDIR/target.env" "$MIGRATION_SQL" "$WORKDIR/migrations.out" "$WORKDIR/migrations.log"; then
    print_redacted_log "restored schema_migrations ledger could not be read" "$WORKDIR/migrations.log"
    exit 1
fi

if ! python3 - "$MIGRATIONS_DIR" "$WORKDIR/migrations.out" <<'PY'
from hashlib import sha256
from pathlib import Path
import sys

migrations_dir = Path(sys.argv[1])
ledger_file = Path(sys.argv[2])
expected = {}
for path in sorted(migrations_dir.glob("*.sql")):
    if not path.is_file():
        continue
    expected[path.name] = sha256(path.read_bytes()).hexdigest()
if not expected:
    raise SystemExit("no local migration files found")

actual = {}
for line in ledger_file.read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line:
        continue
    version, separator, checksum = line.partition("|")
    version = version.strip()
    checksum = checksum.strip()
    if not separator or not version or not checksum:
        raise SystemExit("schema_migrations contains a malformed row")
    if version in actual:
        raise SystemExit(f"schema_migrations contains a duplicate version: {version}")
    actual[version] = checksum

if actual != expected:
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    changed = sorted(
        version
        for version in set(expected) & set(actual)
        if expected[version] != actual[version]
    )
    details = []
    if missing:
        details.append("missing: " + ", ".join(missing))
    if extra:
        details.append("unexpected: " + ", ".join(extra))
    if changed:
        details.append("checksum mismatch: " + ", ".join(changed))
    raise SystemExit("schema_migrations does not match local migration files (" + "; ".join(details) + ")")

print(f"migrations: {len(actual)} matched local migration files")
PY
then
    fail_run "restored migration ledger verification failed"
fi

COLUMN_SQL="SELECT table_name || '.' || column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name IN ('schema_migrations', 'tenants', 'users', 'projects', 'project_members', 'jobs', 'job_events', 'idempotency_keys', 'artifacts', 'audit_events') ORDER BY 1;"
if ! run_psql_query "$WORKDIR/target.env" "$COLUMN_SQL" "$WORKDIR/columns.out" "$WORKDIR/columns.log"; then
    print_redacted_log "restored schema columns could not be read" "$WORKDIR/columns.log"
    exit 1
fi

if ! python3 - "$WORKDIR/columns.out" <<'PY'
from pathlib import Path
import sys

expected = {
    "schema_migrations.version",
    "schema_migrations.checksum",
    "schema_migrations.applied_at",
    "tenants.id",
    "tenants.external_subject",
    "tenants.name",
    "tenants.created_at",
    "users.id",
    "users.tenant_id",
    "users.subject",
    "users.email",
    "users.roles",
    "users.created_at",
    "projects.id",
    "projects.tenant_id",
    "projects.name",
    "projects.created_by",
    "projects.created_at",
    "project_members.tenant_id",
    "project_members.project_id",
    "project_members.user_id",
    "project_members.role",
    "jobs.id",
    "jobs.tenant_id",
    "jobs.project_id",
    "jobs.submitted_by",
    "jobs.engine",
    "jobs.request_json",
    "jobs.status",
    "jobs.cancel_requested",
    "jobs.attempt",
    "jobs.worker_id",
    "jobs.error_code",
    "jobs.error_detail",
    "jobs.created_at",
    "jobs.started_at",
    "jobs.finished_at",
    "jobs.heartbeat_at",
    "jobs.updated_at",
    "jobs.max_attempts",
    "job_events.job_id",
    "job_events.sequence",
    "job_events.event",
    "job_events.payload",
    "job_events.created_at",
    "idempotency_keys.tenant_id",
    "idempotency_keys.key_sha256",
    "idempotency_keys.request_sha256",
    "idempotency_keys.job_id",
    "idempotency_keys.response_json",
    "idempotency_keys.created_at",
    "artifacts.id",
    "artifacts.tenant_id",
    "artifacts.project_id",
    "artifacts.job_id",
    "artifacts.object_key",
    "artifacts.sha256",
    "artifacts.bytes",
    "artifacts.media_type",
    "artifacts.manifest_json",
    "artifacts.created_at",
    "artifacts.expires_at",
    "artifacts.name",
    "audit_events.tenant_id",
    "audit_events.sequence",
    "audit_events.actor_subject",
    "audit_events.action",
    "audit_events.outcome",
    "audit_events.subject",
    "audit_events.detail",
    "audit_events.created_at",
}
actual = {
    line.strip()
    for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
    if line.strip()
}
missing = sorted(expected - actual)
if missing:
    raise SystemExit("restored schema is missing expected columns: " + ", ".join(missing))
tables = {item.split(".", 1)[0] for item in actual}
print(f"structure: {len(tables)} key tables and {len(expected)} expected columns verified")
PY
then
    fail_run "restored schema structure verification failed"
fi

COUNTS_SQL="SELECT 'tenants|' || count(*) FROM tenants
UNION ALL SELECT 'users|' || count(*) FROM users
UNION ALL SELECT 'projects|' || count(*) FROM projects
UNION ALL SELECT 'project_members|' || count(*) FROM project_members
UNION ALL SELECT 'jobs|' || count(*) FROM jobs
UNION ALL SELECT 'job_events|' || count(*) FROM job_events
UNION ALL SELECT 'idempotency_keys|' || count(*) FROM idempotency_keys
UNION ALL SELECT 'artifacts|' || count(*) FROM artifacts
UNION ALL SELECT 'audit_events|' || count(*) FROM audit_events
ORDER BY 1;"
if ! run_psql_query "$WORKDIR/target.env" "$COUNTS_SQL" "$WORKDIR/counts.out" "$WORKDIR/counts.log"; then
    print_redacted_log "restored key table row counts could not be read" "$WORKDIR/counts.log"
    exit 1
fi

if ! python3 - "$WORKDIR/counts.out" <<'PY'
from pathlib import Path
import sys

expected = (
    "artifacts",
    "audit_events",
    "idempotency_keys",
    "job_events",
    "jobs",
    "project_members",
    "projects",
    "tenants",
    "users",
)
counts = {}
for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line:
        continue
    name, separator, raw_count = line.partition("|")
    if not separator or name in counts or not raw_count.isdigit():
        raise SystemExit("restored row-count output is malformed")
    counts[name] = int(raw_count)
if set(counts) != set(expected):
    missing = sorted(set(expected) - set(counts))
    extra = sorted(set(counts) - set(expected))
    raise SystemExit(f"restored row-count table set mismatch (missing={missing}, extra={extra})")
summary = " ".join(f"{name}={counts[name]}" for name in expected)
print(f"row counts: {summary}")
PY
then
    fail_run "restored key table row-count verification failed"
fi

printf 'verify-production-backup-restore: PASS\n'
printf '  backup bytes: %s\n' "$BACKUP_BYTES"
printf '  source and target are distinct; backup and restore completed\n'
printf '  backup and restore permissions used umask 077; temporary files cleaned\n'
