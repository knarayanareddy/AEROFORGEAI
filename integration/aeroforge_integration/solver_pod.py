"""Run solver jobs in a separate, no-egress Kubernetes pod.

The durable worker creates one Kubernetes Job per claimed attempt from the
server-side engine registry. The Job pod carries the
``app.kubernetes.io/component: solver-sandbox`` label, so the
``aeroforge-solver-sandbox`` NetworkPolicy denies all ingress and egress. The
worker and solver share the ``aeroforge-work`` PersistentVolumeClaim, but the
solver pod mounts only its own attempt directory through a validated
``subPath``. The validated engine request arrives as ``request.json`` in that
directory and manifest-declared artifacts are read from it. The solver pod
never mounts the shared PVC root and never mounts a service account token.
"""
from __future__ import annotations

import json
import logging
import math
import os
from pathlib import Path
import re
import ssl
import time
from typing import Any, Callable
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

from .engines import DEFAULT_ENGINE_REGISTRY, EngineRegistry, EngineSpec
from .provenance import is_immutable_image_ref

logger = logging.getLogger(__name__)

_DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
_DNS_SUBDOMAIN = re.compile(r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")
_SOLVER_COMPONENT = "solver-sandbox"


def _require_positive_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return float(value)


class KubernetesJobApi:
    """Small stdlib Kubernetes Jobs API client scoped to one namespace."""

    def __init__(
        self,
        *,
        api_url: str,
        namespace: str,
        token: str,
        ca_file: Path | None = None,
        timeout_seconds: float = 30.0,
        urlopen: Callable[..., Any] | None = None,
    ):
        if not isinstance(namespace, str) or not _DNS_LABEL.fullmatch(namespace):
            raise ValueError("Kubernetes namespace is invalid")
        if not isinstance(token, str) or not token or any(character.isspace() for character in token):
            raise ValueError("Kubernetes bearer token is required")
        parsed = urlsplit(api_url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            raise ValueError("Kubernetes API URL must be an HTTP(S) URL")
        if parsed.username or parsed.password:
            raise ValueError("Kubernetes API URL must not contain credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("Kubernetes API URL must not contain a query or fragment")
        if parsed.scheme == "http" and parsed.hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Kubernetes API URL must use HTTPS except for localhost")
        endpoint_path = parsed.path.rstrip("/")
        if any(segment in {".", ".."} for segment in endpoint_path.split("/") if segment):
            raise ValueError("Kubernetes API URL contains an unsafe path segment")
        timeout_seconds = _require_positive_number(timeout_seconds, "Kubernetes API timeout")
        self.namespace = namespace
        self._token = token
        self._scheme = parsed.scheme
        port = f":{parsed.port}" if parsed.port is not None else ""
        hostname = parsed.hostname.lower()
        display_host = f"[{hostname}]" if ":" in hostname else hostname
        self._host = f"{display_host}{port}"
        self._endpoint_path = endpoint_path
        self._timeout_seconds = timeout_seconds
        self._urlopen = urlopen or urllib.request.urlopen
        self._ssl_context: ssl.SSLContext | None = None
        if parsed.scheme == "https":
            if ca_file is not None:
                if not isinstance(ca_file, Path) or not ca_file.is_file():
                    raise ValueError("Kubernetes CA file must be an existing file")
                self._ssl_context = ssl.create_default_context(cafile=str(ca_file))
            else:
                self._ssl_context = ssl.create_default_context()

    def _job_path(self, name: str | None = None) -> str:
        base = f"{self._endpoint_path}/apis/batch/v1/namespaces/{quote(self.namespace)}/jobs"
        if name is None:
            return base
        if not isinstance(name, str) or not _DNS_LABEL.fullmatch(name):
            raise ValueError("Kubernetes Job name is invalid")
        return f"{base}/{quote(name)}"

    def _request(self, method: str, path: str, *, body: dict[str, Any] | None = None, query: str = "") -> dict[str, Any]:
        url = f"{self._scheme}://{self._host}{path}{query}"
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._token}",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        kwargs: dict[str, Any] = {"timeout": self._timeout_seconds}
        if self._ssl_context is not None:
            kwargs["context"] = self._ssl_context
        try:
            with self._urlopen(request, **kwargs) as response:
                status = int(getattr(response, "status", 200))
                if not 200 <= status < 300:
                    raise OSError(f"Kubernetes API {method} failed with status {status}")
                raw = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise FileNotFoundError("Kubernetes object not found") from exc
            raise OSError(f"Kubernetes API {method} failed with status {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise OSError(f"Kubernetes API {method} request failed") from exc
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OSError("Kubernetes API returned malformed JSON") from exc
        if not isinstance(payload, dict):
            raise OSError("Kubernetes API returned an unexpected document")
        return payload

    def create_job(self, job: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", self._job_path(), body=job)

    def get_job(self, name: str) -> dict[str, Any] | None:
        try:
            return self._request("GET", self._job_path(name))
        except FileNotFoundError:
            return None

    def delete_job(self, name: str) -> None:
        try:
            self._request("DELETE", self._job_path(name), query="?propagationPolicy=Background")
        except FileNotFoundError:
            return


def _status_count(value: Any, field: str) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise OSError(f"Kubernetes Job status {field} is invalid")
    return value


def _failure_detail(status: dict[str, Any]) -> tuple[str, str]:
    conditions = status.get("conditions")
    if isinstance(conditions, list):
        for condition in conditions:
            if isinstance(condition, dict) and condition.get("type") == "Failed":
                reason = str(condition.get("reason") or "")
                message = str(condition.get("message") or "")
                detail = f"solver pod failed: {reason}: {message}" if message else f"solver pod failed: {reason}"
                return reason, detail[:4096]
    return "", "solver pod failed without a Failure condition"


class KubernetesSolverExecutor:
    """Dispatch solver execution to an isolated Job pod sharing the work volume."""

    def __init__(
        self,
        *,
        api: KubernetesJobApi,
        solver_image: str,
        work_pvc: str,
        work_root: Path,
        work_mount_path: Path = Path("/work"),
        su2_bin: str = "/opt/su2/bin/SU2_CFD",
        python_bin: str | None = None,
        repo_root: str | None = None,
        su2_timeout_seconds: int = 1800,
        active_deadline_seconds: int = 1920,
        poll_interval_seconds: float = 0.5,
        registry: EngineRegistry | None = None,
    ):
        if not isinstance(api, KubernetesJobApi):
            raise TypeError("api must be a KubernetesJobApi")
        if not is_immutable_image_ref(solver_image):
            raise ValueError("solver image must be an immutable repository@sha256 digest reference")
        if not isinstance(work_pvc, str) or not _DNS_SUBDOMAIN.fullmatch(work_pvc):
            raise ValueError("solver work PVC name is invalid")
        if not isinstance(work_root, Path) or not work_root.is_absolute():
            raise ValueError("work_root must be an absolute Path")
        if not isinstance(work_mount_path, Path) or not work_mount_path.is_absolute():
            raise ValueError("work_mount_path must be an absolute Path")
        resolved_mount = Path(os.path.normpath(str(work_mount_path)))
        resolved_root = Path(os.path.normpath(str(work_root)))
        if resolved_root == resolved_mount or resolved_mount not in resolved_root.parents:
            raise ValueError("work_root must be strictly inside work_mount_path so the solver pod can isolate job directories")
        for label, value in (("su2_bin", su2_bin), ("python_bin", python_bin), ("repo_root", repo_root)):
            if value is None and label in {"python_bin", "repo_root"}:
                continue
            if (
                not isinstance(value, str)
                or not value
                or not os.path.isabs(value)
                or "\x00" in value
                or "\n" in value
                or "\r" in value
            ):
                raise ValueError(f"{label} must be an absolute path")
        if isinstance(su2_timeout_seconds, bool) or not isinstance(su2_timeout_seconds, int) or not 30 <= su2_timeout_seconds <= 7200:
            raise ValueError("su2_timeout_seconds must be in [30, 7200]")
        if isinstance(active_deadline_seconds, bool) or not isinstance(active_deadline_seconds, int) or active_deadline_seconds < 1:
            raise ValueError("active_deadline_seconds must be a positive integer")
        if registry is not None and not isinstance(registry, EngineRegistry):
            raise TypeError("registry must be an EngineRegistry")
        self.api = api
        self.solver_image = solver_image
        self.work_pvc = work_pvc
        self.work_root = work_root
        self.work_mount_path = work_mount_path
        self.su2_bin = su2_bin
        self.python_bin = python_bin
        self.repo_root = repo_root
        self.su2_timeout_seconds = su2_timeout_seconds
        self.active_deadline_seconds = active_deadline_seconds
        self.poll_interval_seconds = _require_positive_number(poll_interval_seconds, "poll_interval_seconds")
        self.registry = registry if registry is not None else DEFAULT_ENGINE_REGISTRY

    @staticmethod
    def _job_name(context: Any) -> str:
        name = f"aeroforge-solver-{context.job_id.hex}-{context.attempt}"
        if len(name) > 63 or not _DNS_LABEL.fullmatch(name):
            raise ValueError("solver Job name is invalid")
        return name

    def _job_subpath(self, workdir: Path) -> str:
        """Return a safe PVC-relative subPath for one job/attempt directory."""
        if not isinstance(workdir, Path) or not workdir.is_absolute():
            raise ValueError("solver job work directory must be an absolute Path")
        if any(part in {"", ".", ".."} for part in workdir.parts):
            raise ValueError("solver job work directory must not contain relative path segments")
        # Use realpath so the subPath check matches __call__, which resolves
        # symlinked mount paths before validating the attempt directory.
        mount = Path(os.path.realpath(str(self.work_mount_path)))
        root = Path(os.path.realpath(str(self.work_root)))
        normalized = Path(os.path.realpath(str(workdir)))
        if normalized == root:
            raise ValueError("solver job must mount a job attempt directory, not the work root")
        if root not in normalized.parents:
            raise ValueError("job work directory is outside the shared solver work root")
        if mount not in normalized.parents:
            raise ValueError("job work directory is outside the shared solver work mount")
        try:
            relative = normalized.relative_to(mount)
        except ValueError as exc:
            raise ValueError("job work directory is outside the shared solver work mount") from exc
        parts = relative.parts
        if not parts or any(
            part in {"", ".", ".."}
            or "/" in part
            or "\\" in part
            or "\x00" in part
            or "\n" in part
            or "\r" in part
            for part in parts
        ):
            raise ValueError("solver Job work subPath is invalid")
        subpath = "/".join(parts)
        if not subpath or subpath.startswith("/") or subpath in {".", ".."}:
            raise ValueError("solver Job work subPath is invalid")
        return subpath

    @staticmethod
    def _write_request_file(workdir: Path, request: dict[str, Any]) -> Path:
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
        return request_path

    def _build_job(self, context: Any, workdir: Path, spec: EngineSpec) -> dict[str, Any]:
        name = self._job_name(context)
        pod_workdir = Path(os.path.normpath(str(workdir)))
        work_subpath = self._job_subpath(pod_workdir)
        labels = {
            "app.kubernetes.io/name": "aeroforge",
            "app.kubernetes.io/component": _SOLVER_COMPONENT,
        }
        image = spec.image_ref if spec.image_ref is not None else self.solver_image
        env_values: dict[str, str] = {
            # /tmp is an emptyDir in the solver pod, so the image's HOME path is
            # not present. Use the job work directory, which is writable by
            # uid 10001 and isolated per attempt, for tool caches and config.
            "HOME": str(pod_workdir),
            "AEROFORGE_SOLVER_WORKDIR": str(pod_workdir),
            "AEROFORGE_ENGINE_ID": spec.engine_id,
            "AEROFORGE_ENGINE_VERSION": spec.version,
            "AEROFORGE_ENGINE_REQUEST_PATH": str(pod_workdir / "request.json"),
            "AEROFORGE_ENGINE_TIMEOUT": str(self.su2_timeout_seconds),
            "AEROFORGE_IMAGE_DIGEST": image.rsplit("@", 1)[-1],
        }
        if spec.engine_id == "su2-wedge":
            env_values.update({
                "AEROFORGE_SU2_TIMEOUT": str(self.su2_timeout_seconds),
                "SU2_BIN": self.su2_bin,
            })
            if self.python_bin is not None:
                env_values["AEROFORGE_PYTHON"] = self.python_bin
            if self.repo_root is not None:
                env_values["AEROFORGE_REPO_ROOT"] = self.repo_root
        elif spec.engine_id == "cad-parametric":
            env_values.update(
                {
                    "OPENBLAS_NUM_THREADS": "1",
                    "OMP_NUM_THREADS": "1",
                    "MKL_NUM_THREADS": "1",
                    "NUMEXPR_NUM_THREADS": "1",
                }
            )
        for key, value in spec.environment:
            env_values[key] = value
        env = [{"name": key, "value": value} for key, value in env_values.items()]
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {
                "name": name,
                "namespace": self.api.namespace,
                "labels": labels,
            },
            "spec": {
                "backoffLimit": 0,
                "activeDeadlineSeconds": self.active_deadline_seconds,
                "ttlSecondsAfterFinished": 300,
                "template": {
                    "metadata": {"labels": dict(labels)},
                    "spec": {
                        "restartPolicy": "Never",
                        "automountServiceAccountToken": False,
                        "enableServiceLinks": False,
                        "securityContext": {
                            "runAsNonRoot": True,
                            "runAsUser": 10001,
                            "runAsGroup": 10001,
                            "fsGroup": 10001,
                            "fsGroupChangePolicy": "OnRootMismatch",
                            "seccompProfile": {"type": "RuntimeDefault"},
                        },
                        "containers": [
                            {
                                "name": "solver",
                                "image": image,
                                "imagePullPolicy": "IfNotPresent",
                                "command": list(spec.runner_command),
                                "env": env,
                                "resources": {
                                    "requests": {
                                        "cpu": spec.resources.cpu_request,
                                        "memory": spec.resources.memory_request,
                                    },
                                    "limits": {
                                        "cpu": spec.resources.cpu_limit,
                                        "memory": spec.resources.memory_limit,
                                    },
                                },
                                "securityContext": {
                                    "allowPrivilegeEscalation": False,
                                    "readOnlyRootFilesystem": True,
                                    "capabilities": {"drop": ["ALL"]},
                                },
                                "volumeMounts": [
                                    {
                                        "name": "work",
                                        "mountPath": str(pod_workdir),
                                        "subPath": work_subpath,
                                    },
                                    {"name": "tmp", "mountPath": "/tmp"},
                                ],
                            }
                        ],
                        "volumes": [
                            {"name": "work", "persistentVolumeClaim": {"claimName": self.work_pvc}},
                            {"name": "tmp", "emptyDir": {"sizeLimit": "2Gi"}},
                        ],
                    },
                },
            },
        }

    def __call__(self, context: Any) -> Any:
        # Imported lazily to avoid a module import cycle with worker.py.
        from .worker import ExecutionOutcome

        if context.cancel_event.is_set():
            return ExecutionOutcome("cancelled")
        if time.monotonic() >= context.deadline:
            return ExecutionOutcome(
                "failed",
                "wall_timeout",
                "job exceeded configured wall-clock timeout",
            )
        try:
            mount = self.work_mount_path.resolve(strict=True)
            root = self.work_root.resolve(strict=True)
            workdir = Path(context.workdir).resolve(strict=True)
        except OSError as exc:
            raise ValueError("solver work directory is missing") from exc
        if not mount.is_dir() or not root.is_dir():
            raise ValueError("solver work mount and root must be directories")
        if root == mount or mount not in root.parents:
            raise ValueError("solver work root is outside the shared solver work mount")
        if workdir == root or root not in workdir.parents:
            raise ValueError("solver job work directory must be a job attempt directory below the shared solver work root")
        if workdir == mount or mount not in workdir.parents:
            raise ValueError("job work directory is outside the shared solver work mount")
        if not workdir.is_dir():
            raise ValueError("job work directory is not a directory")
        # Validate the subPath before writing files or creating the Kubernetes Job.
        self._job_subpath(workdir)
        spec = self.registry.require(context.engine)
        validated_request = spec.validate_request(context.request)
        self._write_request_file(workdir, validated_request)
        name = self._job_name(context)
        self.api.create_job(self._build_job(context, workdir, spec))
        try:
            while True:
                if context.cancel_event.is_set():
                    return ExecutionOutcome("cancelled")
                if time.monotonic() >= context.deadline:
                    return ExecutionOutcome(
                        "failed",
                        "wall_timeout",
                        "job exceeded configured wall-clock timeout",
                    )
                job = self.api.get_job(name)
                if job is not None:
                    status = job.get("status")
                    if status is None:
                        status = {}
                    if not isinstance(status, dict):
                        raise OSError("Kubernetes Job status is malformed")
                    if _status_count(status.get("succeeded"), "succeeded") >= 1:
                        return ExecutionOutcome("succeeded")
                    if _status_count(status.get("failed"), "failed") >= 1:
                        reason, detail = _failure_detail(status)
                        if reason == "DeadlineExceeded":
                            return ExecutionOutcome("failed", "wall_timeout", detail)
                        return ExecutionOutcome("failed", "runner_exit", detail)
                remaining = context.deadline - time.monotonic()
                context.cancel_event.wait(timeout=min(self.poll_interval_seconds, max(0.0, remaining)))
        finally:
            try:
                self.api.delete_job(name)
            except Exception:  # noqa: BLE001 - keep the failure outcome; TTL cleans up the Job
                logger.warning("could not delete solver Job %s", name, exc_info=True)
