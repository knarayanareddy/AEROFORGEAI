"""Typed CAD request contract for deterministic CadQuery generation.

The contract is intentionally small and fail-closed. A request names one
approved template and supplies every parameter explicitly in metres. Unknown
fields, non-finite values, and invalid parameter relationships are rejected
before a CAD kernel is called.
"""
from __future__ import annotations

import math
from typing import Any

CAD_REQUEST_SCHEMA_ID = "aeroforge.cad-request.v1"
CAD_TEMPLATES = ("wedge-2d", "mounting-bracket-3d")

# JSON-schema-like description used by API metadata and documentation. The
# executable validator below is authoritative for ranges and cross-parameter
# rules because JSON Schema cannot express all of them.
CAD_REQUEST_SCHEMA: dict[str, Any] = {
    "$id": CAD_REQUEST_SCHEMA_ID,
    "type": "object",
    "additionalProperties": False,
    "required": ["template", "parameters"],
    "properties": {
        "schema": {"type": "string", "const": CAD_REQUEST_SCHEMA_ID},
        "template": {"type": "string", "enum": list(CAD_TEMPLATES)},
        "units": {"type": "string", "const": "m"},
        "parameters": {"type": "object"},
    },
}

_TOP_LEVEL_KEYS = {"schema", "template", "parameters", "units"}
_EXPECTED_PARAMETERS = {
    "wedge-2d": {"theta_deg"},
    "mounting-bracket-3d": {
        "length_m",
        "width_m",
        "thickness_m",
        "hole_diameter_m",
        "hole_inset_m",
        "corner_radius_m",
    },
}


def _number(
    params: dict[str, Any],
    name: str,
    *,
    low: float,
    high: float,
    low_inclusive: bool = True,
    high_inclusive: bool = True,
) -> float:
    value = params[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    low_ok = number >= low if low_inclusive else number > low
    high_ok = number <= high if high_inclusive else number < high
    if not (low_ok and high_ok):
        left = "[" if low_inclusive else "("
        right = "]" if high_inclusive else ")"
        raise ValueError(f"{name} is outside the allowed range {left}{low}, {high}{right}")
    return number


def validate_cad_request(request: Any) -> dict[str, Any]:
    """Validate and normalise a typed CAD request.

    Returns a new dict containing schema, template, units, and float-valued
    parameters. Raises ValueError with a specific reason on any invalid input.
    """
    if not isinstance(request, dict):
        raise ValueError("CAD request must be a JSON object")
    extra_top = set(request) - _TOP_LEVEL_KEYS
    if extra_top:
        raise ValueError(f"unexpected CAD request fields: {', '.join(sorted(extra_top))}")
    for required in ("template", "parameters"):
        if required not in request:
            raise ValueError(f"CAD request is missing required field: {required}")
    if "schema" in request and request["schema"] != CAD_REQUEST_SCHEMA_ID:
        raise ValueError(f"schema must be {CAD_REQUEST_SCHEMA_ID!r}")
    units = request.get("units", "m")
    if units != "m":
        raise ValueError("units must be 'm'")
    template = request["template"]
    if not isinstance(template, str) or template not in CAD_TEMPLATES:
        raise ValueError(f"unknown CAD template: {template!r}")
    params = request["parameters"]
    if not isinstance(params, dict):
        raise ValueError("parameters must be a JSON object")
    expected = _EXPECTED_PARAMETERS[template]
    actual = set(params)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise ValueError(
            f"parameter fields do not match the {template} contract"
            + (f"; missing={missing}" if missing else "")
            + (f"; extra={extra}" if extra else "")
        )

    if template == "wedge-2d":
        theta = _number(
            params,
            "theta_deg",
            low=0.0,
            high=25.0,
            low_inclusive=False,
            high_inclusive=False,
        )
        normalized = {"theta_deg": theta}
    else:
        length = _number(params, "length_m", low=0.02, high=2.0)
        width = _number(params, "width_m", low=0.02, high=2.0)
        thickness = _number(params, "thickness_m", low=0.002, high=0.2)
        shortest = min(length, width)
        corner_radius = _number(params, "corner_radius_m", low=0.0, high=shortest / 4.0)
        hole_diameter = _number(params, "hole_diameter_m", low=0.001, high=shortest / 4.0)
        hole_inset = _number(params, "hole_inset_m", low=0.0, high=shortest / 2.0)
        hole_radius = hole_diameter / 2.0
        lower = corner_radius + hole_radius + 0.0001
        upper = shortest / 2.0 - hole_radius - 0.0001
        if not lower <= hole_inset <= upper:
            raise ValueError(
                "hole_inset_m is outside the allowed range derived from the corner radius and hole diameter "
                f"[{lower:.6g}, {upper:.6g}]"
            )
        normalized = {
            "length_m": length,
            "width_m": width,
            "thickness_m": thickness,
            "hole_diameter_m": hole_diameter,
            "hole_inset_m": hole_inset,
            "corner_radius_m": corner_radius,
        }

    return {
        "schema": CAD_REQUEST_SCHEMA_ID,
        "template": template,
        "units": "m",
        "parameters": normalized,
    }
