"""Typed CAD request contract for deterministic CadQuery generation.

The contract is intentionally small and fail-closed. A request names one
approved template and supplies every parameter explicitly in metres. Unknown
fields, non-finite values, and invalid parameter relationships are rejected
before a CAD kernel is called.
"""
from __future__ import annotations

import math
import re
from typing import Any

from .cam_advanced import (
    ADVANCED_PROCESSES,
    validate_machine_profile,
    validate_process_machine,
    validate_process_parameters,
)

CAD_REQUEST_SCHEMA_ID = "aeroforge.cad-request.v1"
CAM_MATERIALS = ("aluminum_6061", "mild_steel_1018", "brass_360")
CAD_TEMPLATES = (
    "wedge-2d",
    "mounting-bracket-3d",
    "flange-3d",
    "general-3d",
    "step-import-3d",
    "assembly-3d",
)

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
        "parameters": {
            "type": "object",
            "description": (
                "Template-specific parameters in metres. general-3d features include "
                "box, cylinder, sphere, cone, torus, extrude, revolve, sweep, loft, "
                "hole, fillet, chamfer, shell, mirror, patterns, boolean, and transforms. "
                "assembly-3d components may include optional deterministic mates "
                "(coincident or distance) alongside components and optional name."
            ),
        },
        "cam": {
            "type": "object",
            "additionalProperties": False,
            "description": "Optional per-job CAM overrides in millimetres, millimetres per minute, and rpm.",
            "properties": {
                "stock_thickness_mm": {"type": "number", "minimum": 1.0, "maximum": 250.0},
                "tool_diameter_mm": {"type": "number", "minimum": 0.5, "maximum": 20.0},
                "feed_mm_min": {"type": "number", "minimum": 10.0, "maximum": 5000.0},
                "plunge_mm_min": {"type": "number", "minimum": 5.0, "maximum": 2000.0},
                "spindle_rpm": {"type": "number", "minimum": 1000, "maximum": 30000},
                "material": {"type": "string", "enum": list(CAM_MATERIALS)},
                "tabs": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "count": {"type": "integer", "minimum": 2, "maximum": 8},
                        "width_mm": {"type": "number", "minimum": 1.0, "maximum": 50.0},
                        "height_mm": {"type": "number", "minimum": 0.1, "maximum": 50.0},
                    },
                },
            },
        },
        "drawing": {
            "type": "object",
            "additionalProperties": False,
            "description": "Optional engineering drawing title block and sheet settings for jobs that generate a drawing sheet, including wedge-2d.",
            "properties": {
                "title": {"type": "string", "minLength": 1, "maxLength": 80},
                "drawing_number": {"type": "string", "minLength": 1, "maxLength": 32},
                "revision": {"type": "string", "minLength": 1, "maxLength": 8},
                "material": {"type": "string", "minLength": 1, "maxLength": 40},
                "project": {"type": "string", "minLength": 1, "maxLength": 40},
                "approved_by": {"type": "string", "minLength": 1, "maxLength": 40},
                "notes": {"type": "string", "minLength": 1, "maxLength": 80},
                "sheet_size": {"type": "string", "enum": ["A0", "A1", "A2", "A3", "A4"]},
            },
        },
    },
}

_TOP_LEVEL_KEYS = {"schema", "template", "parameters", "units", "cam", "drawing"}
_DRAWING_KEYS = {
    "title",
    "drawing_number",
    "revision",
    "material",
    "project",
    "approved_by",
    "notes",
    "sheet_size",
}
_DRAWING_TEXT_RULES = {
    "title": (80, None),
    "drawing_number": (32, r"[A-Za-z0-9][A-Za-z0-9._/-]*"),
    "revision": (8, r"[A-Za-z0-9]+"),
    "material": (40, None),
    "project": (40, None),
    "approved_by": (40, None),
    "notes": (80, None),
}
_SHEET_SIZES = ("A0", "A1", "A2", "A3", "A4")
_CAM_KEYS = {
    "stock_thickness_mm",
    "tool_diameter_mm",
    "feed_mm_min",
    "plunge_mm_min",
    "spindle_rpm",
    "material",
    "tabs",
    "process",
    "process_parameters",
    "machine",
}
_GENERAL_TEMPLATES = {"general-3d", "step-import-3d", "assembly-3d"}
_ADVANCED_CAM_PROCESSES = set(ADVANCED_PROCESSES)
_MILLING_CAM_KEYS = {
    "stock_thickness_mm",
    "tool_diameter_mm",
    "feed_mm_min",
    "plunge_mm_min",
    "spindle_rpm",
    "material",
    "tabs",
}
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
    "flange-3d": {
        "outer_diameter_m",
        "thickness_m",
        "bore_diameter_m",
        "bolt_circle_diameter_m",
        "bolt_hole_diameter_m",
        "bolt_hole_count",
    },
    "general-3d": {"features"},
    "step-import-3d": {"step_base64"},
    "assembly-3d": {"components"},
}
_OPTIONAL_PARAMETERS = {
    "step-import-3d": {"name"},
    "assembly-3d": {"name", "mates"},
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


def _whole_number(
    params: dict[str, Any],
    name: str,
    *,
    low: int,
    high: int,
) -> int:
    value = params[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a whole number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    if not number.is_integer():
        raise ValueError(f"{name} must be a whole number")
    whole = int(number)
    if not low <= whole <= high:
        raise ValueError(f"{name} is outside the allowed range [{low}, {high}]")
    return whole


def validate_drawing_config(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError("drawing must be a JSON object")
    extra = set(raw) - _DRAWING_KEYS
    if extra:
        raise ValueError(f"unexpected drawing fields: {', '.join(sorted(extra))}")
    normalized: dict[str, str] = {}
    for key in (
        "title",
        "drawing_number",
        "revision",
        "material",
        "project",
        "approved_by",
        "notes",
    ):
        if key not in raw:
            continue
        value = raw[key]
        if not isinstance(value, str):
            raise ValueError(f"drawing.{key} must be a string")
        if not value:
            raise ValueError(f"drawing.{key} must not be empty")
        if value != value.strip():
            raise ValueError(f"drawing.{key} must not have leading or trailing whitespace")
        if any(ord(char) < 32 or ord(char) > 126 for char in value):
            raise ValueError(f"drawing.{key} must contain printable ASCII characters only")
        max_length, pattern = _DRAWING_TEXT_RULES[key]
        if len(value) > max_length:
            raise ValueError(f"drawing.{key} must be at most {max_length} characters")
        if pattern is not None and (not re.fullmatch(pattern, value) or ".." in value):
            raise ValueError(f"drawing.{key} contains unsupported characters")
        normalized[key] = value
    if "sheet_size" in raw:
        sheet_size = raw["sheet_size"]
        if not isinstance(sheet_size, str):
            raise ValueError("drawing.sheet_size must be a string")
        if sheet_size not in _SHEET_SIZES:
            raise ValueError(
                "drawing.sheet_size must be A0, A1, A2, A3, or A4"
            )
        normalized["sheet_size"] = sheet_size
    return normalized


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
    normalized_drawing: dict[str, str] | None = None
    if "drawing" in request:
        normalized_drawing = validate_drawing_config(request["drawing"])
    units = request.get("units", "m")
    if units != "m":
        raise ValueError("units must be 'm'")
    template = request["template"]
    if not isinstance(template, str) or template not in CAD_TEMPLATES:
        raise ValueError(f"unknown CAD template: {template!r}")
    if template in _GENERAL_TEMPLATES and "cam" not in request:
        raise ValueError(
            f"{template} requires explicit cam.process, cam.process_parameters, and cam.machine"
        )
    params = request["parameters"]
    if not isinstance(params, dict):
        raise ValueError("parameters must be a JSON object")
    expected = _EXPECTED_PARAMETERS[template]
    allowed = expected | _OPTIONAL_PARAMETERS.get(template, set())
    actual = set(params)
    if not expected <= actual or not actual <= allowed:
        missing = sorted(expected - actual)
        extra = sorted(actual - allowed)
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
    elif template == "mounting-bracket-3d":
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
    elif template == "flange-3d":
        outer_diameter = _number(params, "outer_diameter_m", low=0.02, high=1.0)
        thickness = _number(params, "thickness_m", low=0.002, high=0.2)
        bore_diameter = _number(params, "bore_diameter_m", low=0.002, high=0.5)
        bolt_circle_diameter = _number(
            params, "bolt_circle_diameter_m", low=0.005, high=0.95
        )
        bolt_hole_diameter = _number(
            params, "bolt_hole_diameter_m", low=0.001, high=0.1
        )
        bolt_hole_count = _whole_number(params, "bolt_hole_count", low=3, high=12)
        if not bore_diameter < bolt_circle_diameter < outer_diameter:
            raise ValueError(
                "flange diameters must satisfy bore < bolt circle < outer diameter"
            )
        outer_radius = outer_diameter / 2.0
        bore_radius = bore_diameter / 2.0
        bolt_circle_radius = bolt_circle_diameter / 2.0
        bolt_hole_radius = bolt_hole_diameter / 2.0
        minimum_web = 0.0005
        if bolt_circle_radius - bolt_hole_radius - bore_radius < minimum_web - 1e-12:
            raise ValueError("flange web between bore and bolt holes must be at least 0.5 mm")
        if outer_radius - (bolt_circle_radius + bolt_hole_radius) < minimum_web - 1e-12:
            raise ValueError("flange edge margin outside bolt holes must be at least 0.5 mm")
        chord = 2.0 * bolt_circle_radius * math.sin(math.pi / bolt_hole_count)
        if chord - 2.0 * bolt_hole_radius < minimum_web - 1e-12:
            raise ValueError(
                "flange bolt holes must have at least 0.5 mm between adjacent holes"
            )
        normalized = {
            "outer_diameter_m": outer_diameter,
            "thickness_m": thickness,
            "bore_diameter_m": bore_diameter,
            "bolt_circle_diameter_m": bolt_circle_diameter,
            "bolt_hole_diameter_m": bolt_hole_diameter,
            "bolt_hole_count": bolt_hole_count,
        }
    else:
        from .general_cad import normalize_general_parameters

        normalized = normalize_general_parameters(template, params)

    normalized_cam: dict[str, Any] | None = None
    if "cam" in request:
        raw_cam = request["cam"]
        if not isinstance(raw_cam, dict):
            raise ValueError("cam must be a JSON object")
        extra_cam = set(raw_cam) - _CAM_KEYS
        if extra_cam:
            raise ValueError(f"unexpected CAM setting fields: {', '.join(sorted(extra_cam))}")
        normalized_cam = {}
        if template in _GENERAL_TEMPLATES:
            process = raw_cam.get("process")
            if not isinstance(process, str) or process not in _ADVANCED_CAM_PROCESSES:
                raise ValueError(
                    "general CAD templates require cam.process to be one of: "
                    + ", ".join(sorted(_ADVANCED_CAM_PROCESSES))
                )
            if "process_parameters" not in raw_cam or not isinstance(
                raw_cam["process_parameters"], dict
            ):
                raise ValueError(
                    "general CAD templates require cam.process_parameters as a JSON object"
                )
            if "machine" not in raw_cam or not isinstance(raw_cam["machine"], dict):
                raise ValueError(
                    "general CAD templates require cam.machine as a JSON object"
                )
            forbidden = sorted(set(raw_cam) & _MILLING_CAM_KEYS)
            if forbidden:
                raise ValueError(
                    "advanced CAM does not accept milling override fields: "
                    + ", ".join(forbidden)
                )
            normalized_process = validate_process_parameters(
                process, raw_cam["process_parameters"]
            )
            normalized_machine = validate_machine_profile(raw_cam["machine"])
            validate_process_machine(process, normalized_process, normalized_machine)
            normalized_cam["process"] = process
            normalized_cam["process_parameters"] = normalized_process
            normalized_cam["machine"] = normalized_machine
        else:
            if "process" in raw_cam:
                process = raw_cam["process"]
                if process != "milling_2_5d":
                    raise ValueError("only milling_2_5d is supported for the fixed CAD templates")
                normalized_cam["process"] = "milling_2_5d"
            if "process_parameters" in raw_cam:
                raise ValueError(
                    "process_parameters only applies to advanced CAM processes"
                )
            if "machine" in raw_cam:
                if not isinstance(raw_cam["machine"], dict):
                    raise ValueError("machine must be a JSON object")
                normalized_cam["machine"] = validate_machine_profile(raw_cam["machine"])
            if "stock_thickness_mm" in raw_cam:
                stock_thickness_mm = _number(raw_cam, "stock_thickness_mm", low=1.0, high=250.0)
                if template in ("mounting-bracket-3d", "flange-3d"):
                    cad_thickness_mm = normalized["thickness_m"] * 1000.0
                    if abs(stock_thickness_mm - cad_thickness_mm) > 1e-6:
                        part_name = "mounting bracket" if template == "mounting-bracket-3d" else "flange"
                        raise ValueError(
                            f"stock_thickness_mm must match the {part_name} thickness_m for this CAM plan"
                        )
                normalized_cam["stock_thickness_mm"] = stock_thickness_mm
            if "tool_diameter_mm" in raw_cam:
                normalized_cam["tool_diameter_mm"] = _number(
                    raw_cam, "tool_diameter_mm", low=0.5, high=20.0
                )
            if "feed_mm_min" in raw_cam:
                normalized_cam["feed_mm_min"] = _number(
                    raw_cam, "feed_mm_min", low=10.0, high=5000.0
                )
            if "plunge_mm_min" in raw_cam:
                normalized_cam["plunge_mm_min"] = _number(
                    raw_cam, "plunge_mm_min", low=5.0, high=2000.0
                )
            if "spindle_rpm" in raw_cam:
                spindle_rpm = _number(raw_cam, "spindle_rpm", low=1000.0, high=30000.0)
                if not spindle_rpm.is_integer():
                    raise ValueError("spindle_rpm must be a whole number")
                normalized_cam["spindle_rpm"] = int(spindle_rpm)
            if "material" in raw_cam:
                material = raw_cam["material"]
                if not isinstance(material, str) or material not in CAM_MATERIALS:
                    raise ValueError(
                        "cam.material must be one of: " + ", ".join(CAM_MATERIALS)
                    )
                normalized_cam["material"] = material
            if "tabs" in raw_cam:
                raw_tabs = raw_cam["tabs"]
                if not isinstance(raw_tabs, dict):
                    raise ValueError("cam.tabs must be a JSON object")
                extra_tabs = set(raw_tabs) - {"count", "width_mm", "height_mm"}
                if extra_tabs:
                    raise ValueError(
                        "unexpected cam.tabs fields: "
                        + ", ".join(sorted(extra_tabs))
                    )
                normalized_tabs: dict[str, Any] = {}
                if "count" in raw_tabs:
                    normalized_tabs["count"] = _whole_number(
                        raw_tabs, "count", low=2, high=8
                    )
                if "width_mm" in raw_tabs:
                    normalized_tabs["width_mm"] = _number(
                        raw_tabs, "width_mm", low=1.0, high=50.0
                    )
                if "height_mm" in raw_tabs:
                    normalized_tabs["height_mm"] = _number(
                        raw_tabs, "height_mm", low=0.1, high=50.0
                    )
                normalized_cam["tabs"] = normalized_tabs

    result = {
        "schema": CAD_REQUEST_SCHEMA_ID,
        "template": template,
        "units": "m",
        "parameters": normalized,
    }
    if normalized_cam is not None:
        result["cam"] = normalized_cam
    if normalized_drawing is not None:
        result["drawing"] = normalized_drawing
    return result
