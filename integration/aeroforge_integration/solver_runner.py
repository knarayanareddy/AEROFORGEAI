"""Solver pod entrypoint for registry-selected engines.

Runs inside the isolated solver pod created by ``KubernetesSolverExecutor``.
The worker passes the job work directory in ``AEROFORGE_SOLVER_WORKDIR`` and
the validated engine request in ``AEROFORGE_ENGINE_REQUEST_PATH``. This
process has no network access and no service account token. Engine ID and
version must match the registered engine. The legacy wedge request variables
remain supported only when no request file is supplied, for direct image smoke.
"""
from __future__ import annotations

import faulthandler
import importlib
import json
import os
from pathlib import Path
import sys
import threading
import time
from uuid import UUID

from .engines import DEFAULT_ENGINE_REGISTRY, EngineRegistry, EngineSpec, validate_wedge_request
from .worker import ExecutionOutcome, JobContext, SubprocessJobExecutor

_NIL_UUID = UUID(int=0)
_MAX_REQUEST_BYTES = 1_048_576


def _env_float(name: str) -> float:
    raw = os.environ.get(name, "")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"{name} must be a number") from exc
    if not value == value or value in {float("inf"), float("-inf")}:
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


def _load_request(workdir: Path, spec: EngineSpec) -> dict[str, object]:
    raw_request_path = os.environ.get("AEROFORGE_ENGINE_REQUEST_PATH", "").strip()
    if raw_request_path:
        request_path = Path(raw_request_path)
        if not request_path.is_absolute():
            raise SystemExit("AEROFORGE_ENGINE_REQUEST_PATH must be an absolute path")
        if request_path.is_symlink():
            raise SystemExit("AEROFORGE_ENGINE_REQUEST_PATH must not be a symlink")
        try:
            resolved = request_path.resolve(strict=True)
        except OSError as exc:
            raise SystemExit("AEROFORGE_ENGINE_REQUEST_PATH must be an existing file") from exc
        if resolved.parent != workdir or not resolved.is_file():
            raise SystemExit("AEROFORGE_ENGINE_REQUEST_PATH must be a file in the work directory")
        if resolved.stat().st_size > _MAX_REQUEST_BYTES:
            raise SystemExit("engine request exceeds 1 MiB")
        try:
            request = json.loads(resolved.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SystemExit("engine request is not valid JSON") from exc
        try:
            return spec.validate_request(request)
        except ValueError as exc:
            raise SystemExit(f"invalid solver request: {exc}") from exc
    if spec.engine_id != "su2-wedge":
        raise SystemExit("AEROFORGE_ENGINE_REQUEST_PATH is required for this engine")
    try:
        return validate_wedge_request(
            {
                "kind": "wedge",
                "mach": _env_float("AEROFORGE_SOLVER_MACH"),
                "theta_deg": _env_float("AEROFORGE_SOLVER_THETA_DEG"),
                "target_mesh_size_m": _env_float("AEROFORGE_SOLVER_TARGET_SIZE_M"),
            }
        )
    except ValueError as exc:
        raise SystemExit(f"invalid solver request: {exc}") from exc


def _env_timeout() -> int:
    raw_timeout = os.environ.get("AEROFORGE_ENGINE_TIMEOUT") or os.environ.get("AEROFORGE_SU2_TIMEOUT", "1800")
    try:
        timeout = int(raw_timeout)
    except ValueError as exc:
        raise SystemExit("AEROFORGE_ENGINE_TIMEOUT must be an integer") from exc
    if not 30 <= timeout <= 7200:
        raise SystemExit("AEROFORGE_ENGINE_TIMEOUT must be in [30, 7200]")
    return timeout


def run_wedge_engine(context: JobContext) -> ExecutionOutcome:
    root = _resolve_repo_root()
    raw_su2 = os.environ.get("SU2_BIN", "")
    if not raw_su2 or not os.path.isabs(raw_su2):
        raise SystemExit("SU2_BIN must be an absolute path")
    raw_python = os.environ.get("AEROFORGE_PYTHON") or None
    if raw_python is not None and not os.path.isabs(raw_python):
        raise SystemExit("AEROFORGE_PYTHON must be an absolute path")
    timeout = _env_timeout()
    executor = SubprocessJobExecutor(
        root=root,
        su2_bin=Path(raw_su2),
        python_bin=Path(raw_python) if raw_python else None,
        su2_timeout_seconds=timeout,
    )
    return executor(context)


def _load_runner(spec: EngineSpec):
    module_name, _, function_name = spec.runner_entrypoint.partition(":")
    try:
        module = importlib.import_module(module_name)
        runner = getattr(module, function_name)
    except (ImportError, AttributeError) as exc:
        raise SystemExit(f"could not load engine runner for {spec.engine_id}") from exc
    if not callable(runner):
        raise SystemExit(f"engine runner for {spec.engine_id} is not callable")
    return runner


def main() -> None:
    # Temporary CI diagnostic: show where a stuck runner is blocked.
    faulthandler.enable()
    faulthandler.dump_traceback_later(10, repeat=True)
    registry: EngineRegistry = DEFAULT_ENGINE_REGISTRY
    engine_id = os.environ.get("AEROFORGE_ENGINE_ID", "").strip()
    engine_version = os.environ.get("AEROFORGE_ENGINE_VERSION", "").strip()
    if not engine_id:
        raise SystemExit("AEROFORGE_ENGINE_ID is required")
    try:
        spec = registry.require(engine_id)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if not engine_version:
        raise SystemExit("AEROFORGE_ENGINE_VERSION is required")
    if engine_version != spec.version:
        raise SystemExit("AEROFORGE_ENGINE_VERSION does not match the registered engine")
    workdir = _env_workdir()
    request = _load_request(workdir, spec)
    timeout = _env_timeout()
    context = JobContext(
        job_id=_NIL_UUID,
        tenant_id=_NIL_UUID,
        project_id=_NIL_UUID,
        attempt=1,
        request=request,
        workdir=workdir,
        cancel_event=threading.Event(),
        deadline=time.monotonic() + timeout + 120,
        engine=spec.engine_id,
    )
    runner = _load_runner(spec)
    outcome = runner(context)
    if not isinstance(outcome, ExecutionOutcome):
        raise SystemExit("engine runner returned an invalid outcome")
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
