#!/usr/bin/env bash
# Combined verification gate for docs/cad-cam-production-readiness.md.
#
# This gate checks source behavior and local tests only. It does not replace a
# real controller dry run, Docker/Kubernetes staging, OIDC sign-in, or a
# production backup/restore drill.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -f /tmp/af-verify-env.sh ]]; then
  # Local sandbox helper; production CI provides its own Python environment.
  # shellcheck disable=SC1091
  source /tmp/af-verify-env.sh
fi

PY="${AEROFORGE_PYTHON:-${AF_VERIFY_PYTHON:-${PYTHON:-python3}}}"
if ! command -v "$PY" >/dev/null 2>&1; then
  if [[ -x /tmp/af-verify-venv/bin/python ]]; then
    PY=/tmp/af-verify-venv/bin/python
  else
    echo "error: no Python interpreter found for integration tests" >&2
    exit 1
  fi
fi

echo "== Shell syntax =="
bash -n scripts/verify-production-backup-restore.sh
bash -n scripts/check-cad-cam-production-readiness.sh

echo "== Python CAD/CAM, solver, and backup tests =="
PYTHONPATH=integration "$PY" -m unittest \
  integration/tests/test_cad_intent.py \
  integration/tests/test_cad_contract.py \
  integration/tests/test_cam_adapter.py \
  integration/tests/test_cam_general.py \
  integration/tests/test_cam_advanced.py \
  integration/tests/test_drawing_adapter.py \
  integration/tests/test_cad_runner.py \
  integration/tests/test_local_cad_job.py \
  integration/tests/test_solver_pod.py \
  integration/tests/test_smoke_solver_pod.py \
  integration/tests/test_production_backup_restore.py

echo "== Browser CAM tests =="
npm exec vitest run \
  src/lib/camStudio.test.ts \
  src/lib/advancedCadCam.test.ts \
  src/components/cad/CadCamStudioPanel.test.tsx

echo "== TypeScript typecheck =="
npm run typecheck

echo "== Browser CAM lint =="
npm exec eslint src/lib/camStudio.ts src/lib/camStudio.test.ts src/components/cad/CadCamStudioPanel.tsx

echo "PASS: CAD/CAM production-readiness source gate"
