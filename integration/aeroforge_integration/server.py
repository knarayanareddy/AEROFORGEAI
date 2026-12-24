"""Single-user, localhost-only FastAPI job service for registered local engines.

This is an integration harness, not a multi-tenant or production service. It
requires an explicitly supplied bearer secret and an opt-in solver flag; remote
binding is refused unless an additional unsafe-deployment acknowledgement is
set. Commands, executable path, environment, working directory and output paths
are server-controlled, never supplied by a request. The local harness supports
the reviewed `su2-wedge` pipeline and the deterministic `cad-parametric` engine.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .artifact_contract import is_valid_artifact_name, load_publication_artifacts
from .engines import DEFAULT_ENGINE_REGISTRY
from .metrics import Metrics

ROOT = Path(__file__).resolve().parents[2]
MAX_REQUEST_BYTES = 4 * 1024 * 1024


class WedgeJob(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["wedge"] = "wedge"
    mach: float = Field(default=5.5, gt=1.0, le=10.0, allow_inf_nan=False)
    theta_deg: float = Field(default=10.0, gt=0.0, le=20.0, allow_inf_nan=False)
    target_mesh_size_m: float = Field(default=0.04, ge=0.005, le=0.25, allow_inf_nan=False)


class EngineJobSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine: str = Field(min_length=3, max_length=64)
    request: dict[str, Any]


class CadIntentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=1000)


class JobStore:
    def __init__(self, database: Path):
        database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(database.parent, 0o700)
        self.database = database
        self.lock = threading.RLock()
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, request_json TEXT NOT NULL,
                    created REAL NOT NULL, updated REAL NOT NULL, error TEXT, workdir TEXT NOT NULL,
                    engine TEXT NOT NULL DEFAULT 'su2-wedge'
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL,
                    event TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL,
                    FOREIGN KEY(job_id) REFERENCES jobs(id)
                );
                CREATE INDEX IF NOT EXISTS events_by_job ON events(job_id, id);
                CREATE TABLE IF NOT EXISTS idempotency (
                    key TEXT PRIMARY KEY, job_id TEXT NOT NULL, response_json TEXT NOT NULL
                );
            """)
            # Existing local databases predate per-job engines. Add the column
            # in place so old jobs remain readable as su2-wedge.
            columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
            if "engine" not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN engine TEXT NOT NULL DEFAULT 'su2-wedge'")
        if self.database.exists():
            os.chmod(self.database, 0o600)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=10, check_same_thread=False)
        db.row_factory = sqlite3.Row
        return db

    def emit(self, job_id: str, event: str, payload: dict[str, object]) -> None:
        now = time.time()
        with self.lock, self.connect() as db:
            db.execute("INSERT INTO events(job_id,event,payload,created) VALUES(?,?,?,?)", (job_id, event, json.dumps(payload), now))
            db.execute("UPDATE jobs SET updated=? WHERE id=?", (now, job_id))

    def create(
        self,
        job_id: str,
        request: WedgeJob | dict[str, Any],
        workdir: Path,
        *,
        engine: str = "su2-wedge",
    ) -> bool:
        now = time.time()
        if isinstance(request, BaseModel):
            request_json = request.model_dump_json()
        else:
            request_json = json.dumps(request, separators=(",", ":"), allow_nan=False)
        with self.lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active = int(db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0])
            if active >= 1:
                db.rollback()
                return False
            db.execute(
                "INSERT INTO jobs(id,status,request_json,created,updated,error,workdir,engine) VALUES(?,?,?,?,?,?,?,?)",
                (job_id, "queued", request_json, now, now, None, str(workdir), engine),
            )
            db.execute("INSERT INTO events(job_id,event,payload,created) VALUES(?,?,?,?)", (job_id, "queued", "{}", now))
            db.commit()
            return True

    def fail_inflight_on_restart(self) -> None:
        """Do not pretend a killed process resumed after service restart."""
        now = time.time()
        with self.lock, self.connect() as db:
            rows = db.execute("SELECT id FROM jobs WHERE status IN ('queued','running')").fetchall()
            for row in rows:
                job_id = row["id"]
                message = "service restarted; execution was not resumed and needs operator review"
                db.execute("UPDATE jobs SET status='failed',updated=?,error=? WHERE id=?", (now, message, job_id))
                db.execute("INSERT INTO events(job_id,event,payload,created) VALUES(?,?,?,?)", (job_id, "failed", json.dumps({"error": message}), now))

    def get(self, job_id: str) -> dict[str, object] | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                return None
            return {"id": row["id"], "status": row["status"], "engine": row["engine"], "request": json.loads(row["request_json"]), "created": row["created"], "updated": row["updated"], "error": row["error"], "workdir": row["workdir"]}

    def transition(self, job_id: str, status: str, *, error: str | None = None) -> None:
        now = time.time()
        with self.lock, self.connect() as db:
            row = db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            if row["status"] in {"succeeded", "failed", "cancelled"}:
                return
            db.execute("UPDATE jobs SET status=?,updated=?,error=? WHERE id=?", (status, now, error, job_id))
            db.execute("INSERT INTO events(job_id,event,payload,created) VALUES(?,?,?,?)", (job_id, status, json.dumps({"error": error} if error else {}), now))

    def active_count(self) -> int:
        with self.connect() as db:
            return int(db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0])

    def events(self, job_id: str, after: int) -> list[dict[str, object]]:
        with self.connect() as db:
            rows = db.execute("SELECT id,event,payload,created FROM events WHERE job_id=? AND id>? ORDER BY id LIMIT 200", (job_id, after)).fetchall()
            return [{"id": row["id"], "event": row["event"], "data": json.loads(row["payload"]), "created": row["created"]} for row in rows]

    def idempotency_get(self, key: str) -> dict[str, object] | None:
        with self.connect() as db:
            row = db.execute("SELECT job_id,response_json FROM idempotency WHERE key=?", (key,)).fetchone()
            if row is None or not row["job_id"]:
                return None
            return json.loads(row["response_json"])

    def idempotency_reserve(self, key: str) -> bool:
        with self.lock, self.connect() as db:
            try:
                db.execute("INSERT INTO idempotency(key,job_id,response_json) VALUES(?,?,?)", (key, "", ""))
                return True
            except sqlite3.IntegrityError:
                return False

    def idempotency_commit(self, key: str, job_id: str, response: dict[str, object]) -> None:
        with self.lock, self.connect() as db:
            db.execute("UPDATE idempotency SET job_id=?,response_json=? WHERE key=?", (job_id, json.dumps(response), key))

    def idempotency_release(self, key: str) -> None:
        with self.lock, self.connect() as db:
            db.execute("DELETE FROM idempotency WHERE key=? AND job_id=''", (key,))


def create_app(*, data_dir: Path | None = None, token: str | None = None, runner_enabled: bool | None = None, root: Path = ROOT) -> FastAPI:
    configured_token = token if token is not None else os.getenv("AEROFORGE_API_TOKEN", "")
    enabled = runner_enabled if runner_enabled is not None else os.getenv("AEROFORGE_ENABLE_RUNNER", "") == "true"
    base = (data_dir or Path(os.getenv("AEROFORGE_DATA_DIR", "build/job-service"))).resolve()
    store = JobStore(base / "jobs.sqlite3")
    store.fail_inflight_on_restart()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aeroforge-job")
    processes: dict[str, subprocess.Popen[bytes]] = {}
    cancelled: set[str] = set()
    proc_lock = threading.RLock()
    app = FastAPI(title="AeroForge local job service", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.state.processes = processes
    metrics = Metrics()
    app.state.metrics = metrics

    @app.middleware("http")
    async def observe_requests(request: Request, call_next):
        started = time.monotonic()
        declared_length = request.headers.get("content-length")
        if declared_length is not None:
            try:
                content_length = int(declared_length)
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": "invalid Content-Length header"})
            if content_length < 0:
                return JSONResponse(status_code=400, content={"detail": "invalid Content-Length header"})
            if content_length > MAX_REQUEST_BYTES:
                return JSONResponse(status_code=413, content={"detail": "request body is too large"})
        response = await call_next(request)
        metrics.inc("aeroforge_requests_total", {"method": request.method, "status": str(response.status_code)})
        metrics.observe("aeroforge_request_latency", time.monotonic() - started)
        return response

    def authenticate(authorization: str | None = Header(default=None)) -> None:
        if len(configured_token) < 32:
            raise HTTPException(status_code=503, detail="API token is not configured with at least 32 characters")
        supplied = authorization.removeprefix("Bearer ") if authorization and authorization.startswith("Bearer ") else ""
        if not hmac.compare_digest(supplied, configured_token):
            raise HTTPException(status_code=401, detail="invalid bearer token", headers={"WWW-Authenticate": "Bearer"})

    def run_job(job_id: str, request: dict[str, Any], engine: str, workdir: Path) -> None:
        if (store.get(job_id) or {}).get("status") != "queued":
            return
        process: subprocess.Popen[bytes] | None = None
        try:
            store.transition(job_id, "running")
            workdir.mkdir(mode=0o700, parents=True, exist_ok=False)
            timeout_seconds = int(os.getenv("AEROFORGE_SU2_TIMEOUT", "1800"))
            if not 30 <= timeout_seconds <= 7200:
                raise ValueError("AEROFORGE_SU2_TIMEOUT must be in [30, 7200]")
            # Optional operator-pinned Python for pipeline/engine execution.
            # Not request-controlled: absolute path validated like SU2_BIN.
            python_bin = os.getenv("AEROFORGE_PYTHON", "")
            python_path = Path(python_bin) if python_bin else None
            if python_path is not None and (not python_path.is_absolute() or not python_path.is_file() or not os.access(python_path, os.X_OK)):
                store.transition(job_id, "failed", error="configured AEROFORGE_PYTHON is not an executable absolute path")
                return
            try:
                spec = DEFAULT_ENGINE_REGISTRY.require(engine)
            except ValueError:
                store.transition(job_id, "failed", error="engine is not registered")
                return
            if engine == "su2-wedge":
                su2_bin = Path(os.getenv("SU2_BIN", ""))
                if not enabled or not su2_bin.is_absolute() or not su2_bin.is_file() or not os.access(su2_bin, os.X_OK):
                    store.transition(job_id, "failed", error="runner disabled or configured SU2 binary is not an executable absolute path")
                    return
                if python_path is not None and (not python_path.is_absolute() or not python_path.is_file() or not os.access(python_path, os.X_OK)):
                    store.transition(job_id, "failed", error="configured AEROFORGE_PYTHON is not an executable absolute path")
                    return
                params = WedgeJob.model_validate(request)
                env = {
                    "PATH": "/usr/local/bin:/usr/bin:/bin",
                    "HOME": str(workdir),
                    "LANG": "C.UTF-8",
                    "PYTHONPATH": str(root / "integration"),
                    "PYTHONNOUSERSITE": "1",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "AEROFORGE_SU2_TIMEOUT": str(timeout_seconds),
                    "PYTHON": str(python_path) if python_path else "python3",
                }
                command = [sys.executable, "-m", "aeroforge_integration.exec_limited", "--", str(root / "integration" / "run_wedge_pipeline.sh"), "--workdir", str(workdir), "--su2-bin", str(su2_bin), "--theta-deg", str(params.theta_deg), "--mach", str(params.mach), "--target-size-m", str(params.target_mesh_size_m)]
            elif engine == "cad-parametric":
                if not enabled:
                    store.transition(job_id, "failed", error="runner disabled; set AEROFORGE_ENABLE_RUNNER=true explicitly")
                    return
                cad_python = python_path if python_path is not None else Path(sys.executable)
                if not cad_python.is_absolute() or not cad_python.is_file() or not os.access(cad_python, os.X_OK):
                    store.transition(job_id, "failed", error="configured CAD Python is not an executable absolute path")
                    return
                request_path = workdir / "request.json"
                if request_path.is_symlink():
                    raise ValueError("request.json must not be a symlink")
                flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                fd = os.open(str(request_path), flags, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(request, stream, sort_keys=True, separators=(",", ":"), allow_nan=False)
                    stream.write("\n")
                env = {
                    "PATH": "/usr/local/bin:/usr/bin:/bin",
                    "HOME": str(workdir),
                    "LANG": "C.UTF-8",
                    "PYTHONPATH": str(root / "integration"),
                    "PYTHONNOUSERSITE": "1",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "AEROFORGE_SU2_TIMEOUT": str(timeout_seconds),
                    "AEROFORGE_ENGINE_TIMEOUT": str(timeout_seconds),
                    "AEROFORGE_SOLVER_WORKDIR": str(workdir),
                    "AEROFORGE_ENGINE_ID": spec.engine_id,
                    "AEROFORGE_ENGINE_VERSION": spec.version,
                    "AEROFORGE_ENGINE_REQUEST_PATH": str(request_path),
                    # Keep numeric libraries single-threaded: the CAD runner does
                    # not need BLAS/OpenMP workers, and thread creation can fail
                    # under the exec_limited process-count cap on busy hosts.
                    "OPENBLAS_NUM_THREADS": "1",
                    "OMP_NUM_THREADS": "1",
                    "MKL_NUM_THREADS": "1",
                    "NUMEXPR_NUM_THREADS": "1",
                }
                # Needed by sandbox/CI Wheels shared libraries; server-provided,
                # never request-controlled.
                if os.environ.get("LD_LIBRARY_PATH"):
                    env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
                command = [sys.executable, "-m", "aeroforge_integration.exec_limited", "--", str(cad_python), "-m", "aeroforge_integration.solver_runner"]
            else:
                store.transition(job_id, "failed", error="local harness does not support this engine")
                return
            raw_log = workdir / "api-runner-raw.log"
            with raw_log.open("wb") as log_stream:
                with proc_lock:
                    if job_id in cancelled:
                        store.transition(job_id, "cancelled")
                        return
                    process = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log_stream, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
                    processes[job_id] = process
                try:
                    return_code = process.wait(timeout=timeout_seconds + 120)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        return_code = process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        return_code = process.wait()
                    store.transition(job_id, "failed", error="job exceeded configured wall-clock timeout")
                    return
            with raw_log.open("rb") as log_stream:
                log_stream.seek(max(0, raw_log.stat().st_size - 2_000_000))
                (workdir / "api-runner.log").write_bytes(log_stream.read(2_000_000))
            if job_id in cancelled:
                store.transition(job_id, "cancelled")
            elif return_code == 0:
                try:
                    _, resolved = load_publication_artifacts(
                        workdir,
                        expect_engine=engine,
                        expect_engine_version=spec.version,
                    )
                except Exception as exc:
                    store.transition(
                        job_id,
                        "failed",
                        error=f"artifact publication contract failed: {type(exc).__name__}: {exc}",
                    )
                    return
                store.emit(
                    job_id,
                    "artifacts",
                    {
                        "manifest": "manifest.json",
                        "artifacts": [artifact.descriptor() for artifact in resolved],
                    },
                )
                store.transition(job_id, "succeeded")
            else:
                store.transition(job_id, "failed", error=f"{engine} runner exited with status {return_code}; inspect api-runner.log")
        except Exception as exc:
            store.transition(job_id, "failed", error=f"runner exception: {type(exc).__name__}")
        finally:
            with proc_lock:
                processes.pop(job_id, None)
                cancelled.discard(job_id)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "mode": "local-only-harness"}

    @app.post("/v1/cad/intent", dependencies=[Depends(authenticate)])
    def parse_cad_intent(body: CadIntentRequest) -> dict[str, object]:
        from .cad_intent import parse_cad_prompt

        try:
            return parse_cad_prompt(body.prompt)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/metrics", dependencies=[Depends(authenticate)])
    def metrics_endpoint() -> PlainTextResponse:
        # Keep metrics behind the same local auth in this harness. Production
        # deployments should additionally restrict the scrape network path.
        return PlainTextResponse(metrics.render(), media_type="text/plain; version=0.0.4")

    @app.post("/v1/jobs", status_code=202, dependencies=[Depends(authenticate)], response_model=None)
    async def submit_job(
        request: Request,
        body: WedgeJob | EngineJobSubmission,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> dict[str, object] | JSONResponse:
        if not enabled:
            raise HTTPException(status_code=503, detail="solver runner is disabled; set AEROFORGE_ENABLE_RUNNER=true explicitly")
        if not idempotency_key or len(idempotency_key) != 64 or any(c not in "0123456789abcdef" for c in idempotency_key):
            raise HTTPException(status_code=400, detail="Idempotency-Key must be a lowercase SHA-256 hex digest of the request body")
        raw = await request.body()
        if len(raw) > MAX_REQUEST_BYTES:
            raise HTTPException(status_code=413, detail="request body is too large")
        if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), idempotency_key):
            raise HTTPException(status_code=409, detail="Idempotency-Key does not match this request body")
        if isinstance(body, EngineJobSubmission):
            try:
                spec = DEFAULT_ENGINE_REGISTRY.require(body.engine)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="engine is not registered") from exc
            if spec.engine_id not in {"su2-wedge", "cad-parametric"}:
                raise HTTPException(status_code=422, detail="local harness supports only su2-wedge and cad-parametric")
            try:
                validated = spec.validate_request(body.request)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            engine = spec.engine_id
            if engine == "su2-wedge":
                validated = WedgeJob.model_validate(validated).model_dump()
        else:
            engine = "su2-wedge"
            validated = body.model_dump()
        prior = store.idempotency_get(idempotency_key)
        if prior is not None:
            return JSONResponse(content=prior, status_code=200, headers={"Idempotency-Replayed": "true"})
        if not store.idempotency_reserve(idempotency_key):
            raise HTTPException(status_code=409, detail="Idempotency-Key is already in use for an unfinished submission")
        job_id = uuid4().hex
        workdir = base / "runs" / job_id
        if not store.create(job_id, validated, workdir, engine=engine):
            store.idempotency_release(idempotency_key)
            raise HTTPException(status_code=429, detail="single-runner capacity is full")
        response = {"id": job_id, "status": "queued", "events_url": f"/v1/jobs/{job_id}/events"}
        store.idempotency_commit(idempotency_key, job_id, response)
        executor.submit(run_job, job_id, validated, engine, workdir)
        return response

    @app.get("/v1/jobs/{job_id}", dependencies=[Depends(authenticate)])
    def get_job(job_id: str) -> dict[str, object]:
        job = store.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        job.pop("workdir", None)
        return job

    @app.post("/v1/jobs/{job_id}/cancel", dependencies=[Depends(authenticate)])
    def cancel_job(job_id: str) -> dict[str, str]:
        job = store.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            return {"id": job_id, "status": str(job["status"])}
        with proc_lock:
            cancelled.add(job_id)
            process = processes.get(job_id)
            if process and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        if job["status"] == "queued":
            store.transition(job_id, "cancelled")
        return {"id": job_id, "status": "cancelling" if process else "cancelled"}

    @app.get("/v1/jobs/{job_id}/events", dependencies=[Depends(authenticate)])
    async def job_events(
        job_id: str,
        request: Request,
        last_event_id: int = 0,
        last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
    ) -> StreamingResponse:
        if store.get(job_id) is None:
            raise HTTPException(status_code=404, detail="job not found")
        cursor = max(0, last_event_id)
        header_value = (last_event_id_header or "").strip()
        if header_value.isdigit() and len(header_value) <= 18:
            cursor = max(cursor, int(header_value))
        async def stream():
            nonlocal cursor
            while not await request.is_disconnected():
                records = store.events(job_id, cursor)
                for record in records:
                    cursor = int(record["id"])
                    yield f"id: {cursor}\nevent: {record['event']}\ndata: {json.dumps(record['data'], separators=(',', ':'))}\n\n"
                state = store.get(job_id)
                if state and state["status"] in {"succeeded", "failed", "cancelled"} and not records:
                    break
                if not records:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(0.5)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/v1/jobs/{job_id}/artifacts/{name}", dependencies=[Depends(authenticate)])
    def download_artifact(job_id: str, name: str) -> Response:
        if not is_valid_artifact_name(name):
            raise HTTPException(status_code=404, detail="artifact not found")
        job = store.get(job_id)
        if job is None or job["status"] != "succeeded":
            raise HTTPException(status_code=404, detail="job artifact not available")
        try:
            root_dir = Path(str(job["workdir"])).resolve(strict=True)
            spec = DEFAULT_ENGINE_REGISTRY.require(str(job["engine"]))
            _, resolved = load_publication_artifacts(
                root_dir,
                expect_engine=str(job["engine"]),
                expect_engine_version=spec.version,
            )
        except Exception as exc:
            raise HTTPException(status_code=409, detail="artifact manifest is invalid") from exc
        artifact = next((item for item in resolved if item.name == name), None)
        if artifact is None:
            raise HTTPException(status_code=404, detail="artifact not found")
        return Response(
            content=artifact.data,
            media_type=artifact.media_type,
            headers={
                "ETag": f'"{artifact.sha256}"',
                "X-Artifact-SHA256": artifact.sha256,
                "Content-Disposition": f'attachment; filename="{name}"',
            },
        )

    return app


def main() -> None:
    import uvicorn
    host = os.getenv("AEROFORGE_API_HOST", "127.0.0.1")
    if host not in {"127.0.0.1", "::1", "localhost"}:
        if os.getenv("AEROFORGE_ALLOW_REMOTE", "") != "I_ACCEPT_REMOTE_RISK" or len(os.getenv("AEROFORGE_API_TOKEN", "")) < 32:
            raise SystemExit("remote bind refused; keep localhost or explicitly set AEROFORGE_ALLOW_REMOTE=I_ACCEPT_REMOTE_RISK with a 32+ character token")
    uvicorn.run("aeroforge_integration.server:app", host=host, port=int(os.getenv("AEROFORGE_API_PORT", "8000")), access_log=False, server_header=False)


if __name__ == "__main__":
    main()


app = create_app()
