"""Server-side engine registry and request validation.

Each registered engine declares its request validator, JSON schema, solver
runner entrypoint, optional pinned image, command, resources, and static
environment. The API and durable worker accept only engine IDs present in the
registry; unknown engines fail closed. No request field can select an image,
command, executable path, environment variable, or output path.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import json
import math
import re
from typing import Any, Callable, Iterable

from .cad_contract import CAD_REQUEST_SCHEMA, validate_cad_request
from .provenance import is_immutable_image_ref

ENGINE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
ENGINE_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
RUNNER_ENTRYPOINT_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")
_ENV_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_QUANTITY_PATTERN = re.compile(r"^(?:[1-9][0-9]*|[0-9]+\.[0-9]+)(?:m|Mi|Gi)?$")
RESERVED_ENGINE_ENV = frozenset({
    "AEROFORGE_SOLVER_WORKDIR",
    "AEROFORGE_ENGINE_ID",
    "AEROFORGE_ENGINE_VERSION",
    "AEROFORGE_ENGINE_REQUEST_PATH",
    "AEROFORGE_ENGINE_TIMEOUT",
    "AEROFORGE_SU2_TIMEOUT",
})


class UnknownEngineError(ValueError):
    """Raised when a job names an engine that is not registered."""


def is_valid_engine_id(value: Any) -> bool:
    return isinstance(value, str) and bool(ENGINE_ID_PATTERN.fullmatch(value))


def _clean_text(value: Any, label: str, *, max_length: int = 256) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > max_length
        or "\x00" in value
        or "\n" in value
        or "\r" in value
    ):
        raise ValueError(f"{label} must be a non-empty single-line string")
    return value


def _validate_quantity(value: Any, label: str) -> str:
    if (
        not isinstance(value, str)
        or not _QUANTITY_PATTERN.fullmatch(value)
        or not any(character in "123456789" for character in value)
    ):
        raise ValueError(f"{label} must be a positive Kubernetes quantity")
    return value


@dataclass(frozen=True)
class EngineResources:
    cpu_request: str = "1"
    memory_request: str = "1Gi"
    cpu_limit: str = "4"
    memory_limit: str = "8Gi"

    def __post_init__(self):
        _validate_quantity(self.cpu_request, "cpu_request")
        _validate_quantity(self.memory_request, "memory_request")
        _validate_quantity(self.cpu_limit, "cpu_limit")
        _validate_quantity(self.memory_limit, "memory_limit")


@dataclass(frozen=True)
class EngineSpec:
    engine_id: str
    display_name: str
    version: str
    request_schema: dict[str, Any]
    request_validator: Callable[[Any], dict[str, Any]]
    runner_entrypoint: str
    runner_command: tuple[str, ...]
    image_ref: str | None = None
    resources: EngineResources = field(default_factory=EngineResources)
    environment: tuple[tuple[str, str], ...] = ()
    description: str = ""

    def __post_init__(self):
        if not is_valid_engine_id(self.engine_id):
            raise ValueError("engine_id must match ^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
        _clean_text(self.display_name, "display_name", max_length=128)
        if not isinstance(self.version, str) or not ENGINE_VERSION_PATTERN.fullmatch(self.version):
            raise ValueError("version must match ^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
        if not isinstance(self.request_schema, dict):
            raise ValueError("request_schema must be a JSON Schema object")
        object.__setattr__(self, "request_schema", deepcopy(self.request_schema))
        if not callable(self.request_validator):
            raise ValueError("request_validator must be callable")
        if not isinstance(self.runner_entrypoint, str) or not RUNNER_ENTRYPOINT_PATTERN.fullmatch(self.runner_entrypoint):
            raise ValueError("runner_entrypoint must be 'module.path:function'")
        if not isinstance(self.runner_command, tuple) or not self.runner_command:
            raise ValueError("runner_command must be a non-empty tuple")
        for argument in self.runner_command:
            _clean_text(argument, "runner_command argument", max_length=512)
        if self.image_ref is not None and not is_immutable_image_ref(self.image_ref):
            raise ValueError("image_ref must be an immutable repository@sha256 digest reference")
        if not isinstance(self.resources, EngineResources):
            raise ValueError("resources must be an EngineResources instance")
        if not isinstance(self.environment, tuple):
            raise ValueError("environment must be a tuple of name/value pairs")
        seen: set[str] = set()
        for pair in self.environment:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ValueError("environment entries must be (name, value) pairs")
            name, value = pair
            if not isinstance(name, str) or not _ENV_NAME_PATTERN.fullmatch(name):
                raise ValueError("environment variable name is invalid")
            if name in RESERVED_ENGINE_ENV:
                raise ValueError(f"engine environment must not override reserved variable {name}")
            if name in seen:
                raise ValueError(f"duplicate environment variable {name}")
            _clean_text(value, f"environment variable {name}", max_length=4096)
            seen.add(name)
        if not isinstance(self.description, str) or len(self.description) > 1024:
            raise ValueError("description must be a string of at most 1024 characters")

    def validate_request(self, request: Any) -> dict[str, Any]:
        if not isinstance(request, dict):
            raise ValueError("job request must be a JSON object")
        try:
            clean = self.request_validator(deepcopy(request))
        except ValueError:
            raise
        except (TypeError, KeyError) as exc:
            raise ValueError("job request is invalid") from exc
        if not isinstance(clean, dict):
            raise ValueError("engine request validator must return a JSON object")
        try:
            encoded = json.dumps(clean, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise ValueError("engine request must be finite JSON") from exc
        if len(encoded.encode("utf-8")) > 1_048_576:
            raise ValueError("job request exceeds 1 MiB")
        return deepcopy(clean)


class EngineRegistry:
    """Immutable registry of server-approved engines."""

    def __init__(self, engines: Iterable[EngineSpec] = ()):
        mapping: dict[str, EngineSpec] = {}
        for spec in engines:
            if not isinstance(spec, EngineSpec):
                raise TypeError("registry entries must be EngineSpec instances")
            if spec.engine_id in mapping:
                raise ValueError(f"duplicate engine id {spec.engine_id}")
            mapping[spec.engine_id] = spec
        self._engines = mapping

    def get(self, engine_id: Any) -> EngineSpec | None:
        if not isinstance(engine_id, str):
            return None
        return self._engines.get(engine_id)

    def require(self, engine_id: Any) -> EngineSpec:
        spec = self.get(engine_id)
        if spec is None:
            raise UnknownEngineError("engine is not registered")
        return spec

    def list_ids(self) -> tuple[str, ...]:
        return tuple(self._engines)

    def __contains__(self, engine_id: object) -> bool:
        return self.get(engine_id) is not None

    def __len__(self) -> int:
        return len(self._engines)


WEDGE_REQUEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "mach", "theta_deg", "target_mesh_size_m"],
    "properties": {
        "kind": {"type": "string", "const": "wedge"},
        "mach": {"type": "number", "exclusiveMinimum": 1, "maximum": 10},
        "theta_deg": {"type": "number", "exclusiveMinimum": 0, "maximum": 20},
        "target_mesh_size_m": {"type": "number", "minimum": 0.005, "maximum": 0.25},
    },
}


def validate_wedge_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("job request must be a JSON object")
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


WEDGE_ENGINE_SPEC = EngineSpec(
    engine_id="su2-wedge",
    display_name="SU2 wedge verification",
    version="1",
    request_schema=WEDGE_REQUEST_SCHEMA,
    request_validator=validate_wedge_request,
    runner_entrypoint="aeroforge_integration.solver_runner:run_wedge_engine",
    runner_command=("python", "-m", "aeroforge_integration.solver_runner"),
    image_ref=None,
    description="Offline CAD/Gmsh/SU2 wedge pipeline with bundle evidence.",
)
CAD_ENGINE_SPEC = EngineSpec(
    engine_id="cad-parametric",
    display_name="Parametric CAD generation",
    version="1",
    request_schema=CAD_REQUEST_SCHEMA,
    request_validator=validate_cad_request,
    runner_entrypoint="aeroforge_integration.cad_runner:run_cad_engine",
    runner_command=("python", "-m", "aeroforge_integration.solver_runner"),
    image_ref=None,
    description="Deterministic CadQuery/OpenCASCADE CAD generation with STEP re-import QA, stable face tags, and tagged exports.",
)
DEFAULT_ENGINE_REGISTRY = EngineRegistry((WEDGE_ENGINE_SPEC, CAD_ENGINE_SPEC))
