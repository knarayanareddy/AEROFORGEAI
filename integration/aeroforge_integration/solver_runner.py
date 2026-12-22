"""Solver pod entrypoint.

Runs inside the isolated solver pod created by ``KubernetesSolverExecutor``.
The worker passes the job work directory in ``AEROFORGE_SOLVER_WORKDIR``.
Inputs arrive as environment variables; artifacts are written to that shared
work directory. This process has no network access and no service account
token.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import sys
import threading
import time
from uuid import UUID

from .worker import JobContext, SubprocessJobExecutor, _validate_wedge_request

_NIL_UUID = UUID(int=0)


def _env_float(name: str) -> float:
    raw = os.environ.get(name, "")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"{name} must be a number") from exc
    if not math.isfinite(value):
        raise SystemExit(f"{name} must be finite")
    return value


def _env_workdir() -> Path:
    raw_workdir = os.environ.get("AEROFORGE_SOLVER_WORKDIR", "")
    if not raw_workdir:
        raise SystemExit("AEROFORGE_SOLVER_WORKDIR is required")
    workdir = Path(raw_workdir)
    if not workdir.is_absolute():
        raise SystemExit("AEROFORGE_SOLVER_WORKDIR must be an absolute path")
    try:
        workdir = workdir.resolve(strict=True)
    except OSError as exc:
        raise SystemExit("AEROFORGE_SOLVER_WORKDIR must be an existing directory") from exc
    if not workdir.is_dir():
        raise SystemExit("AEROFORGE_SOLVER_WORKDIR must be a directory")
    return workdir


def _resolve_repo_root() -> Path:
    raw_root = os.environ.get("AEROFORGE_REPO_ROOT", "").strip()
    if raw_root:
        root = Path(raw_root)
        if not root.is_absolute() or not root.is_dir():
            raise SystemExit("AEROFORGE_REPO_ROOT must be an existing absolute directory")
        if not (root / "integration" / "run_wedge_pipeline.sh").is_file():
            raise SystemExit("AEROFORGE_REPO_ROOT must contain integration/run_wedge_pipeline.sh")
        return root
    module_path = Path(__file__).resolve()
    for parent in module_path.parents[1:]:
        if (parent / "integration" / "run_wedge_pipeline.sh").is_file():
            return parent
    raise SystemExit(
        "could not locate integration/run_wedge_pipeline.sh; set AEROFORGE_REPO_ROOT to the runner root"
    )


def main() -> None:
    workdir = _env_workdir()
    try:
        request = _validate_wedge_request(
            {
                "kind": "wedge",
                "mach": _env_float("AEROFORGE_SOLVER_MACH"),
                "theta_deg": _env_float("AEROFORGE_SOLVER_THETA_DEG"),
                "target_mesh_size_m": _env_float("AEROFORGE_SOLVER_TARGET_SIZE_M"),
            }
        )
    except ValueError as exc:
        raise SystemExit(f"invalid solver request: {exc}") from exc
    root = _resolve_repo_root()
    raw_su2 = os.environ.get("SU2_BIN", "")
    if not raw_su2 or not os.path.isabs(raw_su2):
        raise SystemExit("SU2_BIN must be an absolute path")
    raw_python = os.environ.get("AEROFORGE_PYTHON") or None
    if raw_python is not None and not os.path.isabs(raw_python):
        raise SystemExit("AEROFORGE_PYTHON must be an absolute path")
    raw_timeout = os.environ.get("AEROFORGE_SU2_TIMEOUT", "1800")
    try:
        timeout = int(raw_timeout)
    except ValueError as exc:
        raise SystemExit("AEROFORGE_SU2_TIMEOUT must be an integer") from exc
    executor = SubprocessJobExecutor(
        root=root,
        su2_bin=Path(raw_su2),
        python_bin=Path(raw_python) if raw_python else None,
        su2_timeout_seconds=timeout,
    )
    context = JobContext(
        job_id=_NIL_UUID,
        tenant_id=_NIL_UUID,
        project_id=_NIL_UUID,
        attempt=1,
        request=request,
        workdir=workdir,
        cancel_event=threading.Event(),
        deadline=time.monotonic() + timeout + 120,
    )
    outcome = executor(context)
    if outcome.status == "succeeded":
        return
    if outcome.error_code == "wall_timeout":
        raise SystemExit(124)
    if outcome.status == "cancelled":
        raise SystemExit(130)
    print(outcome.error_detail or "solver runner failed", file=sys.stderr)
    raise SystemExit(1)


if __name__ == "__main__":
    main()
