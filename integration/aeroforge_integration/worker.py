"""Durable PostgreSQL worker loop.

The worker claims queued jobs through `claim_next_job`, updates heartbeats,
checks cancellation, enforces a wall-clock timeout, recovers stale workers, and
publishes allowlisted artifacts to a content-addressed artifact store. Maximum
attempts and stale recovery are enforced by the PostgreSQL migration functions.

`production_app.py` stays fail-closed. The worker entrypoint also requires the
explicit `AEROFORGE_ENABLE_WORKER=true` gate and complete production settings.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Literal, Protocol
from uuid import UUID

from .config import Settings, require_production
from .object_store import ArtifactStore, S3ContentAddressedStore
from .postgres_store import PostgresJobStore

logger = logging.getLogger(__name__)
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
_JOB_ARTIFACT_MEDIA_TYPES = {
    "manifest.json": "application/json",
    "aeroforge-run.zip": "application/zip",
    "aeroforge-run.zip.sha256": "text/plain",
    "api-runner.log": "text/plain",
}
_REQUIRED_ARTIFACTS = ("manifest.json", "aeroforge-run.zip", "aeroforge-run.zip.sha256")
_OPTIONAL_ARTIFACTS = ("api-runner.log",)


@dataclass(frozen=True)
class WorkerConfig:
    worker_id: str
    poll_interval_seconds: float = 1.0
    heartbeat_interval_seconds: float = 5.0
    stale_after_seconds: float = 30.0
    job_timeout_seconds: float = 1800.0
    cancel_grace_seconds: float = 15.0
    work_root: Path = Path("/work/jobs")
    artifact_retention_days: int = 30

    def __post_init__(self):
        if not isinstance(self.worker_id, str) or not self.worker_id.strip() or len(self.worker_id) > 256:
            raise ValueError("worker_id must be a non-empty string of at most 256 characters")
        for name in (
            "poll_interval_seconds",
            "heartbeat_interval_seconds",
            "stale_after_seconds",
            "job_timeout_seconds",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a positive finite number")
        if isinstance(self.cancel_grace_seconds, bool) or not isinstance(self.cancel_grace_seconds, (int, float)) or self.cancel_grace_seconds < 0:
            raise ValueError("cancel_grace_seconds must be a non-negative finite number")
        if self.heartbeat_interval_seconds >= self.stale_after_seconds:
            raise ValueError("heartbeat_interval_seconds must be shorter than stale_after_seconds")
        if not isinstance(self.work_root, Path) or not self.work_root.is_absolute():
            raise ValueError("work_root must be an absolute Path")
        if isinstance(self.artifact_retention_days, bool) or not isinstance(self.artifact_retention_days, int) or self.artifact_retention_days < 1:
            raise ValueError("artifact_retention_days must be a positive integer")


@dataclass(frozen=True)
class ClaimedJob:
    id: UUID
    tenant_id: UUID
    project_id: UUID
    engine: str
    request: dict[str, Any]
    attempt: int


@dataclass(frozen=True)
class JobContext:
    job_id: UUID
    tenant_id: UUID
    project_id: UUID
    attempt: int
    request: dict[str, Any]
    workdir: Path
    cancel_event: threading.Event
    deadline: float


@dataclass(frozen=True)
class ExecutionOutcome:
    status: Literal["succeeded", "failed", "cancelled"]
    error_code: str | None = None
    error_detail: str | None = None

    def __post_init__(self):
        if self.status not in {"succeeded", "failed", "cancelled"}:
            raise ValueError("execution outcome status is invalid")


class JobExecutor(Protocol):
    def __call__(self, context: JobContext) -> ExecutionOutcome: ...


def _as_uuid(value: Any, field: str) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"claimed job {field} is not a UUID") from exc


def _parse_claimed(row: dict[str, Any]) -> ClaimedJob:
    if not isinstance(row, dict):
        raise ValueError("claimed job row must be a mapping")
    request_raw = row.get("request_json")
    if isinstance(request_raw, str):
        try:
            request_raw = json.loads(request_raw)
        except json.JSONDecodeError as exc:
            raise ValueError("claimed job request is not valid JSON") from exc
    if not isinstance(request_raw, dict):
        raise ValueError("claimed job request must be a JSON object")
    attempt = row.get("attempt")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise ValueError("claimed job attempt must be a positive integer")
    engine = row.get("engine")
    if not isinstance(engine, str) or not engine:
        raise ValueError("claimed job engine is missing")
    return ClaimedJob(
        id=_as_uuid(row.get("id"), "id"),
        tenant_id=_as_uuid(row.get("tenant_id"), "tenant_id"),
        project_id=_as_uuid(row.get("project_id"), "project_id"),
        engine=engine,
        request=request_raw,
        attempt=attempt,
    )


def _validate_wedge_request(request: dict[str, Any]) -> dict[str, Any]:
    expected = {"kind", "mach", "theta_deg", "target_mesh_size_m"}
    if set(request) != expected:
        raise ValueError("job request fields do not match the wedge contract")
    if request.get("kind") != "wedge":
        raise ValueError("job kind must be wedge")
    ranges = {
        "mach": (1.0, 10.0, False, True),
        "theta_deg": (0.0, 20.0, False, True),
        "target_mesh_size_m": (0.005, 0.25, True, True),
    }
    clean: dict[str, Any] = {"kind": "wedge"}
    for name, (low, high, low_inclusive, high_inclusive) in ranges.items():
        value = request.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{name} must be a finite number")
        number = float(value)
        low_ok = number >= low if low_inclusive else number > low
        high_ok = number <= high if high_inclusive else number < high
        if not (low_ok and high_ok):
            raise ValueError(f"{name} is outside the allowed range")
        clean[name] = number
    return clean


class DurableWorker:
    """Claim and process queued jobs one at a time."""

    def __init__(
        self,
        *,
        store: PostgresJobStore,
        artifact_store: ArtifactStore,
        executor: JobExecutor,
        config: WorkerConfig,
    ):
        if not isinstance(store, PostgresJobStore):
            raise TypeError("store must be a PostgresJobStore")
        if artifact_store is None or not callable(getattr(artifact_store, "put", None)) or not callable(getattr(artifact_store, "get", None)):
            raise TypeError("artifact_store must implement ArtifactStore")
        if not callable(executor):
            raise TypeError("executor must be callable")
        if not isinstance(config, WorkerConfig):
            raise TypeError("config must be a WorkerConfig")
        self.store = store
        self.artifact_store = artifact_store
        self.executor = executor
        self.config = config
        self._stopped = threading.Event()

    def stop(self) -> None:
        self._stopped.set()

    def run_once(self) -> bool:
        """Recover stale jobs, claim at most one job, and process it."""
        self._recover_stale()
        row = self.store.claim_next(self.config.worker_id)
        if row is None:
            return False
        self._process_claimed(row)
        return True

    def run(self, *, max_jobs: int | None = None) -> int:
        if max_jobs is not None and (isinstance(max_jobs, bool) or not isinstance(max_jobs, int) or max_jobs < 0):
            raise ValueError("max_jobs must be a non-negative integer or None")
        processed = 0
        while not self._stopped.is_set():
            if max_jobs is not None and processed >= max_jobs:
                break
            if self.run_once():
                processed += 1
                continue
            if max_jobs is not None and processed >= max_jobs:
                break
            if self._stopped.wait(self.config.poll_interval_seconds):
                break
        return processed

    def _recover_stale(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=self.config.stale_after_seconds)
        self.store.recover_stale(cutoff)

    def _process_claimed(self, row: dict[str, Any]) -> None:
        worker_id = self.config.worker_id
        try:
            job = _parse_claimed(row)
        except Exception as exc:
            logger.warning("claimed job row is malformed: %s", type(exc).__name__)
            try:
                job_id = _as_uuid(row.get("id") if isinstance(row, dict) else None, "id")
            except ValueError:
                return
            self.store.transition(
                job_id,
                worker_id,
                "failed",
                error_code="invalid_job",
                error_detail="claimed job row is malformed",
            )
            return

        if job.engine != "su2-wedge":
            self.store.transition(
                job.id,
                worker_id,
                "failed",
                error_code="unsupported_engine",
                error_detail="durable worker supports only su2-wedge jobs",
            )
            return

        try:
            request = _validate_wedge_request(job.request)
        except ValueError as exc:
            self.store.transition(
                job.id,
                worker_id,
                "failed",
                error_code="invalid_request",
                error_detail=str(exc)[:4096],
            )
            return

        try:
            workdir = self._create_workdir(job)
        except OSError as exc:
            self.store.transition(
                job.id,
                worker_id,
                "failed",
                error_code="workdir_error",
                error_detail=f"worker could not create a fresh work directory: {type(exc).__name__}",
            )
            return

        cancel_event = threading.Event()
        done_event = threading.Event()
        deadline = time.monotonic() + self.config.job_timeout_seconds
        context = JobContext(
            job_id=job.id,
            tenant_id=job.tenant_id,
            project_id=job.project_id,
            attempt=job.attempt,
            request=request,
            workdir=workdir,
            cancel_event=cancel_event,
            deadline=deadline,
        )
        outcome_box: list[ExecutionOutcome] = []
        error_box: list[str] = []

        def invoke() -> None:
            try:
                result = self.executor(context)
                if not isinstance(result, ExecutionOutcome):
                    raise TypeError("executor returned an invalid outcome")
                outcome_box.append(result)
            except BaseException as exc:  # noqa: BLE001 - keep the worker loop alive after a job failure
                error_box.append(f"{type(exc).__name__}: {exc}")
            finally:
                done_event.set()

        thread = threading.Thread(
            target=invoke,
            name=f"aeroforge-job-{job.id}",
            daemon=True,
        )
        thread.start()

        cancelled = False
        timed_out = False
        lost = False
        next_heartbeat = time.monotonic() + self.config.heartbeat_interval_seconds
        monitor_interval = min(self.config.heartbeat_interval_seconds, 1.0)
        while not done_event.is_set():
            now = time.monotonic()
            if now >= deadline:
                timed_out = True
                cancel_event.set()
                break
            done_event.wait(timeout=min(monitor_interval, max(0.0, deadline - now)))
            if done_event.is_set():
                break
            now = time.monotonic()
            if now >= deadline:
                timed_out = True
                cancel_event.set()
                break
            try:
                if self.store.is_cancel_requested(job.id, worker_id):
                    cancelled = True
                    cancel_event.set()
                    break
                if now >= next_heartbeat:
                    if not self.store.heartbeat(job.id, worker_id):
                        if self.store.is_cancel_requested(job.id, worker_id):
                            cancelled = True
                        else:
                            lost = True
                        cancel_event.set()
                        break
                    next_heartbeat = now + self.config.heartbeat_interval_seconds
            except Exception:
                logger.exception("worker monitor query failed for job %s", job.id)
                lost = True
                cancel_event.set()
                break

        if cancelled or timed_out or lost:
            cancel_event.set()
            thread.join(timeout=self.config.cancel_grace_seconds)
            if lost:
                return
            if cancelled:
                self.store.transition(job.id, worker_id, "cancelled")
                return
            self.store.transition(
                job.id,
                worker_id,
                "failed",
                error_code="wall_timeout",
                error_detail=f"job exceeded wall-clock timeout of {self.config.job_timeout_seconds:g} seconds",
            )
            return

        if error_box:
            self.store.transition(
                job.id,
                worker_id,
                "failed",
                error_code="executor_error",
                error_detail=error_box[0][:4096],
            )
            return
        if not outcome_box:
            self.store.transition(
                job.id,
                worker_id,
                "failed",
                error_code="executor_error",
                error_detail="job executor completed without an outcome",
            )
            return

        outcome = outcome_box[0]
        if outcome.status == "cancelled":
            self.store.transition(job.id, worker_id, "cancelled")
            return
        if outcome.status == "failed":
            self.store.transition(
                job.id,
                worker_id,
                "failed",
                error_code=(outcome.error_code or "execution_failed")[:128],
                error_detail=(outcome.error_detail or "job execution failed")[:4096],
            )
            return

        ownership = self._check_ownership(job)
        if ownership == "cancelled":
            self.store.transition(job.id, worker_id, "cancelled")
            return
        if ownership == "lost":
            return

        try:
            bundle_sha256 = self._publish_artifacts(job, workdir)
        except Exception as exc:  # noqa: BLE001 - artifact failures must fail the job closed
            if self.store.is_cancel_requested(job.id, worker_id):
                self.store.transition(job.id, worker_id, "cancelled")
            else:
                self.store.transition(
                    job.id,
                    worker_id,
                    "failed",
                    error_code="artifact_publish",
                    error_detail=f"{type(exc).__name__}: {exc}"[:4096],
                )
            return

        ownership = self._check_ownership(job)
        if ownership == "cancelled":
            self.store.transition(job.id, worker_id, "cancelled")
            return
        if ownership == "lost":
            return

        try:
            self.store.append_event(
                job.id,
                "artifacts",
                {
                    "manifest": "manifest.json",
                    "bundle": "aeroforge-run.zip",
                    "bundle_sha256": bundle_sha256,
                },
            )
        except Exception as exc:  # noqa: BLE001 - fail closed if the event cannot be recorded
            self.store.transition(
                job.id,
                worker_id,
                "failed",
                error_code="artifact_event",
                error_detail=f"{type(exc).__name__}: {exc}"[:4096],
            )
            return

        if not self.store.transition(job.id, worker_id, "succeeded"):
            if self.store.is_cancel_requested(job.id, worker_id):
                self.store.transition(job.id, worker_id, "cancelled")

    def _check_ownership(self, job: ClaimedJob) -> Literal["cancelled", "lost"] | None:
        worker_id = self.config.worker_id
        try:
            if self.store.is_cancel_requested(job.id, worker_id):
                return "cancelled"
            if not self.store.heartbeat(job.id, worker_id):
                if self.store.is_cancel_requested(job.id, worker_id):
                    return "cancelled"
                return "lost"
        except Exception:
            logger.exception("worker ownership check failed for job %s", job.id)
            return "lost"
        return None

    def _create_workdir(self, job: ClaimedJob) -> Path:
        self.config.work_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        job_root = self.config.work_root / str(job.id)
        job_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        workdir = job_root / f"attempt-{job.attempt}"
        workdir.mkdir(mode=0o700, exist_ok=False)
        return workdir

    def _read_artifact_file(self, workdir: Path, name: str) -> bytes:
        path = workdir / name
        if path.is_symlink():
            raise ValueError(f"artifact {name} must not be a symlink")
        resolved = path.resolve(strict=True)
        root = workdir.resolve(strict=True)
        if resolved.parent != root or not resolved.is_file():
            raise ValueError(f"artifact {name} escapes the work directory")
        return resolved.read_bytes()

    def _publish_artifacts(self, job: ClaimedJob, workdir: Path) -> str:
        required = {name: self._read_artifact_file(workdir, name) for name in _REQUIRED_ARTIFACTS}
        manifest_bytes = required["manifest.json"]
        try:
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("manifest.json is not valid JSON") from exc
        if not isinstance(manifest, dict):
            raise ValueError("manifest.json must contain a JSON object")
        bundle_bytes = required["aeroforge-run.zip"]
        bundle_sha256 = hashlib.sha256(bundle_bytes).hexdigest()
        try:
            sidecar_parts = required["aeroforge-run.zip.sha256"].decode("ascii").split()
        except UnicodeDecodeError as exc:
            raise ValueError("bundle checksum sidecar is not ASCII") from exc
        if not sidecar_parts or not _SHA256_HEX.fullmatch(sidecar_parts[0]):
            raise ValueError("bundle checksum sidecar is malformed")
        if sidecar_parts[0] != bundle_sha256:
            raise ValueError("bundle hash does not match checksum sidecar")

        artifacts: dict[str, bytes] = dict(required)
        for name in _OPTIONAL_ARTIFACTS:
            path = workdir / name
            if path.exists() or path.is_symlink():
                artifacts[name] = self._read_artifact_file(workdir, name)

        expires_at = datetime.now(timezone.utc) + timedelta(days=self.config.artifact_retention_days)
        for name, data in artifacts.items():
            media_type = _JOB_ARTIFACT_MEDIA_TYPES[name]
            stored = self.artifact_store.put(data, media_type=media_type)
            if stored.sha256 != hashlib.sha256(data).hexdigest() or stored.bytes != len(data):
                raise RuntimeError(f"artifact store returned mismatched metadata for {name}")
            existing = self.store.get_artifact(
                tenant_id=job.tenant_id,
                project_id=job.project_id,
                job_id=job.id,
                name=name,
            )
            if existing is not None:
                if (
                    str(existing["sha256"]) != stored.sha256
                    or int(existing["bytes"]) != stored.bytes
                    or str(existing["object_key"]) != stored.object_key
                ):
                    raise RuntimeError(f"existing artifact metadata for {name} does not match uploaded bytes")
                continue
            self.store.register_artifact(
                tenant_id=job.tenant_id,
                project_id=job.project_id,
                job_id=job.id,
                name=name,
                object_key=stored.object_key,
                sha256=stored.sha256,
                bytes=stored.bytes,
                media_type=media_type,
                manifest_json={"path": name},
                expires_at=expires_at,
            )
        return bundle_sha256


class SubprocessJobExecutor:
    """Run the fixed wedge pipeline locally (solver pod entrypoint and tests).

    Production worker ``main`` does not use this executor. It dispatches to a
    separate solver Job pod through ``KubernetesSolverExecutor``.
    """

    def __init__(
        self,
        *,
        root: Path,
        su2_bin: Path,
        python_bin: Path | None = None,
        su2_timeout_seconds: int = 1800,
    ):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("worker root must be a directory")
        self.su2_bin = self._executable(su2_bin, "SU2_BIN")
        self.python_bin = self._executable(python_bin, "AEROFORGE_PYTHON") if python_bin is not None else None
        if isinstance(su2_timeout_seconds, bool) or not isinstance(su2_timeout_seconds, int) or not 30 <= su2_timeout_seconds <= 7200:
            raise ValueError("su2_timeout_seconds must be in [30, 7200]")
        self.su2_timeout_seconds = su2_timeout_seconds

    @staticmethod
    def _executable(value: Path, label: str) -> Path:
        path = Path(value)
        if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError(f"{label} must be an executable absolute path")
        return path

    def _resolve_workdir(self, context: JobContext) -> Path:
        raw_workdir = os.environ.get("AEROFORGE_SOLVER_WORKDIR", "")
        if raw_workdir:
            if not os.path.isabs(raw_workdir):
                raise ValueError("AEROFORGE_SOLVER_WORKDIR must be an absolute path")
            workdir = Path(raw_workdir)
        else:
            workdir = context.workdir
        try:
            workdir = workdir.resolve(strict=True)
        except OSError as exc:
            raise ValueError("job work directory is missing") from exc
        if not workdir.is_dir():
            raise ValueError("job work directory is not a directory")
        return workdir

    def __call__(self, context: JobContext) -> ExecutionOutcome:
        workdir = self._resolve_workdir(context)
        params = context.request
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(workdir),
            "LANG": "C.UTF-8",
            "PYTHONPATH": str(self.root / "integration"),
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "AEROFORGE_SU2_TIMEOUT": str(self.su2_timeout_seconds),
            "PYTHON": str(self.python_bin) if self.python_bin else "python3",
        }
        command = [
            sys.executable,
            "-m",
            "aeroforge_integration.exec_limited",
            "--",
            str(self.root / "integration" / "run_wedge_pipeline.sh"),
            "--workdir",
            str(workdir),
            "--su2-bin",
            str(self.su2_bin),
            "--theta-deg",
            str(params["theta_deg"]),
            "--mach",
            str(params["mach"]),
            "--target-size-m",
            str(params["target_mesh_size_m"]),
        ]
        raw_log = workdir / "api-runner-raw.log"
        terminated: str | None = None
        return_code: int | None = None
        with raw_log.open("wb") as log_stream:
            process = subprocess.Popen(
                command,
                cwd=self.root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
            try:
                while True:
                    return_code = process.poll()
                    if return_code is not None:
                        break
                    if context.cancel_event.is_set():
                        terminated = "cancelled"
                        self._terminate(process)
                        return_code = process.wait()
                        break
                    if time.monotonic() >= context.deadline:
                        terminated = "timeout"
                        self._terminate(process)
                        return_code = process.wait()
                        break
                    wait_seconds = min(0.25, max(0.0, context.deadline - time.monotonic()))
                    context.cancel_event.wait(timeout=wait_seconds)
            except BaseException:
                if process.poll() is None:
                    self._terminate(process)
                raise
        try:
            size = raw_log.stat().st_size
            with raw_log.open("rb") as stream:
                stream.seek(max(0, size - 2_000_000))
                (workdir / "api-runner.log").write_bytes(stream.read(2_000_000))
        except OSError:
            pass
        if terminated == "cancelled":
            return ExecutionOutcome("cancelled")
        if terminated == "timeout":
            return ExecutionOutcome(
                "failed",
                "wall_timeout",
                "job exceeded configured wall-clock timeout",
            )
        if return_code != 0:
            return ExecutionOutcome(
                "failed",
                "runner_exit",
                f"fixed integration runner exited with status {return_code}; inspect api-runner.log",
            )
        return ExecutionOutcome("succeeded")

    @staticmethod
    def _terminate(process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise SystemExit(f"{name} must be a number") from exc


def _artifact_store_from_env(url: str) -> S3ContentAddressedStore:
    endpoint = os.getenv("AEROFORGE_S3_ENDPOINT") or None
    region = (
        os.getenv("AEROFORGE_S3_REGION")
        or os.getenv("AWS_REGION")
        or os.getenv("AWS_DEFAULT_REGION")
        or "us-east-1"
    )
    access_key = os.getenv("AEROFORGE_S3_ACCESS_KEY") or os.getenv("AWS_ACCESS_KEY_ID") or ""
    secret_key = os.getenv("AEROFORGE_S3_SECRET_KEY") or os.getenv("AWS_SECRET_ACCESS_KEY") or ""
    session_token = os.getenv("AEROFORGE_S3_SESSION_TOKEN") or os.getenv("AWS_SESSION_TOKEN") or None
    return S3ContentAddressedStore.from_url(
        url,
        endpoint=endpoint,
        region=region,
        access_key=access_key,
        secret_key=secret_key,
        session_token=session_token,
    )


def _kubernetes_namespace() -> str:
    value = os.getenv("AEROFORGE_KUBERNETES_NAMESPACE", "").strip()
    if value:
        return value
    namespace_file = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")
    if namespace_file.is_file():
        value = namespace_file.read_text(encoding="utf-8").strip()
        if value:
            return value
    raise SystemExit("AEROFORGE_KUBERNETES_NAMESPACE is required for the solver pod executor")


def _kubernetes_api_url() -> str:
    value = os.getenv("AEROFORGE_KUBERNETES_API", "").strip()
    if value:
        return value
    host = os.getenv("KUBERNETES_SERVICE_HOST", "").strip()
    port = os.getenv("KUBERNETES_SERVICE_PORT", "").strip()
    if not host or not port:
        raise SystemExit("Kubernetes API service host and port are required for the solver pod executor")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"https://{host}:{port}"


def _solver_executor_from_env(*, settings: Settings, config: WorkerConfig):
    from .solver_pod import KubernetesJobApi, KubernetesSolverExecutor

    work_pvc = os.getenv("AEROFORGE_SOLVER_WORK_PVC", "").strip()
    if not work_pvc:
        raise SystemExit("AEROFORGE_SOLVER_WORK_PVC is required for the solver pod executor")
    mount_path = Path(os.getenv("AEROFORGE_SOLVER_WORK_MOUNT", "/work"))
    token_file = Path(
        os.getenv(
            "AEROFORGE_KUBERNETES_TOKEN_FILE",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
        )
    )
    if not token_file.is_file():
        raise SystemExit("Kubernetes service account token file is missing")
    token = token_file.read_text(encoding="utf-8").strip()
    ca_raw = os.getenv(
        "AEROFORGE_KUBERNETES_CA_FILE",
        "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
    )
    ca_file = Path(ca_raw) if ca_raw else None
    api = KubernetesJobApi(
        api_url=_kubernetes_api_url(),
        namespace=_kubernetes_namespace(),
        token=token,
        ca_file=ca_file,
    )
    su2_bin = os.getenv("SU2_BIN", "/opt/su2/bin/SU2_CFD").strip()
    python_bin = os.getenv("AEROFORGE_PYTHON") or None
    repo_root = os.getenv("AEROFORGE_REPO_ROOT", "").strip() or None
    return KubernetesSolverExecutor(
        api=api,
        solver_image=settings.worker_image,
        work_pvc=work_pvc,
        work_root=config.work_root,
        work_mount_path=mount_path,
        su2_bin=su2_bin,
        python_bin=python_bin,
        repo_root=repo_root,
        su2_timeout_seconds=int(_env_float("AEROFORGE_SU2_TIMEOUT", 1800)),
        active_deadline_seconds=int(math.ceil(config.job_timeout_seconds)) + 120,
    )


def main() -> None:
    if os.getenv("AEROFORGE_ENABLE_WORKER", "").lower() != "true":
        raise SystemExit(
            "durable worker loop is disabled; set AEROFORGE_ENABLE_WORKER=true only after "
            "production configuration, migrations, object store, and sandbox review are complete"
        )
    settings = require_production(Settings.from_env())
    store = PostgresJobStore(settings.storage_url)
    artifact_store = _artifact_store_from_env(settings.artifact_store_url)
    worker_id = os.getenv("AEROFORGE_WORKER_ID") or f"{socket.gethostname()}-{os.getpid()}"
    config = WorkerConfig(
        worker_id=worker_id,
        poll_interval_seconds=_env_float("AEROFORGE_WORKER_POLL_SECONDS", 1.0),
        heartbeat_interval_seconds=_env_float("AEROFORGE_WORKER_HEARTBEAT_SECONDS", 5.0),
        stale_after_seconds=_env_float("AEROFORGE_WORKER_STALE_SECONDS", 30.0),
        job_timeout_seconds=_env_float("AEROFORGE_WORKER_JOB_TIMEOUT_SECONDS", 1800.0),
        cancel_grace_seconds=_env_float("AEROFORGE_WORKER_CANCEL_GRACE_SECONDS", 15.0),
        work_root=Path(os.getenv("AEROFORGE_WORKER_WORK_ROOT", "/work/jobs")),
        artifact_retention_days=settings.retention_days,
    )
    executor = _solver_executor_from_env(settings=settings, config=config)
    worker = DurableWorker(
        store=store,
        artifact_store=artifact_store,
        executor=executor,
        config=config,
    )

    def handle_signal(_signum: int, _frame: Any) -> None:
        worker.stop()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    worker.run()


if __name__ == "__main__":
    main()
