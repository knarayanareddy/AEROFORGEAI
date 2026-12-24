#!/usr/bin/env bash
# Run the PostgreSQL-gated production integration tests against a disposable
# local PostgreSQL cluster. No system PostgreSQL installation is required when
# a pgserver package is available under /tmp or the active Python environment.
#
# Usage:
#   scripts/run-production-pg-tests.sh [unittest module ...]
#
# Environment overrides:
#   PGBIN       PostgreSQL bin directory containing initdb, pg_ctl, psql
#   PYTHON      Python interpreter with integration dependencies installed
#   KEEP_PGDATA 1 keeps the temporary cluster and prints its path (debug only)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-/tmp/af-py311-venv/bin/python}"
if [[ ! -x "$PYTHON" ]]; then
  PYTHON="$(command -v python3)"
fi

find_pgbin() {
  if [[ -n "${PGBIN:-}" && -x "${PGBIN}/initdb" ]]; then
    printf '%s\n' "$PGBIN"
    return 0
  fi
  if command -v pg_config >/dev/null 2>&1; then
    local bindir
    bindir="$(pg_config --bindir 2>/dev/null || true)"
    if [[ -x "${bindir}/initdb" ]]; then
      printf '%s\n' "$bindir"
      return 0
    fi
  fi
  local candidate
  for candidate in \
    /tmp/af-ci-venv/lib/python*/site-packages/pgserver/pginstall/bin \
    /tmp/af-py311-venv/lib/python*/site-packages/pgserver/pginstall/bin \
    "$ROOT"/.venv/lib/python*/site-packages/pgserver/pginstall/bin \
    /usr/lib/postgresql/*/bin; do
    if [[ -x "${candidate}/initdb" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

if ! PGBIN="$(find_pgbin)"; then
  echo "PostgreSQL binaries not found. Set PGBIN to a directory with initdb and pg_ctl." >&2
  exit 2
fi

PGWORK="$(mktemp -d /tmp/aeroforge-pg-verify.XXXXXX)"
PGDATA="${PGWORK}/data"
PGLOG="${PGWORK}/postgres.log"
PGSOCKET="${PGWORK}/socket"
mkdir -p "$PGSOCKET"

cleanup() {
  set +e
  "${PGBIN}/pg_ctl" -D "$PGDATA" -m fast stop >/dev/null 2>&1
  if [[ "${KEEP_PGDATA:-0}" == "1" ]]; then
    echo "kept disposable PostgreSQL cluster at ${PGDATA}"
  else
    rm -rf "$PGWORK"
  fi
}
trap cleanup EXIT

"${PGBIN}/initdb" -D "$PGDATA" -U aeroforge --auth=trust --encoding=UTF8 --locale=C.UTF-8 >/dev/null

# Ask the kernel for a free loopback port so parallel runs do not collide.
PGPORT="$("$PYTHON" - <<'PY'
import socket
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])
PY
)"

"${PGBIN}/pg_ctl" -D "$PGDATA" -l "$PGLOG" \
  -o "-h 127.0.0.1 -p ${PGPORT} -k ${PGSOCKET}" start >/dev/null
"${PGBIN}/createdb" -h 127.0.0.1 -p "$PGPORT" -U aeroforge aeroforge_test

for migration in "${ROOT}"/integration/migrations/00[1-4]_*.sql; do
  "${PGBIN}/psql" -v ON_ERROR_STOP=1 -q \
    -h 127.0.0.1 -p "$PGPORT" -U aeroforge -d aeroforge_test -f "$migration" >/dev/null
done

export AEROFORGE_TEST_POSTGRES_DSN="postgresql://aeroforge@127.0.0.1:${PGPORT}/aeroforge_test"
export PYTHONPATH="${ROOT}/integration${PYTHONPATH:+:${PYTHONPATH}}"
export PYTHONNOUSERSITE=1
if [[ -d /tmp/gllibs/root/usr/lib/x86_64-linux-gnu && -z "${LD_LIBRARY_PATH:-}" ]]; then
  export LD_LIBRARY_PATH="/tmp/gllibs/root/usr/lib/x86_64-linux-gnu:/tmp/pwlibs/root/usr/lib/x86_64-linux-gnu:/tmp/pwlibs/root/lib/x86_64-linux-gnu"
fi

if [[ "$#" -gt 0 ]]; then
  MODULES=("$@")
else
  MODULES=(
    tests.test_postgres_store_pg
    tests.test_production_api_pg
    tests.test_production_cad_pg
    tests.test_worker_pg
    tests.test_production_app_contract
  )
fi

cd "$ROOT/integration"
status=0
for module in "${MODULES[@]}"; do
  echo "=== ${module} ==="
  if ! "$PYTHON" -m unittest "$module" -v; then
    status=1
  fi
done
exit "$status"
