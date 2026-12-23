"""Optional OpenCADStudio desktop sidecar bridge (stdlib only).

The production API exposes authenticated ``/v1/cad/editor/...`` routes that
proxy typed CAD editing actions to a locally configured OpenCADStudio desktop
REST endpoint (``--http``). The browser never talks to loopback and never gets
the OpenCADStudio bearer token; the token stays in this process.

Configuration comes from the environment and fails closed:

- ``AEROFORGE_CAD_EDITOR_URL`` must be a loopback http(s) URL ending in
  ``/api/v1`` (for example ``http://127.0.0.1:8090/api/v1``);
- ``AEROFORGE_CAD_EDITOR_TOKEN`` must be a non-empty bearer token with no
  whitespace;
- ``AEROFORGE_CAD_EDITOR_WORK_DIR`` must be an existing, non-symlink directory
  that holds the ``inputs/`` staging area and ``exports/`` output area;
- ``AEROFORGE_ENABLE_CAD_EDITOR=false`` explicitly disables the sidecar even
  when the other values are set.

When any value is missing or invalid the bridge is disabled and reports a safe
reason. No token, filesystem path, or configured URL is returned to the
browser. No OpenCADStudio code is linked or copied into AeroForge.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
import uuid
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

CAD_EDITOR_SCHEMA = "aeroforge.cad-editor.v1"

ENV_CAD_EDITOR_URL = "AEROFORGE_CAD_EDITOR_URL"
ENV_CAD_EDITOR_TOKEN = "AEROFORGE_CAD_EDITOR_TOKEN"
ENV_CAD_EDITOR_WORK_DIR = "AEROFORGE_CAD_EDITOR_WORK_DIR"
ENV_ENABLE_CAD_EDITOR = "AEROFORGE_ENABLE_CAD_EDITOR"

MAX_SESSIONS = 32
MAX_UPSTREAM_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_EXPORT_BYTES = 64 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 5.0
ALLOWED_EXPORT_FORMATS = ("step", "dxf", "dwg")
_SESSION_ID_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_HANDLE_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_LAYER_PATTERN = re.compile(r"^[A-Za-z0-9 ._-]{1,128}$")
_SUFFIX_PATTERN = re.compile(r"^\.[a-z0-9]{1,12}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_SENSITIVE_STATE_KEYS = frozenset(
    {
        "path",
        "paths",
        "file",
        "files",
        "filename",
        "file_path",
        "filepath",
        "document_path",
        "url",
        "uri",
        "token",
        "authorization",
        "cwd",
        "workdir",
        "work_dir",
        "root",
    }
)
_ENTITY_TYPES = frozenset({"Line", "Circle", "LwPolyline", "Text"})


class CadEditorError(Exception):
    """Base class for bridge failures with safe, browser-visible messages."""


class CadEditorNotFoundError(CadEditorError):
    """The editor session is unknown or not owned by the caller."""


class CadEditorValidationError(CadEditorError):
    """A typed edit or export request is invalid."""


class CadEditorUpstreamError(CadEditorError):
    """The OpenCADStudio sidecar is unavailable or rejected the call."""


def validate_loopback_editor_url(raw: Any) -> str | None:
    """Return a safe reason when the configured URL is invalid, else None."""
    if not isinstance(raw, str) or not raw.strip():
        return "CAD editor sidecar URL is missing"
    if raw != raw.strip() or any(ch.isspace() for ch in raw):
        return "CAD editor sidecar URL is invalid"
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return "CAD editor sidecar URL is invalid"
    if parts.scheme not in {"http", "https"}:
        return "CAD editor sidecar URL must use http or https"
    if parts.username is not None or parts.password is not None:
        return "CAD editor sidecar URL must not contain credentials"
    if parts.hostname not in _LOOPBACK_HOSTS:
        return "CAD editor sidecar URL must use a loopback host"
    if port is not None and not 1 <= port <= 65535:
        return "CAD editor sidecar URL port is invalid"
    if parts.query or parts.fragment:
        return "CAD editor sidecar URL must not have a query or fragment"
    if parts.path.rstrip("/") != "/api/v1":
        return "CAD editor sidecar URL path must be /api/v1"
    return None


def normalized_loopback_editor_url(raw: Any) -> str | None:
    """Return the normalized base URL (no trailing slash) or None when invalid."""
    if validate_loopback_editor_url(raw) is not None:
        return None
    parts = urlsplit(raw)
    return f"{parts.scheme}://{parts.netloc}/api/v1"


def _prepare_work_dirs(raw: Any) -> tuple[Path | None, Path | None, str | None]:
    """Create and verify inputs/exports directories inside the work folder."""
    if not isinstance(raw, (str, Path)) or not str(raw).strip():
        return None, None, "CAD editor sidecar work directory is missing"
    try:
        candidate = Path(raw)
        if candidate.is_symlink():
            return None, None, "CAD editor sidecar work directory must not be a symlink"
        if not candidate.exists() or not candidate.is_dir():
            return None, None, "CAD editor sidecar work directory must be an existing directory"
        root = candidate.resolve(strict=True)
    except OSError:
        return None, None, "CAD editor sidecar work directory is invalid"
    subdirs: list[Path] = []
    for name in ("inputs", "exports"):
        sub = root / name
        try:
            if sub.is_symlink():
                return None, None, "CAD editor sidecar work subdirectory must not be a symlink"
            if not sub.exists():
                sub.mkdir(mode=0o700)
            if not sub.is_dir():
                return None, None, "CAD editor sidecar work subdirectory is not a directory"
            resolved = sub.resolve(strict=True)
        except OSError:
            return None, None, "CAD editor sidecar work directory is invalid"
        if resolved.parent != root:
            return None, None, "CAD editor sidecar work subdirectory escapes the work directory"
        subdirs.append(resolved)
    return subdirs[0], subdirs[1], None


def _is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _validate_point(value: Any, field: str) -> list[float]:
    if not isinstance(value, list) or len(value) not in (2, 3):
        raise CadEditorValidationError(f"{field} must be a list of 2 or 3 finite numbers")
    if not all(_is_finite_number(item) for item in value):
        raise CadEditorValidationError(f"{field} must contain finite numbers only")
    return [float(item) for item in value]


def _validate_layer(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _LAYER_PATTERN.fullmatch(value) or value in {".", ".."}:
        raise CadEditorValidationError("layer is invalid")
    return value


def _validate_entity(entity: Any) -> dict[str, Any]:
    if not isinstance(entity, dict):
        raise CadEditorValidationError("each entity must be a JSON object")
    entity_type = entity.get("type")
    if entity_type not in _ENTITY_TYPES:
        raise CadEditorValidationError("entity type is not allowed")
    if entity_type == "Line":
        allowed = {"type", "start", "end", "layer"}
    elif entity_type == "Circle":
        allowed = {"type", "center", "radius", "layer"}
    elif entity_type == "LwPolyline":
        allowed = {"type", "vertices", "closed", "layer"}
    else:
        allowed = {"type", "value", "position", "height", "layer"}
    if set(entity) - allowed:
        raise CadEditorValidationError("entity contains fields that are not allowed")
    result: dict[str, Any] = {"type": entity_type}
    layer = _validate_layer(entity.get("layer"))
    if layer is not None:
        result["layer"] = layer
    if entity_type == "Line":
        result["start"] = _validate_point(entity.get("start"), "start")
        result["end"] = _validate_point(entity.get("end"), "end")
    elif entity_type == "Circle":
        result["center"] = _validate_point(entity.get("center"), "center")
        radius = entity.get("radius")
        if not _is_finite_number(radius) or not 0 < float(radius) <= 1e9:
            raise CadEditorValidationError("circle radius must be a positive finite number")
        result["radius"] = float(radius)
    elif entity_type == "LwPolyline":
        vertices = entity.get("vertices")
        if not isinstance(vertices, list) or not 2 <= len(vertices) <= 1000:
            raise CadEditorValidationError("polyline vertices must contain 2 to 1000 points")
        result["vertices"] = [
            _validate_point(point, "vertices") for point in vertices
        ]
        if "closed" in entity:
            if not isinstance(entity["closed"], bool):
                raise CadEditorValidationError("polyline closed flag must be a boolean")
            result["closed"] = entity["closed"]
    else:
        value = entity.get("value")
        if not isinstance(value, str) or not 1 <= len(value) <= 256:
            raise CadEditorValidationError("text value must be a short string")
        result["value"] = value
        result["position"] = _validate_point(entity.get("position"), "position")
        height = entity.get("height")
        if not _is_finite_number(height) or not 0 < float(height) <= 1e9:
            raise CadEditorValidationError("text height must be a positive finite number")
        result["height"] = float(height)
    return result


def validate_editor_edit(edit: Any) -> tuple[str, dict[str, Any]]:
    """Validate a typed edit envelope and return (ocs_endpoint, payload)."""
    if not isinstance(edit, dict):
        raise CadEditorValidationError("edit must be a JSON object")
    op = edit.get("op")
    if op == "transform":
        if set(edit) != {"op", "handles", "action", "vector"}:
            raise CadEditorValidationError("transform requires only op, handles, action, and vector")
        handles = edit.get("handles")
        if (
            not isinstance(handles, list)
            or not 1 <= len(handles) <= 100
            or not all(isinstance(item, str) and _HANDLE_PATTERN.fullmatch(item) for item in handles)
        ):
            raise CadEditorValidationError("handles must contain 1 to 100 entity handles")
        if edit.get("action") != "move":
            raise CadEditorValidationError("only the move transform action is allowed")
        vector = edit.get("vector")
        if (
            not isinstance(vector, list)
            or len(vector) != 2
            or not all(_is_finite_number(item) for item in vector)
        ):
            raise CadEditorValidationError("vector must contain exactly 2 finite numbers")
        return "entities/transform", {
            "handles": list(handles),
            "action": "move",
            "vector": [float(item) for item in vector],
        }
    if op == "create_entities":
        if set(edit) != {"op", "entities"}:
            raise CadEditorValidationError("create_entities requires only op and entities")
        entities = edit.get("entities")
        if not isinstance(entities, list) or not 1 <= len(entities) <= 100:
            raise CadEditorValidationError("entities must contain 1 to 100 entities")
        return "entities", {"entities": [_validate_entity(item) for item in entities]}
    if op in {"undo", "redo"}:
        if set(edit) != {"op"}:
            raise CadEditorValidationError(f"{op} does not accept other fields")
        return op, {}
    raise CadEditorValidationError("unsupported edit operation")


def sanitize_ocs_state(value: Any, *, redact_tokens: tuple[str, ...] = (), _depth: int = 0) -> Any:
    """Keep a JSON-safe state summary without paths, tokens, or configured roots."""
    if _depth > 12:
        return None
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            if key.lower() in _SENSITIVE_STATE_KEYS:
                continue
            result[key] = sanitize_ocs_state(
                item, redact_tokens=redact_tokens, _depth=_depth + 1
            )
            if len(result) >= 256:
                break
        return result
    if isinstance(value, list):
        return [
            sanitize_ocs_state(item, redact_tokens=redact_tokens, _depth=_depth + 1)
            for item in value[:256]
        ]
    if isinstance(value, str):
        text = value
        for token in redact_tokens:
            if token and token in text:
                text = text.replace(token, "<editor>")
        return text[:2048]
    if isinstance(value, (bool, int)) or value is None:
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return None


@dataclass(frozen=True)
class _EditorSession:
    session_id: str
    tenant_id: uuid.UUID
    project_id: uuid.UUID
    user_id: uuid.UUID
    job_id: str
    artifact_name: str
    artifact_sha256: str
    staged_path: Path


Transport = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]]


def _urlopen_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, bytes]:
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - URL is validated loopback
            status = int(response.status)
            data = response.read(MAX_UPSTREAM_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        status = int(exc.code)
        try:
            data = exc.read(MAX_UPSTREAM_RESPONSE_BYTES + 1)
        except Exception:  # noqa: BLE001 - never echo arbitrary upstream bodies
            data = b""
    except (URLError, TimeoutError, OSError) as exc:
        raise CadEditorUpstreamError("CAD editor sidecar is not reachable") from exc
    if len(data) > MAX_UPSTREAM_RESPONSE_BYTES:
        raise CadEditorUpstreamError("CAD editor sidecar response is too large")
    return status, data


class CadEditorBridge:
    """Loopback-only HTTP bridge to an OpenCADStudio desktop sidecar."""

    def __init__(
        self,
        *,
        url: str | None = None,
        token: str | None = None,
        work_dir: str | Path | None = None,
        enabled_flag: bool = True,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: Transport | None = None,
        id_factory: Callable[[], str] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._url = url
        self._token = token
        self._reason: str | None = None
        self._base_url: str | None = None
        self._inputs_dir: Path | None = None
        self._exports_dir: Path | None = None
        self._work_root: str | None = None
        self._sessions: dict[str, _EditorSession] = {}
        self._version: str | None = None
        self._timeout = float(timeout_seconds)
        self._transport: Transport = transport or _urlopen_transport
        self._id_factory = id_factory or (lambda: str(uuid.uuid4()))
        self._clock = clock or time.time

        if not enabled_flag:
            self._reason = "CAD editor sidecar is disabled"
            return
        if url is None and token is None and work_dir is None:
            self._reason = "CAD editor sidecar is not configured"
            return
        url_reason = validate_loopback_editor_url(url)
        if url_reason is not None:
            self._reason = url_reason
            return
        if (
            not isinstance(token, str)
            or not token
            or token != token.strip()
            or any(ch.isspace() for ch in token)
        ):
            self._reason = "CAD editor sidecar token is missing or invalid"
            return
        inputs_dir, exports_dir, work_reason = _prepare_work_dirs(work_dir)
        if work_reason is not None or inputs_dir is None or exports_dir is None:
            self._reason = work_reason or "CAD editor sidecar work directory is invalid"
            return
        self._base_url = normalized_loopback_editor_url(url)
        if self._base_url is None:
            self._reason = "CAD editor sidecar URL is invalid"
            return
        self._inputs_dir = inputs_dir
        self._exports_dir = exports_dir
        self._work_root = str(inputs_dir.parent)

    @classmethod
    def disabled(cls, reason: str = "CAD editor sidecar is not configured") -> "CadEditorBridge":
        bridge = cls()
        bridge._reason = reason
        return bridge

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        **kwargs: Any,
    ) -> "CadEditorBridge":
        source = os.environ if env is None else env
        enabled_flag = source.get(ENV_ENABLE_CAD_EDITOR, "").strip().lower() != "false"
        url = source.get(ENV_CAD_EDITOR_URL)
        token = source.get(ENV_CAD_EDITOR_TOKEN)
        work_dir = source.get(ENV_CAD_EDITOR_WORK_DIR)
        if not enabled_flag:
            return cls.disabled("CAD editor sidecar is disabled")
        if not url and not token and not work_dir:
            return cls.disabled("CAD editor sidecar is not configured")
        return cls(
            url=url,
            token=token,
            work_dir=work_dir,
            enabled_flag=enabled_flag,
            **kwargs,
        )

    @property
    def enabled(self) -> bool:
        return self._reason is None and self._base_url is not None

    @property
    def unavailable_reason(self) -> str:
        return self._reason or "CAD editor sidecar is unavailable"

    def __repr__(self) -> str:  # never include the configured token
        return f"CadEditorBridge(enabled={self.enabled!r})"

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise CadEditorUpstreamError(self.unavailable_reason)
        if validate_loopback_editor_url(self._url) is not None:
            raise CadEditorUpstreamError("CAD editor sidecar URL is invalid")

    def _call_json(self, method: str, endpoint: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        self._require_enabled()
        base = self._base_url
        assert base is not None
        url = f"{base}/{endpoint.lstrip('/')}"
        body: bytes | None = None
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
        }
        if payload is not None:
            try:
                body = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise CadEditorValidationError("CAD editor request is not valid JSON") from exc
            headers["Content-Type"] = "application/json"
        try:
            status, data = self._transport(method, url, headers, body, self._timeout)
        except CadEditorUpstreamError:
            raise
        except Exception as exc:  # noqa: BLE001 - sanitize transport failures
            raise CadEditorUpstreamError("CAD editor sidecar is not reachable") from exc
        if not 200 <= int(status) < 300:
            raise CadEditorUpstreamError(f"CAD editor sidecar returned HTTP {int(status)}")
        if not data:
            return {}
        try:
            parsed = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CadEditorUpstreamError("CAD editor sidecar returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise CadEditorUpstreamError("CAD editor sidecar returned an unexpected response")
        return parsed

    def ready(self) -> dict[str, Any]:
        if not self.enabled:
            return {
                "schema": CAD_EDITOR_SCHEMA,
                "enabled": False,
                "available": False,
                "editor_version": None,
                "reason": self.unavailable_reason,
            }
        try:
            data = self._call_json("GET", "ready")
        except CadEditorError as exc:
            return {
                "schema": CAD_EDITOR_SCHEMA,
                "enabled": True,
                "available": False,
                "editor_version": None,
                "reason": str(exc),
            }
        version = data.get("version") if isinstance(data.get("version"), str) else None
        if version is not None and len(version) > 64:
            version = version[:64]
        self._version = version
        return {
            "schema": CAD_EDITOR_SCHEMA,
            "enabled": True,
            "available": True,
            "editor_version": version,
            "reason": None,
        }

    def open_session(
        self,
        *,
        tenant_id: uuid.UUID,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        job_id: uuid.UUID,
        artifact_name: str,
        data: bytes,
        artifact_sha256: str,
    ) -> dict[str, Any]:
        self._require_enabled()
        if self._inputs_dir is None:
            raise CadEditorUpstreamError(self.unavailable_reason)
        if not isinstance(data, bytes) or not data:
            raise CadEditorValidationError("artifact bytes are empty")
        session_id = str(self._id_factory())
        if not _SESSION_ID_PATTERN.fullmatch(session_id):
            raise CadEditorUpstreamError("could not allocate an editor session")
        suffix = Path(artifact_name).suffix.lower()
        if not _SUFFIX_PATTERN.fullmatch(suffix):
            suffix = ""
        staged_path = self._inputs_dir / f"{session_id}{suffix}"
        try:
            with staged_path.open("xb") as stream:
                stream.write(data)
        except OSError as exc:
            raise CadEditorUpstreamError("could not stage the artifact for the CAD editor") from exc
        try:
            self._call_json("POST", "open", {"path": str(staged_path)})
        except Exception:
            try:
                staged_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        if len(self._sessions) >= MAX_SESSIONS:
            oldest_id = next(iter(self._sessions))
            oldest = self._sessions.pop(oldest_id)
            try:
                oldest.staged_path.unlink(missing_ok=True)
            except OSError:
                pass
        self._sessions[session_id] = _EditorSession(
            session_id=session_id,
            tenant_id=tenant_id,
            project_id=project_id,
            user_id=user_id,
            job_id=str(job_id),
            artifact_name=artifact_name,
            artifact_sha256=artifact_sha256,
            staged_path=staged_path,
        )
        return {
            "schema": CAD_EDITOR_SCHEMA,
            "sessionId": session_id,
            "jobId": str(job_id),
            "artifactName": artifact_name,
            "artifactSha256": artifact_sha256,
            "editor": {"version": self._version},
        }

    def _require_session(
        self,
        *,
        tenant_id: uuid.UUID,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        session_id: str,
    ) -> _EditorSession:
        if not isinstance(session_id, str) or not _SESSION_ID_PATTERN.fullmatch(session_id):
            raise CadEditorNotFoundError("editor session not found")
        session = self._sessions.get(session_id)
        if (
            session is None
            or session.tenant_id != tenant_id
            or session.project_id != project_id
            or session.user_id != user_id
        ):
            raise CadEditorNotFoundError("editor session not found")
        return session

    def _redact_tokens(self) -> tuple[str, ...]:
        values = [self._work_root, self._inputs_dir and str(self._inputs_dir), self._exports_dir and str(self._exports_dir)]
        return tuple(value for value in values if value)

    def get_session_state(
        self,
        *,
        tenant_id: uuid.UUID,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        session_id: str,
    ) -> dict[str, Any]:
        self._require_enabled()
        session = self._require_session(
            tenant_id=tenant_id,
            project_id=project_id,
            user_id=user_id,
            session_id=session_id,
        )
        data = self._call_json("GET", "state")
        state = sanitize_ocs_state(data, redact_tokens=self._redact_tokens())
        return {
            "schema": CAD_EDITOR_SCHEMA,
            "sessionId": session.session_id,
            "jobId": session.job_id,
            "artifactName": session.artifact_name,
            "state": state if isinstance(state, dict) else {"value": state},
        }

    def apply_edit(
        self,
        *,
        tenant_id: uuid.UUID,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        session_id: str,
        edit: Any,
    ) -> dict[str, Any]:
        self._require_enabled()
        session = self._require_session(
            tenant_id=tenant_id,
            project_id=project_id,
            user_id=user_id,
            session_id=session_id,
        )
        endpoint, payload = validate_editor_edit(edit)
        data = self._call_json("POST", endpoint, payload)
        ok = data.get("ok") if isinstance(data.get("ok"), bool) else True
        result = data.get("result")
        if result is None:
            result = {key: value for key, value in data.items() if key != "ok"}
        safe_result = sanitize_ocs_state(result, redact_tokens=self._redact_tokens())
        if not isinstance(safe_result, dict):
            safe_result = {"value": safe_result}
        return {
            "schema": CAD_EDITOR_SCHEMA,
            "sessionId": session.session_id,
            "ok": bool(ok),
            "result": safe_result,
        }

    def export_session(
        self,
        *,
        tenant_id: uuid.UUID,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        session_id: str,
        format: str,
    ) -> dict[str, Any]:
        self._require_enabled()
        session = self._require_session(
            tenant_id=tenant_id,
            project_id=project_id,
            user_id=user_id,
            session_id=session_id,
        )
        if format not in ALLOWED_EXPORT_FORMATS:
            raise CadEditorValidationError("format must be step, dxf, or dwg")
        if self._exports_dir is None:
            raise CadEditorUpstreamError(self.unavailable_reason)
        stamp = f"{int(self._clock() * 1000):x}"
        name = f"{session.session_id}-{stamp}-{uuid.uuid4().hex[:8]}.{format}"
        output_path = self._exports_dir / name
        if output_path.exists() or output_path.is_symlink():
            raise CadEditorUpstreamError("could not allocate an export filename")
        self._call_json("POST", "save", {"path": str(output_path)})
        try:
            if output_path.is_symlink():
                raise CadEditorUpstreamError("CAD editor export must not be a symlink")
            resolved = output_path.resolve(strict=True)
            if resolved.parent != self._exports_dir or not resolved.is_file():
                raise CadEditorUpstreamError("CAD editor export escaped the export directory")
            size = resolved.stat().st_size
            if size <= 0:
                raise CadEditorUpstreamError("CAD editor export is empty")
            if size > MAX_EXPORT_BYTES:
                raise CadEditorUpstreamError("CAD editor export is too large")
            data = resolved.read_bytes()
        except FileNotFoundError as exc:
            raise CadEditorUpstreamError("CAD editor did not write the exported artifact") from exc
        except OSError as exc:
            raise CadEditorUpstreamError("CAD editor export could not be read") from exc
        digest = hashlib.sha256(data).hexdigest()
        return {
            "schema": CAD_EDITOR_SCHEMA,
            "sessionId": session.session_id,
            "format": format,
            "name": resolved.name,
            "bytes": len(data),
            "sha256": digest,
            "sourceArtifactSha256": session.artifact_sha256,
            "changed": digest != session.artifact_sha256,
        }

    def close_session(
        self,
        *,
        tenant_id: uuid.UUID,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        session_id: str,
    ) -> dict[str, Any]:
        self._require_enabled()
        session = self._require_session(
            tenant_id=tenant_id,
            project_id=project_id,
            user_id=user_id,
            session_id=session_id,
        )
        try:
            self._call_json("POST", "new", {})
        except CadEditorError:
            pass
        self._sessions.pop(session.session_id, None)
        try:
            session.staged_path.unlink(missing_ok=True)
        except OSError:
            pass
        return {
            "schema": CAD_EDITOR_SCHEMA,
            "sessionId": session.session_id,
            "closed": True,
        }
