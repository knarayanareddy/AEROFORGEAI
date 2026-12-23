"""Original deterministic advanced CAM planning and machine-limit validation.

This module is independent of OpenCADStudio and of any external CAM service.
It produces deterministic starting plans and G-code for four advanced
processes:

* ``turning`` — two-axis lathe profile turning (X diameter, Z long axis).
* ``surface_3d`` — three-axis heightfield surface finishing with bilinear
  sampling.
* ``indexed_4_axis`` — indexed four-axis drilling at A-axis positions.
* ``indexed_5_axis`` — indexed five-axis drilling with A- and C-axis positions
  (not simultaneous five-axis contouring).

It also validates a declarative machine profile and checks rendered G-code
against the declared travel, rotary, feed, spindle, axis, and tool-change
limits. It does not execute G-code, simulate collisions, certify a machine, or
claim physical validation. All generated output is a deterministic starting
plan; an operator must review it before machining.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

CAM_PLAN_SCHEMA = "aeroforge.cam-plan.v1"
GEOMETRY_SCHEMA = "aeroforge.geometry.v2"
CAM_PROVENANCE = "DETERMINISTIC_CAM_GENERATED"
CAM_GENERATOR = {"name": "aeroforge-cam", "version": "1"}

ADVANCED_PROCESSES = (
    "surface_3d",
    "turning",
    "indexed_4_axis",
    "indexed_5_axis",
)
PROCESS_LABELS = {
    "surface_3d": "cnc_milling_3d_surface",
    "turning": "cnc_turning_2_axis",
    "indexed_4_axis": "cnc_milling_4_axis_indexed",
    "indexed_5_axis": "cnc_milling_5_axis_indexed",
}

_SAFE_STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SAFE_TEMPLATE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_MACHINE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")

_MAX_LINEAR_MM = 1_000_000.0
_MAX_FEED = 1_000_000.0
_MAX_SPINDLE_RPM = 1_000_000.0
_MAX_ROTARY_DEG = 360_000.0
_MAX_SURFACE_GRID = 200
_MAX_SURFACE_SAMPLES = 50_000
_MAX_TURNING_POINTS = 200
_MAX_HOLES = 200

_TOKEN_RE = re.compile(
    r"([A-Za-z])([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
)
_COMMENT_RE = re.compile(r"\([^()]*\)")
_ALLOWED_G_CODES = {0, 1, 17, 18, 19, 21, 40, 49, 54, 80, 90, 94, 95}
_ALLOWED_M_CODES = {3, 5, 6, 30}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _number(
    value: Any,
    label: str,
    *,
    low: float | None = None,
    high: float | None = None,
    low_inclusive: bool = True,
    high_inclusive: bool = True,
) -> float:
    if not _is_number(value):
        raise ValueError(f"{label} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number")
    if low is not None:
        ok = number >= low if low_inclusive else number > low
        if not ok:
            bound = ">=" if low_inclusive else ">"
            raise ValueError(f"{label} must be {bound} {low:g}")
    if high is not None:
        ok = number <= high if high_inclusive else number < high
        if not ok:
            bound = "<=" if high_inclusive else "<"
            raise ValueError(f"{label} must be {bound} {high:g}")
    return number


def _positive(value: Any, label: str, *, maximum: float = _MAX_LINEAR_MM) -> float:
    return _number(value, label, low=0.0, high=maximum, low_inclusive=False)


def _check_keys(
    mapping: Any,
    label: str,
    *,
    required: tuple[str, ...],
    optional: tuple[str, ...] = (),
) -> dict[str, Any]:
    if not isinstance(mapping, dict):
        raise ValueError(f"{label} must be a JSON object")
    allowed = set(required) | set(optional)
    unknown = set(mapping) - allowed
    if unknown:
        raise ValueError(f"{label} has unexpected fields: {', '.join(sorted(unknown))}")
    missing = [key for key in required if key not in mapping]
    if missing:
        raise ValueError(f"{label} is missing required fields: {', '.join(missing)}")
    return mapping


def _clean(value: float, digits: int = 6) -> float:
    number = round(float(value), digits)
    return 0.0 if abs(number) < 10 ** (-digits) else number


def _format(value: float) -> str:
    return f"{_clean(value, 3):.3f}"


def _all_finite(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(float(value))
    if isinstance(value, dict):
        return all(_all_finite(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return all(_all_finite(item) for item in value)
    return True


def validate_machine_profile(profile: Any) -> dict[str, Any]:
    """Validate a declarative machine profile and return a normalized copy.

    Travel limits are symmetric magnitudes around the declared work zero:
    every absolute coordinate must be less than or equal to the configured
    travel limit for its axis. The A-axis and C-axis limits are absolute
    angular limits.
    """
    _check_keys(
        profile,
        "machine profile",
        required=(
            "name",
            "axes",
            "max_travel_mm",
            "max_feed_mm_min",
            "max_spindle_rpm",
            "supports_tool_change",
        ),
        optional=("max_a_deg", "max_c_deg"),
    )
    name = profile["name"]
    if (
        not isinstance(name, str)
        or not _MACHINE_NAME.fullmatch(name)
        or ".." in name
    ):
        raise ValueError(
            "machine profile name must be 1 to 64 safe characters (letters, digits, space, dot, underscore, hyphen)"
        )
    raw_axes = profile["axes"]
    if isinstance(raw_axes, bool) or not _is_number(raw_axes):
        raise ValueError("machine axes must be a whole number between 3 and 5")
    axes_value = float(raw_axes)
    if not math.isfinite(axes_value) or not axes_value.is_integer():
        raise ValueError("machine axes must be a whole number between 3 and 5")
    axes = int(axes_value)
    if not 3 <= axes <= 5:
        raise ValueError("machine axes must be a whole number between 3 and 5")
    travel = _check_keys(
        profile["max_travel_mm"],
        "max_travel_mm",
        required=("x", "y", "z"),
    )
    normalized_travel = {
        axis: _positive(
            travel[axis],
            f"max_travel_mm.{axis}",
            maximum=_MAX_LINEAR_MM,
        )
        for axis in ("x", "y", "z")
    }
    max_a_deg: float | None = None
    if "max_a_deg" in profile and profile["max_a_deg"] is not None:
        max_a_deg = _positive(
            profile["max_a_deg"],
            "max_a_deg",
            maximum=_MAX_ROTARY_DEG,
        )
    max_c_deg: float | None = None
    if "max_c_deg" in profile and profile["max_c_deg"] is not None:
        max_c_deg = _positive(
            profile["max_c_deg"],
            "max_c_deg",
            maximum=_MAX_ROTARY_DEG,
        )
    max_feed = _positive(profile["max_feed_mm_min"], "max_feed_mm_min", maximum=_MAX_FEED)
    max_spindle = _positive(
        profile["max_spindle_rpm"], "max_spindle_rpm", maximum=_MAX_SPINDLE_RPM
    )
    supports_tool_change = profile["supports_tool_change"]
    if not isinstance(supports_tool_change, bool):
        raise ValueError("supports_tool_change must be true or false")
    return {
        "name": name,
        "axes": axes,
        "max_travel_mm": normalized_travel,
        "max_a_deg": max_a_deg,
        "max_c_deg": max_c_deg,
        "max_feed_mm_min": max_feed,
        "max_spindle_rpm": max_spindle,
        "supports_tool_change": supports_tool_change,
    }


def _default_machine(process: str) -> dict[str, Any]:
    axes = 3
    if process == "indexed_4_axis":
        axes = 4
    elif process == "indexed_5_axis":
        axes = 5
    profile: dict[str, Any] = {
        "name": "advanced-default",
        "axes": axes,
        "max_travel_mm": {
            "x": _MAX_LINEAR_MM,
            "y": _MAX_LINEAR_MM,
            "z": _MAX_LINEAR_MM,
        },
        "max_feed_mm_min": 5000.0,
        "max_spindle_rpm": 30000.0,
        "supports_tool_change": False,
    }
    if process == "indexed_4_axis":
        profile["max_a_deg"] = 360.0
    elif process == "indexed_5_axis":
        profile["max_a_deg"] = 180.0
        profile["max_c_deg"] = 360.0
    return validate_machine_profile(profile)


def _strip_line(line: str) -> str:
    previous = None
    stripped = line
    while previous != stripped:
        previous = stripped
        stripped = _COMMENT_RE.sub("", stripped)
    stripped = stripped.split(";", 1)[0]
    return stripped.strip().upper()


def validate_gcode_against_machine(gcode: Any, machine: Any) -> dict[str, Any]:
    """Check rendered G-code text against a validated machine profile.

    This is a textual safety screen only. It parses absolute coordinates,
    feed, spindle, tool-change tokens, and the required program markers. It
    never executes G-code.
    """
    normalized = validate_machine_profile(machine)
    if not isinstance(gcode, str):
        raise ValueError("G-code must be a string")
    if len(gcode) > 5_000_000:
        raise ValueError("G-code exceeds the 5,000,000 character validation limit")
    violations: list[str] = []
    normalized_lines: list[tuple[int, str]] = []
    for line_number, raw_line in enumerate(gcode.splitlines(), start=1):
        if len(raw_line) > 2000:
            violations.append(f"line {line_number}: line exceeds 2000 characters")
            continue
        stripped = _strip_line(raw_line)
        if stripped:
            normalized_lines.append((line_number, stripped))
    if len(normalized_lines) > 200_000:
        raise ValueError("G-code exceeds the 200,000 line validation limit")
    if not normalized_lines:
        violations.append("G-code is empty")
        return {
            "passed": False,
            "violations": violations,
            "checked_lines": 0,
            "machine": normalized,
        }

    checked_lines = 0
    saw_g21 = False
    saw_g90 = False
    saw_m30 = False
    if normalized_lines[0][1] != "%":
        violations.append("missing leading % program marker")
    if normalized_lines[-1][1] != "%":
        violations.append("missing trailing % program marker")

    last_line_index = len(normalized_lines) - 1
    for line_index, (line_number, text) in enumerate(normalized_lines):
        checked_lines += 1
        if text == "%":
            if line_index not in (0, last_line_index):
                violations.append(
                    f"line {line_number}: unexpected % program marker in program body"
                )
            continue
        tokens: list[tuple[str, float]] = []
        position = 0
        malformed = False
        for match in _TOKEN_RE.finditer(text):
            gap = text[position : match.start()]
            if gap.strip():
                violations.append(
                    f"line {line_number}: unsupported or malformed token text {gap.strip()!r}"
                )
                malformed = True
            letter = match.group(1).upper()
            raw_value = match.group(2)
            try:
                value = float(raw_value)
            except ValueError:
                violations.append(
                    f"line {line_number}: invalid numeric token {letter}{raw_value}"
                )
                malformed = True
                position = match.end()
                continue
            if not math.isfinite(value):
                violations.append(
                    f"line {line_number}: non-finite value for {letter}"
                )
                malformed = True
            tokens.append((letter, value))
            position = match.end()
        trailing = text[position:]
        if trailing.strip():
            violations.append(
                f"line {line_number}: unsupported or malformed token text {trailing.strip()!r}"
            )
            malformed = True
        if malformed:
            continue
        if not tokens:
            violations.append(f"line {line_number}: no G-code tokens")
            continue

        line_axes: dict[str, float] = {}
        for letter, value in tokens:
            if letter == "G":
                if not value.is_integer():
                    violations.append(f"line {line_number}: G code must be a whole number")
                    continue
                code = int(value)
                if code not in _ALLOWED_G_CODES:
                    violations.append(f"line {line_number}: unsupported G{code}")
                if code == 21:
                    saw_g21 = True
                if code == 90:
                    saw_g90 = True
                if code == 91:
                    violations.append(
                        f"line {line_number}: incremental mode G91 is not supported"
                    )
            elif letter == "M":
                if not value.is_integer():
                    violations.append(f"line {line_number}: M code must be a whole number")
                    continue
                code = int(value)
                if code not in _ALLOWED_M_CODES:
                    violations.append(f"line {line_number}: unsupported M{code}")
                if code == 30:
                    saw_m30 = True
                if code == 6 and not normalized["supports_tool_change"]:
                    violations.append(
                        f"line {line_number}: M6 tool change is not supported by machine {normalized['name']!r}"
                    )
            elif letter == "N":
                if not value.is_integer() or value < 0:
                    violations.append(
                        f"line {line_number}: line number N must be a non-negative whole number"
                    )
            elif letter in ("X", "Y", "Z"):
                if letter in line_axes:
                    violations.append(
                        f"line {line_number}: duplicate {letter} coordinate on one line"
                    )
                line_axes[letter] = value
                limit = normalized["max_travel_mm"][letter.lower()]
                if abs(value) > limit:
                    violations.append(
                        f"line {line_number}: {letter}{_format(value)} exceeds travel limit +/-{_format(limit)} mm"
                    )
            elif letter in ("A", "C"):
                if letter in line_axes:
                    violations.append(
                        f"line {line_number}: duplicate {letter} coordinate on one line"
                    )
                line_axes[letter] = value
                required_axes = 4 if letter == "A" else 5
                limit_key = "max_a_deg" if letter == "A" else "max_c_deg"
                if normalized["axes"] < required_axes:
                    violations.append(
                        f"line {line_number}: {letter} axis is not available on a {normalized['axes']}-axis machine"
                    )
                elif normalized[limit_key] is None:
                    violations.append(
                        f"line {line_number}: {letter} axis is not configured with a {limit_key} rotary limit"
                    )
                elif abs(value) > normalized[limit_key]:
                    violations.append(
                        f"line {line_number}: {letter}{_format(value)} exceeds rotary limit +/-{_format(normalized[limit_key])} deg"
                    )
            elif letter == "F":
                if value <= 0.0:
                    violations.append(
                        f"line {line_number}: feed F{_format(value)} must be positive"
                    )
                if value > normalized["max_feed_mm_min"]:
                    violations.append(
                        f"line {line_number}: feed F{_format(value)} exceeds max_feed_mm_min {_format(normalized['max_feed_mm_min'])}"
                    )
            elif letter == "S":
                if value < 0.0:
                    violations.append(
                        f"line {line_number}: spindle S{_format(value)} must not be negative"
                    )
                if value > normalized["max_spindle_rpm"]:
                    violations.append(
                        f"line {line_number}: spindle S{_format(value)} exceeds max_spindle_rpm {_format(normalized['max_spindle_rpm'])}"
                    )
            elif letter == "T":
                if not value.is_integer() or value < 0:
                    violations.append(
                        f"line {line_number}: tool number T must be a non-negative whole number"
                    )
                elif value > 0 and not normalized["supports_tool_change"]:
                    violations.append(
                        f"line {line_number}: tool selection T{int(value)} requires supports_tool_change"
                    )
            else:
                violations.append(f"line {line_number}: unsupported axis or token {letter}")

    if not saw_g21:
        violations.append("missing G21 millimetre mode")
    if not saw_g90:
        violations.append("missing G90 absolute mode")
    if not saw_m30:
        violations.append("missing M30 program end")
    return {
        "passed": not violations,
        "violations": violations,
        "checked_lines": checked_lines,
        "machine": normalized,
    }


def _validate_common(
    validated: Any,
    geometry_metadata: Any,
    outdir: Any,
    stem: Any,
    process: Any,
) -> tuple[dict[str, Any], dict[str, Any], Path, str, str]:
    if not isinstance(validated, dict):
        raise ValueError("validated CAD request must be a JSON object")
    template = validated.get("template")
    if not isinstance(template, str) or not _SAFE_TEMPLATE.fullmatch(template):
        raise ValueError("validated CAD request needs a safe template name")
    if not isinstance(validated.get("parameters"), dict):
        raise ValueError("validated CAD request needs a parameters object")
    if not isinstance(geometry_metadata, dict):
        raise ValueError("geometry metadata must be a JSON object")
    if geometry_metadata.get("schema") != GEOMETRY_SCHEMA:
        raise ValueError(f"geometry metadata must use schema {GEOMETRY_SCHEMA}")
    if geometry_metadata.get("template") != template:
        raise ValueError("geometry metadata template does not match the validated request")
    if geometry_metadata.get("dimension") != 3:
        raise ValueError("advanced CAM requires 3-D geometry metadata")
    geometry_qa = geometry_metadata.get("qa")
    if not isinstance(geometry_qa, dict) or geometry_qa.get("passed") is not True:
        raise ValueError("geometry metadata requires a passed QA gate")
    if not isinstance(stem, str) or not _SAFE_STEM.fullmatch(stem):
        raise ValueError(
            "artifact stem must be 1 to 64 safe characters (letters, digits, underscore, hyphen)"
        )
    if not isinstance(process, str) or process not in ADVANCED_PROCESSES:
        raise ValueError(
            f"process must be one of: {', '.join(ADVANCED_PROCESSES)}"
        )
    if not isinstance(outdir, (str, Path)):
        raise ValueError("outdir must be a filesystem path")
    output_dir = Path(outdir)
    return validated, geometry_metadata, output_dir, stem, process


def _remove_stale(outdir: Path, stem: str) -> tuple[Path, Path]:
    gcode_path = outdir / f"{stem}.gcode"
    plan_path = outdir / "cam-plan.json"
    for path in (gcode_path, plan_path):
        if path.exists() or path.is_symlink():
            if path.is_dir() and not path.is_symlink():
                raise ValueError(f"stale output path is a directory: {path.name}")
            path.unlink()
    return gcode_path, plan_path


def _expected_bounds_mm(metadata: dict[str, Any]) -> dict[str, tuple[float, float]] | None:
    expected = metadata.get("expected_bounds_m")
    if not isinstance(expected, dict):
        return None
    result: dict[str, tuple[float, float]] = {}
    for axis in ("x", "y", "z"):
        pair = expected.get(axis)
        if (
            not isinstance(pair, (list, tuple))
            or len(pair) != 2
            or not all(_is_number(item) and math.isfinite(float(item)) for item in pair)
        ):
            return None
        low = float(pair[0]) * 1000.0
        high = float(pair[1]) * 1000.0
        if low > high:
            return None
        result[axis] = (low, high)
    return result


def _bounds_match(derived_mm: dict[str, list[float]], metadata: dict[str, Any]) -> bool:
    expected = _expected_bounds_mm(metadata)
    if expected is None:
        return False
    for axis in ("x", "y", "z"):
        exp_low, exp_high = expected[axis]
        low, high = derived_mm[axis]
        scale = max(abs(low), abs(high), abs(exp_low), abs(exp_high), 1.0)
        tolerance = max(1e-6, scale * 1e-5)
        if abs(low - exp_low) > tolerance or abs(high - exp_high) > tolerance:
            return False
    return True


def _axis_within_tolerance(
    value: float, bounds: tuple[float, float], tolerance: float
) -> bool:
    return bounds[0] - tolerance <= value <= bounds[1] + tolerance


def _drilling_path_within_bounds(
    plan: dict[str, Any], metadata: dict[str, Any]
) -> bool:
    bounds = _expected_bounds_mm(metadata)
    if bounds is None:
        return False
    thickness = bounds["z"][1] - bounds["z"][0]
    if thickness <= 0.0:
        return False
    operations = plan.get("operations")
    if not isinstance(operations, list) or not operations:
        return False
    holes = operations[0].get("holes")
    if not isinstance(holes, list) or not holes:
        return False
    depth_tolerance = max(1e-6, thickness * 1e-5)
    for hole in holes:
        if not isinstance(hole, dict):
            return False
        x_mm = float(hole["x_mm"])
        y_mm = float(hole["y_mm"])
        depth_mm = abs(float(hole["depth_mm"]))
        x_tolerance = max(
            1e-6,
            max(abs(bounds["x"][0]), abs(bounds["x"][1]), abs(x_mm), 1.0) * 1e-5,
        )
        y_tolerance = max(
            1e-6,
            max(abs(bounds["y"][0]), abs(bounds["y"][1]), abs(y_mm), 1.0) * 1e-5,
        )
        if not _axis_within_tolerance(x_mm, bounds["x"], x_tolerance):
            return False
        if not _axis_within_tolerance(y_mm, bounds["y"], y_tolerance):
            return False
        if depth_mm <= 0.0 or depth_mm > thickness + depth_tolerance:
            return False
    return True


def _surface_path_within_bounds(
    plan: dict[str, Any], metadata: dict[str, Any]
) -> bool:
    bounds = _expected_bounds_mm(metadata)
    if bounds is None:
        return False
    operations = plan.get("operations")
    if not isinstance(operations, list) or not operations:
        return False
    passes = operations[0].get("passes")
    if not isinstance(passes, list) or not passes:
        return False
    for path_pass in passes:
        points = path_pass.get("points_mm") if isinstance(path_pass, dict) else None
        if not isinstance(points, list) or not points:
            return False
        for point in points:
            if not isinstance(point, list) or len(point) != 3:
                return False
            for axis, value in zip(("x", "y", "z"), point):
                coordinate = float(value)
                scale = max(
                    abs(bounds[axis][0]),
                    abs(bounds[axis][1]),
                    abs(coordinate),
                    1.0,
                )
                if not _axis_within_tolerance(
                    coordinate, bounds[axis], max(1e-6, scale * 1e-5)
                ):
                    return False
    return True


def _geometry_matches_request(
    process: str,
    geometry_bounds_mm: dict[str, list[float]],
    metadata: dict[str, Any],
    plan: dict[str, Any],
) -> bool:
    if process in ("indexed_4_axis", "indexed_5_axis"):
        return _drilling_path_within_bounds(plan, metadata)
    return _bounds_match(geometry_bounds_mm, metadata)


def _toolpath_in_bounds(
    process: str,
    geometry_bounds_mm: dict[str, list[float]],
    metadata: dict[str, Any],
    plan: dict[str, Any],
) -> bool:
    if process == "surface_3d":
        return _surface_path_within_bounds(plan, metadata)
    if process in ("indexed_4_axis", "indexed_5_axis"):
        return _drilling_path_within_bounds(plan, metadata)
    return _bounds_match(geometry_bounds_mm, metadata)


def _normalize_turning_parameters(parameters: Any) -> dict[str, Any]:
    _check_keys(
        parameters,
        "turning parameters",
        required=("profile", "stock_diameter_mm", "feed_mm_per_rev", "spindle_rpm"),
        optional=("depth_of_cut_mm",),
    )
    raw_profile = parameters["profile"]
    if not isinstance(raw_profile, list) or not 2 <= len(raw_profile) <= _MAX_TURNING_POINTS:
        raise ValueError("turning profile must be a list of 2 to 200 points")
    profile: list[dict[str, float]] = []
    for index, point in enumerate(raw_profile):
        _check_keys(
            point,
            f"turning profile[{index}]",
            required=("z_mm", "diameter_mm"),
        )
        z_mm = _number(
            point["z_mm"], f"turning profile[{index}].z_mm", low=-_MAX_LINEAR_MM, high=_MAX_LINEAR_MM
        )
        diameter_mm = _positive(
            point["diameter_mm"], f"turning profile[{index}].diameter_mm"
        )
        profile.append({"z_mm": z_mm, "diameter_mm": diameter_mm})
    z_values = [point["z_mm"] for point in profile]
    differences = [z_values[index + 1] - z_values[index] for index in range(len(z_values) - 1)]
    if not (
        all(diff > 0.0 for diff in differences)
        or all(diff < 0.0 for diff in differences)
    ):
        raise ValueError("turning profile z_mm must be strictly monotonic")
    stock_diameter_mm = _positive(parameters["stock_diameter_mm"], "stock_diameter_mm")
    feed_mm_per_rev = _positive(
        parameters["feed_mm_per_rev"], "feed_mm_per_rev", maximum=_MAX_FEED
    )
    spindle_rpm = _positive(parameters["spindle_rpm"], "spindle_rpm", maximum=_MAX_SPINDLE_RPM)
    depth_of_cut_mm = _positive(
        parameters.get("depth_of_cut_mm", 1.0), "depth_of_cut_mm"
    )
    max_profile_diameter = max(point["diameter_mm"] for point in profile)
    if stock_diameter_mm < max_profile_diameter - 1e-12:
        raise ValueError("turning stock_diameter_mm must cover all profile diameters")
    return {
        "profile": profile,
        "stock_diameter_mm": stock_diameter_mm,
        "feed_mm_per_rev": feed_mm_per_rev,
        "spindle_rpm": spindle_rpm,
        "depth_of_cut_mm": depth_of_cut_mm,
    }


def _normalize_surface_parameters(parameters: Any) -> dict[str, Any]:
    _check_keys(
        parameters,
        "surface_3d parameters",
        required=(
            "surface",
            "tool_diameter_mm",
            "stepover_mm",
            "spindle_rpm",
            "feed_mm_min",
        ),
        optional=("safe_z_mm",),
    )
    raw_surface = _check_keys(
        parameters["surface"],
        "surface",
        required=("x_mm", "y_mm", "z_mm"),
    )
    xs = _surface_axes(raw_surface["x_mm"], "surface.x_mm")
    ys = _surface_axes(raw_surface["y_mm"], "surface.y_mm")
    raw_z = raw_surface["z_mm"]
    if not isinstance(raw_z, list) or len(raw_z) != len(ys):
        raise ValueError("surface.z_mm must have one row per y coordinate")
    zs: list[list[float]] = []
    for row_index, row in enumerate(raw_z):
        if not isinstance(row, list) or len(row) != len(xs):
            raise ValueError(
                f"surface.z_mm row {row_index} must have one value per x coordinate"
            )
        zs.append(
            [
                _number(
                    value,
                    f"surface.z_mm[{row_index}][{column_index}]",
                    low=-_MAX_LINEAR_MM,
                    high=_MAX_LINEAR_MM,
                )
                for column_index, value in enumerate(row)
            ]
        )
    tool_diameter_mm = _positive(parameters["tool_diameter_mm"], "tool_diameter_mm")
    stepover_mm = _positive(parameters["stepover_mm"], "stepover_mm")
    if stepover_mm > tool_diameter_mm + 1e-12:
        raise ValueError("surface stepover_mm must not exceed tool_diameter_mm")
    spindle_rpm = _positive(parameters["spindle_rpm"], "spindle_rpm", maximum=_MAX_SPINDLE_RPM)
    feed_mm_min = _positive(parameters["feed_mm_min"], "feed_mm_min", maximum=_MAX_FEED)
    max_z = max(max(row) for row in zs)
    min_z = min(min(row) for row in zs)
    if "safe_z_mm" in parameters:
        safe_z_mm = _positive(parameters["safe_z_mm"], "safe_z_mm")
    else:
        safe_z_mm = _clean(max(5.0, max_z + 5.0))
    if safe_z_mm <= max_z:
        raise ValueError("surface safe_z_mm must be above the highest surface z value")
    if safe_z_mm > _MAX_LINEAR_MM:
        raise ValueError("surface safe_z_mm exceeds the allowed limit")
    x_samples = _axis_positions(xs, stepover_mm)
    y_samples = _axis_positions(ys, stepover_mm)
    if len(x_samples) * len(y_samples) > _MAX_SURFACE_SAMPLES:
        raise ValueError(
            f"surface toolpath is too dense; reduce samples to at most {_MAX_SURFACE_SAMPLES}"
        )
    return {
        "surface": {"x_mm": xs, "y_mm": ys, "z_mm": zs},
        "tool_diameter_mm": tool_diameter_mm,
        "stepover_mm": stepover_mm,
        "spindle_rpm": spindle_rpm,
        "feed_mm_min": feed_mm_min,
        "safe_z_mm": safe_z_mm,
    }


def _normalize_indexed_4_parameters(parameters: Any) -> dict[str, Any]:
    _check_keys(
        parameters,
        "indexed_4_axis parameters",
        required=("holes", "spindle_rpm", "feed_mm_min", "plunge_mm_min"),
        optional=("safe_z_mm",),
    )
    raw_holes = parameters["holes"]
    if not isinstance(raw_holes, list) or not 1 <= len(raw_holes) <= _MAX_HOLES:
        raise ValueError(f"indexed_4_axis holes must be a list of 1 to {_MAX_HOLES} holes")
    holes: list[dict[str, float]] = []
    for index, hole in enumerate(raw_holes):
        _check_keys(
            hole,
            f"indexed_4_axis holes[{index}]",
            required=("angle_deg", "x_mm", "y_mm", "depth_mm"),
        )
        holes.append(
            {
                "angle_deg": _number(
                    hole["angle_deg"],
                    f"indexed_4_axis holes[{index}].angle_deg",
                    low=-_MAX_ROTARY_DEG,
                    high=_MAX_ROTARY_DEG,
                ),
                "x_mm": _number(
                    hole["x_mm"],
                    f"indexed_4_axis holes[{index}].x_mm",
                    low=-_MAX_LINEAR_MM,
                    high=_MAX_LINEAR_MM,
                ),
                "y_mm": _number(
                    hole["y_mm"],
                    f"indexed_4_axis holes[{index}].y_mm",
                    low=-_MAX_LINEAR_MM,
                    high=_MAX_LINEAR_MM,
                ),
                "depth_mm": _positive(
                    hole["depth_mm"], f"indexed_4_axis holes[{index}].depth_mm"
                ),
            }
        )
    spindle_rpm = _positive(parameters["spindle_rpm"], "spindle_rpm", maximum=_MAX_SPINDLE_RPM)
    feed_mm_min = _positive(parameters["feed_mm_min"], "feed_mm_min", maximum=_MAX_FEED)
    plunge_mm_min = _positive(parameters["plunge_mm_min"], "plunge_mm_min", maximum=_MAX_FEED)
    safe_z_mm = _positive(parameters.get("safe_z_mm", 10.0), "safe_z_mm")
    return {
        "holes": holes,
        "spindle_rpm": spindle_rpm,
        "feed_mm_min": feed_mm_min,
        "plunge_mm_min": plunge_mm_min,
        "safe_z_mm": safe_z_mm,
    }


def _normalize_indexed_5_parameters(parameters: Any) -> dict[str, Any]:
    _check_keys(
        parameters,
        "indexed_5_axis parameters",
        required=("holes", "spindle_rpm", "feed_mm_min", "plunge_mm_min"),
        optional=("safe_z_mm",),
    )
    raw_holes = parameters["holes"]
    if not isinstance(raw_holes, list) or not 1 <= len(raw_holes) <= _MAX_HOLES:
        raise ValueError(
            f"indexed_5_axis holes must be a list of 1 to {_MAX_HOLES} holes"
        )
    holes: list[dict[str, float]] = []
    for index, hole in enumerate(raw_holes):
        _check_keys(
            hole,
            f"indexed_5_axis holes[{index}]",
            required=("a_deg", "c_deg", "x_mm", "y_mm", "depth_mm"),
        )
        holes.append(
            {
                "a_deg": _number(
                    hole["a_deg"],
                    f"indexed_5_axis holes[{index}].a_deg",
                    low=-180.0,
                    high=180.0,
                ),
                "c_deg": _number(
                    hole["c_deg"],
                    f"indexed_5_axis holes[{index}].c_deg",
                    low=0.0,
                    high=360.0,
                ),
                "x_mm": _number(
                    hole["x_mm"],
                    f"indexed_5_axis holes[{index}].x_mm",
                    low=-_MAX_LINEAR_MM,
                    high=_MAX_LINEAR_MM,
                ),
                "y_mm": _number(
                    hole["y_mm"],
                    f"indexed_5_axis holes[{index}].y_mm",
                    low=-_MAX_LINEAR_MM,
                    high=_MAX_LINEAR_MM,
                ),
                "depth_mm": _positive(
                    hole["depth_mm"],
                    f"indexed_5_axis holes[{index}].depth_mm",
                ),
            }
        )
    spindle_rpm = _positive(
        parameters["spindle_rpm"], "spindle_rpm", maximum=_MAX_SPINDLE_RPM
    )
    feed_mm_min = _positive(
        parameters["feed_mm_min"], "feed_mm_min", maximum=_MAX_FEED
    )
    plunge_mm_min = _positive(
        parameters["plunge_mm_min"], "plunge_mm_min", maximum=_MAX_FEED
    )
    safe_z_mm = _positive(parameters.get("safe_z_mm", 10.0), "safe_z_mm")
    return {
        "holes": holes,
        "spindle_rpm": spindle_rpm,
        "feed_mm_min": feed_mm_min,
        "plunge_mm_min": plunge_mm_min,
        "safe_z_mm": safe_z_mm,
    }


_PROCESS_PARAMETER_NORMALIZERS = {
    "turning": _normalize_turning_parameters,
    "surface_3d": _normalize_surface_parameters,
    "indexed_4_axis": _normalize_indexed_4_parameters,
    "indexed_5_axis": _normalize_indexed_5_parameters,
}


def validate_process_parameters(process: str, parameters: Any) -> dict[str, Any]:
    normalizer = _PROCESS_PARAMETER_NORMALIZERS.get(process)
    if normalizer is None:
        raise ValueError(f"process must be one of: {', '.join(ADVANCED_PROCESSES)}")
    return normalizer(parameters)


def validate_process_machine(
    process: str, parameters: Any, machine: Any
) -> None:
    normalized_machine = validate_machine_profile(machine)
    normalized_parameters = parameters
    spindle_rpm = normalized_parameters["spindle_rpm"]
    if spindle_rpm > normalized_machine["max_spindle_rpm"]:
        raise ValueError(
            "process spindle_rpm must not exceed machine max_spindle_rpm "
            f"{normalized_machine['max_spindle_rpm']:g}"
        )
    if process in ("surface_3d", "indexed_4_axis", "indexed_5_axis"):
        if normalized_parameters["feed_mm_min"] > normalized_machine["max_feed_mm_min"]:
            raise ValueError(
                "process feed_mm_min must not exceed machine max_feed_mm_min "
                f"{normalized_machine['max_feed_mm_min']:g}"
            )
    if process in ("indexed_4_axis", "indexed_5_axis"):
        if normalized_parameters["plunge_mm_min"] > normalized_machine["max_feed_mm_min"]:
            raise ValueError(
                "process plunge_mm_min must not exceed machine max_feed_mm_min "
                f"{normalized_machine['max_feed_mm_min']:g}"
            )
    if process == "indexed_4_axis":
        if normalized_machine["axes"] < 4:
            raise ValueError(
                "indexed_4_axis requires a machine profile with at least 4 axes"
            )
        if normalized_machine["max_a_deg"] is None:
            raise ValueError("indexed_4_axis requires a machine max_a_deg rotary limit")
        max_a_deg = normalized_machine["max_a_deg"]
        for hole in normalized_parameters["holes"]:
            if abs(hole["angle_deg"]) > max_a_deg:
                raise ValueError(
                    f"indexed_4_axis hole angle exceeds machine max_a_deg {max_a_deg:g}"
                )
    if process == "indexed_5_axis":
        if normalized_machine["axes"] != 5:
            raise ValueError(
                "indexed_5_axis requires a machine profile with exactly 5 axes"
            )
        if normalized_machine["max_a_deg"] is None or normalized_machine["max_c_deg"] is None:
            raise ValueError(
                "indexed_5_axis requires machine max_a_deg and max_c_deg rotary limits"
            )
        max_a_deg = normalized_machine["max_a_deg"]
        max_c_deg = normalized_machine["max_c_deg"]
        for hole in normalized_parameters["holes"]:
            if abs(hole["a_deg"]) > max_a_deg:
                raise ValueError(
                    f"indexed_5_axis hole A angle exceeds machine max_a_deg {max_a_deg:g}"
                )
            if abs(hole["c_deg"]) > max_c_deg:
                raise ValueError(
                    f"indexed_5_axis hole C angle exceeds machine max_c_deg {max_c_deg:g}"
                )


def _path_length(points: list[list[float]], dimensions: int) -> float:
    total = 0.0
    for index in range(1, len(points)):
        previous = points[index - 1]
        current = points[index]
        total += math.sqrt(
            sum(
                (float(current[axis]) - float(previous[axis])) ** 2
                for axis in range(dimensions)
            )
        )
    return total


def _turning_plan(
    validated: dict[str, Any],
    parameters: Any,
    machine: dict[str, Any],
    stem: str,
) -> tuple[dict[str, Any], str, dict[str, list[float]]]:
    normalized = _normalize_turning_parameters(parameters)
    profile = normalized["profile"]
    stock_diameter_mm = normalized["stock_diameter_mm"]
    feed_mm_per_rev = normalized["feed_mm_per_rev"]
    spindle_rpm = normalized["spindle_rpm"]
    depth_of_cut_mm = normalized["depth_of_cut_mm"]
    z_values = [point["z_mm"] for point in profile]
    max_profile_diameter = max(point["diameter_mm"] for point in profile)
    min_z = min(z_values)
    max_z = max(z_values)
    clearance_z_mm = _clean(max(abs(min_z), abs(max_z)) + 5.0)
    safe_x_mm = _clean(stock_diameter_mm + max(5.0, depth_of_cut_mm))

    rough_diameters: list[float] = []
    current_diameter = stock_diameter_mm
    while current_diameter - depth_of_cut_mm > max_profile_diameter + 1e-9:
        current_diameter -= depth_of_cut_mm
        rough_diameters.append(_clean(current_diameter))
    if current_diameter > max_profile_diameter + 1e-9:
        rough_diameters.append(_clean(max_profile_diameter))

    passes: list[dict[str, Any]] = []
    for diameter in rough_diameters:
        passes.append(
            {
                "kind": "rough",
                "x_mm": diameter,
                "points_mm": [
                    [diameter, z_values[0]],
                    [diameter, z_values[-1]],
                ],
            }
        )
    finish_points = [
        [_clean(point["diameter_mm"]), _clean(point["z_mm"])] for point in profile
    ]
    passes.append({"kind": "finish", "points_mm": finish_points})
    cut_length = _clean(
        sum(
            _path_length(path_pass["points_mm"], 2)
            for path_pass in passes
            if path_pass["kind"] == "finish"
        )
        + sum(abs(z_values[-1] - z_values[0]) for _ in rough_diameters)
    )
    tools = [
        {
            "id": "T1",
            "number": 1,
            "type": "turning",
            "name": "turning tool",
            "insert_width_mm": _clean(depth_of_cut_mm),
            "spindle_rpm": _clean(spindle_rpm),
            "feed_mm_per_rev": _clean(feed_mm_per_rev),
        }
    ]
    operations = [
        {
            "id": "turning_profile",
            "type": "turning",
            "tool": "T1",
            "feed_mm_per_rev": _clean(feed_mm_per_rev),
            "depth_of_cut_mm": _clean(depth_of_cut_mm),
            "rough_passes": len(rough_diameters),
            "passes": passes,
            "cut_length_mm": cut_length,
        }
    ]
    lines: list[str] = [
        "%",
        f"(AEROFORGE CAM {CAM_GENERATOR['version']})",
        f"(TEMPLATE: {validated['template']})",
        f"(PROCESS: {PROCESS_LABELS['turning']})",
        "(UNITS: mm)",
        f"(PROVENANCE: {CAM_PROVENANCE})",
        "(WORK_ORIGIN: spindle axis at part end; X is diameter, Z is long axis)",
        "G21",
        "G90",
        "G18",
        "G95",
        f"S{_format(spindle_rpm)} M3",
        f"G0 X{_format(safe_x_mm)} Z{_format(clearance_z_mm)}",
        "(OP: turning_profile)",
    ]
    for index, path_pass in enumerate(passes):
        lines.append(f"(PASS {index}: {path_pass['kind']})")
        first = path_pass["points_mm"][0]
        lines.append(f"G0 X{_format(safe_x_mm)} Z{_format(clearance_z_mm)}")
        lines.append(f"G0 X{_format(first[0])} Z{_format(first[1])}")
        for point in path_pass["points_mm"][1:]:
            lines.append(
                f"G1 X{_format(point[0])} Z{_format(point[1])} F{_format(feed_mm_per_rev)}"
            )
    lines.extend(
        [
            f"G0 X{_format(safe_x_mm)} Z{_format(clearance_z_mm)}",
            "M5",
            "M30",
            "%",
        ]
    )
    gcode_text = "\n".join(lines) + "\n"

    half_max_d = _clean(max_profile_diameter / 2.0)
    geometry_bounds_mm = {
        "x": [-half_max_d, half_max_d],
        "y": [-half_max_d, half_max_d],
        "z": [_clean(min_z), _clean(max_z)],
    }
    safety = [
        "Deterministic 2-axis turning starting plan; roughing is straight turning to the maximum profile diameter before the finish profile pass.",
        "Machine validation checks only declared travel, feed, spindle, axes, and tool-change limits; it is not collision simulation or machine certification.",
        "Verify tooling, work holding, feeds, speeds, and controller dialect before machining.",
    ]
    plan: dict[str, Any] = {
        "schema": CAM_PLAN_SCHEMA,
        "provenance": CAM_PROVENANCE,
        "generator": dict(CAM_GENERATOR),
        "template": validated["template"],
        "artifact_stem": stem,
        "process": PROCESS_LABELS["turning"],
        "process_id": "turning",
        "units": {"input": "m", "gcode": "mm"},
        "coordinate_system": {
            "name": "lathe_x_diameter_z_long_axis",
            "description": "X is diameter in millimetres; Z is the long axis. G18 and G95 feed-per-revolution mode are used.",
        },
        "machine": machine,
        "settings": {
            "stock_diameter_mm": _clean(stock_diameter_mm),
            "feed_mm_per_rev": _clean(feed_mm_per_rev),
            "spindle_rpm": _clean(spindle_rpm),
            "depth_of_cut_mm": _clean(depth_of_cut_mm),
            "safe_x_mm": safe_x_mm,
            "clearance_z_mm": clearance_z_mm,
            "profile_point_count": len(profile),
        },
        "tools": tools,
        "operations": operations,
        "estimated_cut_length_mm": cut_length,
        "checks": {
            "turning_profile_valid": True,
            "profile_monotonic": True,
            "stock_covers_profile": True,
            "geometry_matches_request": True,
            "all_coordinates_finite": True,
            "machine_validation": True,
        },
        "limitations": safety,
    }
    return plan, gcode_text, geometry_bounds_mm


def _axis_positions(values: list[float], stepover: float) -> list[float]:
    span = values[-1] - values[0]
    if span <= 0.0:
        return [values[0]]
    count = max(1, math.ceil(span / stepover))
    positions = [values[0] + span * index / count for index in range(count)]
    positions.append(values[-1])
    return positions


def _bilinear(surface: dict[str, Any], x: float, y: float) -> float:
    xs: list[float] = surface["x_mm"]
    ys: list[float] = surface["y_mm"]
    zs: list[list[float]] = surface["z_mm"]
    ix = min(max(bisect.bisect_right(xs, x) - 1, 0), len(xs) - 2)
    iy = min(max(bisect.bisect_right(ys, y) - 1, 0), len(ys) - 2)
    x0, x1 = xs[ix], xs[ix + 1]
    y0, y1 = ys[iy], ys[iy + 1]
    u = 0.0 if x1 == x0 else (x - x0) / (x1 - x0)
    v = 0.0 if y1 == y0 else (y - y0) / (y1 - y0)
    z00 = zs[iy][ix]
    z10 = zs[iy][ix + 1]
    z01 = zs[iy + 1][ix]
    z11 = zs[iy + 1][ix + 1]
    return (
        z00 * (1.0 - u) * (1.0 - v)
        + z10 * u * (1.0 - v)
        + z01 * (1.0 - u) * v
        + z11 * u * v
    )


def _surface_axes(values: Any, label: str) -> list[float]:
    if not isinstance(values, list) or not 2 <= len(values) <= _MAX_SURFACE_GRID:
        raise ValueError(f"{label} must be a list of 2 to {_MAX_SURFACE_GRID} coordinates")
    result = [
        _number(value, f"{label}[{index}]", low=-_MAX_LINEAR_MM, high=_MAX_LINEAR_MM)
        for index, value in enumerate(values)
    ]
    for index in range(1, len(result)):
        if result[index] <= result[index - 1]:
            raise ValueError(f"{label} must be strictly increasing")
    return result


def _surface_plan(
    validated: dict[str, Any],
    parameters: Any,
    machine: dict[str, Any],
    stem: str,
) -> tuple[dict[str, Any], str, dict[str, list[float]]]:
    normalized = _normalize_surface_parameters(parameters)
    surface = normalized["surface"]
    xs = surface["x_mm"]
    ys = surface["y_mm"]
    zs = surface["z_mm"]
    tool_diameter_mm = normalized["tool_diameter_mm"]
    stepover_mm = normalized["stepover_mm"]
    spindle_rpm = normalized["spindle_rpm"]
    feed_mm_min = normalized["feed_mm_min"]
    safe_z_mm = normalized["safe_z_mm"]
    x_samples = _axis_positions(xs, stepover_mm)
    y_samples = _axis_positions(ys, stepover_mm)
    min_z = min(min(row) for row in zs)
    max_z = max(max(row) for row in zs)
    passes: list[dict[str, Any]] = []
    cut_length = 0.0
    for row_index, y_value in enumerate(y_samples):
        x_line = x_samples if row_index % 2 == 0 else list(reversed(x_samples))
        points = [
            [
                _clean(x_value),
                _clean(y_value),
                _clean(_bilinear(surface, x_value, y_value)),
            ]
            for x_value in x_line
        ]
        passes.append({"row": row_index, "points_mm": points})
        cut_length += _path_length(points, 3)
    cut_length = _clean(cut_length)
    tools = [
        {
            "id": "T1",
            "number": 1,
            "type": "end_mill",
            "name": "ball or bull end mill",
            "diameter_mm": _clean(tool_diameter_mm),
            "flutes": 2,
            "spindle_rpm": _clean(spindle_rpm),
            "feed_mm_min": _clean(feed_mm_min),
        }
    ]
    operations = [
        {
            "id": "surface_finish",
            "type": "surface_3d",
            "tool": "T1",
            "feed_mm_min": _clean(feed_mm_min),
            "stepover_mm": _clean(stepover_mm),
            "passes": passes,
            "cut_length_mm": cut_length,
        }
    ]
    lines: list[str] = [
        "%",
        f"(AEROFORGE CAM {CAM_GENERATOR['version']})",
        f"(TEMPLATE: {validated['template']})",
        f"(PROCESS: {PROCESS_LABELS['surface_3d']})",
        "(UNITS: mm)",
        f"(PROVENANCE: {CAM_PROVENANCE})",
        "(WORK_ORIGIN: part XY datum at Z=0; surface z values are absolute)",
        "G21",
        "G90",
        "G94",
        "G17",
        f"S{_format(spindle_rpm)} M3",
        f"G0 Z{_format(safe_z_mm)}",
        "(OP: surface_finish)",
    ]
    for row_index, path_pass in enumerate(passes):
        points = path_pass["points_mm"]
        lines.append(f"(PASS {row_index})")
        lines.append(f"G0 Z{_format(safe_z_mm)}")
        lines.append(f"G0 X{_format(points[0][0])} Y{_format(points[0][1])}")
        lines.append(f"G1 Z{_format(points[0][2])} F{_format(feed_mm_min)}")
        for point in points[1:]:
            lines.append(
                f"G1 X{_format(point[0])} Y{_format(point[1])} Z{_format(point[2])} F{_format(feed_mm_min)}"
            )
    lines.extend(
        [
            f"G0 Z{_format(safe_z_mm)}",
            "M5",
            "M30",
            "%",
        ]
    )
    gcode_text = "\n".join(lines) + "\n"
    geometry_bounds_mm = {
        "x": [_clean(xs[0]), _clean(xs[-1])],
        "y": [_clean(ys[0]), _clean(ys[-1])],
        "z": [_clean(min_z), _clean(max_z)],
    }
    limitations = [
        "Deterministic 3-axis heightfield surface finish starting plan using bilinear interpolation; it does not generate arbitrary B-rep surface strategies or rest machining.",
        "Machine validation checks only declared travel, feed, spindle, axes, and tool-change limits; it is not collision simulation or machine certification.",
        "Verify tooling, work holding, feeds, speeds, and controller dialect before machining.",
    ]
    plan: dict[str, Any] = {
        "schema": CAM_PLAN_SCHEMA,
        "provenance": CAM_PROVENANCE,
        "generator": dict(CAM_GENERATOR),
        "template": validated["template"],
        "artifact_stem": stem,
        "process": PROCESS_LABELS["surface_3d"],
        "process_id": "surface_3d",
        "units": {"input": "m", "gcode": "mm"},
        "coordinate_system": {
            "name": "mill_xyz_surface_finish",
            "description": "G-code is in millimetres. X and Y match the heightfield axes. Z follows the sampled surface values; safe_z_mm is the retract height.",
        },
        "machine": machine,
        "settings": {
            "grid_x_count": len(xs),
            "grid_y_count": len(ys),
            "tool_diameter_mm": _clean(tool_diameter_mm),
            "stepover_mm": _clean(stepover_mm),
            "spindle_rpm": _clean(spindle_rpm),
            "feed_mm_min": _clean(feed_mm_min),
            "safe_z_mm": _clean(safe_z_mm),
            "sample_count": len(x_samples) * len(y_samples),
        },
        "tools": tools,
        "operations": operations,
        "estimated_cut_length_mm": cut_length,
        "checks": {
            "surface_grid_valid": True,
            "stepover_within_tool": True,
            "toolpath_in_bounds": True,
            "geometry_matches_request": True,
            "all_coordinates_finite": True,
            "machine_validation": True,
        },
        "limitations": limitations,
    }
    return plan, gcode_text, geometry_bounds_mm


def _indexed_4_axis_plan(
    validated: dict[str, Any],
    parameters: Any,
    machine: dict[str, Any],
    stem: str,
) -> tuple[dict[str, Any], str, dict[str, list[float]]]:
    normalized = _normalize_indexed_4_parameters(parameters)
    holes = normalized["holes"]
    spindle_rpm = normalized["spindle_rpm"]
    feed_mm_min = normalized["feed_mm_min"]
    plunge_mm_min = normalized["plunge_mm_min"]
    safe_z_mm = normalized["safe_z_mm"]
    rotary_available = machine["axes"] >= 4
    rotary_limits = machine["max_a_deg"]
    angles_within_limits = rotary_available and rotary_limits is not None and all(
        abs(hole["angle_deg"]) <= rotary_limits for hole in holes
    )
    tools = [
        {
            "id": "T1",
            "number": 1,
            "type": "drill",
            "name": "indexed drilling tool",
            "flutes": 2,
            "spindle_rpm": _clean(spindle_rpm),
            "feed_mm_min": _clean(feed_mm_min),
            "plunge_mm_min": _clean(plunge_mm_min),
        }
    ]
    operation_holes = [
        {
            "angle_deg": _clean(hole["angle_deg"]),
            "x_mm": _clean(hole["x_mm"]),
            "y_mm": _clean(hole["y_mm"]),
            "depth_mm": _clean(-hole["depth_mm"]),
        }
        for hole in holes
    ]
    operations = [
        {
            "id": "indexed_drilling",
            "type": "drill_4_axis",
            "tool": "T1",
            "holes": operation_holes,
            "feed_mm_min": _clean(feed_mm_min),
            "plunge_mm_min": _clean(plunge_mm_min),
            "cut_length_mm": _clean(sum(hole["depth_mm"] for hole in holes)),
        }
    ]
    lines: list[str] = [
        "%",
        f"(AEROFORGE CAM {CAM_GENERATOR['version']})",
        f"(TEMPLATE: {validated['template']})",
        f"(PROCESS: {PROCESS_LABELS['indexed_4_axis']})",
        "(UNITS: mm)",
        f"(PROVENANCE: {CAM_PROVENANCE})",
        "(WORK_ORIGIN: part XY datum at Z=0, A rotary axis indexed in degrees)",
        "G21",
        "G90",
        "G94",
        "G17",
        f"S{_format(spindle_rpm)} M3",
        f"G0 Z{_format(safe_z_mm)}",
        "(OP: indexed_drilling)",
    ]
    current_angle: float | None = None
    for hole in operation_holes:
        if current_angle is None or abs(hole["angle_deg"] - current_angle) > 1e-12:
            lines.append(f"G0 A{_format(hole['angle_deg'])}")
            current_angle = hole["angle_deg"]
        lines.append(f"G0 Z{_format(safe_z_mm)}")
        lines.append(f"G0 X{_format(hole['x_mm'])} Y{_format(hole['y_mm'])}")
        lines.append(f"G1 Z{_format(hole['depth_mm'])} F{_format(plunge_mm_min)}")
    lines.extend(
        [
            f"G0 Z{_format(safe_z_mm)}",
            "M5",
            "M30",
            "%",
        ]
    )
    gcode_text = "\n".join(lines) + "\n"
    xs = [hole["x_mm"] for hole in holes]
    ys = [hole["y_mm"] for hole in holes]
    max_depth = max(hole["depth_mm"] for hole in holes)
    geometry_bounds_mm = {
        "x": [_clean(min(xs)), _clean(max(xs))],
        "y": [_clean(min(ys)), _clean(max(ys))],
        "z": [_clean(-max_depth), 0.0],
    }
    limitations = [
        "Deterministic indexed 4-axis drilling starting plan; it does not generate simultaneous 5-axis motion or collision simulation.",
        "Machine validation checks only declared travel, rotary, feed, spindle, axes, and tool-change limits; it is not machine certification.",
        "Verify tooling, work holding, feeds, speeds, and controller dialect before machining.",
    ]
    plan: dict[str, Any] = {
        "schema": CAM_PLAN_SCHEMA,
        "provenance": CAM_PROVENANCE,
        "generator": dict(CAM_GENERATOR),
        "template": validated["template"],
        "artifact_stem": stem,
        "process": PROCESS_LABELS["indexed_4_axis"],
        "process_id": "indexed_4_axis",
        "units": {"input": "m", "gcode": "mm"},
        "coordinate_system": {
            "name": "mill_xyz_a_indexed",
            "description": "A is indexed in degrees before drilling each hole. X and Y are hole positions in millimetres; Z=0 is the top surface and depth_mm is negative in the operation.",
        },
        "machine": machine,
        "settings": {
            "spindle_rpm": _clean(spindle_rpm),
            "feed_mm_min": _clean(feed_mm_min),
            "plunge_mm_min": _clean(plunge_mm_min),
            "safe_z_mm": _clean(safe_z_mm),
            "hole_count": len(holes),
        },
        "tools": tools,
        "operations": operations,
        "estimated_cut_length_mm": _clean(sum(hole["depth_mm"] for hole in holes)),
        "checks": {
            "rotary_axis_available": bool(rotary_available),
            "angles_within_rotary_limits": bool(angles_within_limits),
            "toolpath_in_bounds": True,
            "geometry_matches_request": True,
            "all_coordinates_finite": True,
            "machine_validation": True,
        },
        "limitations": limitations,
    }
    return plan, gcode_text, geometry_bounds_mm


def _indexed_5_axis_plan(
    validated: dict[str, Any],
    parameters: Any,
    machine: dict[str, Any],
    stem: str,
) -> tuple[dict[str, Any], str, dict[str, list[float]]]:
    if machine["axes"] != 5:
        raise ValueError(
            "indexed_5_axis requires a machine profile with exactly 5 axes"
        )
    if machine["max_a_deg"] is None or machine["max_c_deg"] is None:
        raise ValueError(
            "indexed_5_axis requires machine max_a_deg and max_c_deg rotary limits"
        )
    normalized = _normalize_indexed_5_parameters(parameters)
    holes = normalized["holes"]
    spindle_rpm = normalized["spindle_rpm"]
    feed_mm_min = normalized["feed_mm_min"]
    plunge_mm_min = normalized["plunge_mm_min"]
    safe_z_mm = normalized["safe_z_mm"]
    max_a_deg = float(machine["max_a_deg"])
    max_c_deg = float(machine["max_c_deg"])
    angles_within_limits = all(
        abs(hole["a_deg"]) <= max_a_deg and abs(hole["c_deg"]) <= max_c_deg
        for hole in holes
    )
    tools = [
        {
            "id": "T1",
            "number": 1,
            "type": "drill",
            "name": "indexed drilling tool",
            "flutes": 2,
            "spindle_rpm": _clean(spindle_rpm),
            "feed_mm_min": _clean(feed_mm_min),
            "plunge_mm_min": _clean(plunge_mm_min),
        }
    ]
    operation_holes = [
        {
            "a_deg": _clean(hole["a_deg"]),
            "c_deg": _clean(hole["c_deg"]),
            "x_mm": _clean(hole["x_mm"]),
            "y_mm": _clean(hole["y_mm"]),
            "depth_mm": _clean(-hole["depth_mm"]),
        }
        for hole in holes
    ]
    operations = [
        {
            "id": "indexed_5_axis_drilling",
            "type": "drill_5_axis",
            "tool": "T1",
            "holes": operation_holes,
            "feed_mm_min": _clean(feed_mm_min),
            "plunge_mm_min": _clean(plunge_mm_min),
            "cut_length_mm": _clean(sum(hole["depth_mm"] for hole in holes)),
        }
    ]
    lines: list[str] = [
        "%",
        f"(AEROFORGE CAM {CAM_GENERATOR['version']})",
        f"(TEMPLATE: {validated['template']})",
        f"(PROCESS: {PROCESS_LABELS['indexed_5_axis']})",
        "(UNITS: mm)",
        f"(PROVENANCE: {CAM_PROVENANCE})",
        "(WORK_ORIGIN: part XY datum at Z=0, A and C rotary axes indexed in degrees)",
        "G21",
        "G90",
        "G94",
        "G17",
        f"S{_format(spindle_rpm)} M3",
        f"G0 Z{_format(safe_z_mm)}",
        "(OP: indexed_5_axis_drilling)",
    ]
    current_a: float | None = None
    current_c: float | None = None
    for hole in operation_holes:
        if (
            current_a is None
            or current_c is None
            or abs(hole["a_deg"] - current_a) > 1e-12
            or abs(hole["c_deg"] - current_c) > 1e-12
        ):
            lines.append(
                f"G0 A{_format(hole['a_deg'])} C{_format(hole['c_deg'])}"
            )
            current_a = hole["a_deg"]
            current_c = hole["c_deg"]
        lines.append(f"G0 Z{_format(safe_z_mm)}")
        lines.append(f"G0 X{_format(hole['x_mm'])} Y{_format(hole['y_mm'])}")
        lines.append(f"G1 Z{_format(hole['depth_mm'])} F{_format(plunge_mm_min)}")
    lines.extend(
        [
            f"G0 Z{_format(safe_z_mm)}",
            "M5",
            "M30",
            "%",
        ]
    )
    gcode_text = "\n".join(lines) + "\n"
    xs = [hole["x_mm"] for hole in holes]
    ys = [hole["y_mm"] for hole in holes]
    max_depth = max(hole["depth_mm"] for hole in holes)
    geometry_bounds_mm = {
        "x": [_clean(min(xs)), _clean(max(xs))],
        "y": [_clean(min(ys)), _clean(max(ys))],
        "z": [_clean(-max_depth), 0.0],
    }
    limitations = [
        "Deterministic indexed 5-axis drilling starting plan with A and C rotary indexing; it does not generate simultaneous 5-axis contouring or collision simulation.",
        "Machine validation checks only declared travel, rotary, feed, spindle, axes, and tool-change limits; it is not machine certification.",
        "Verify tooling, work holding, feeds, speeds, and controller dialect before machining.",
    ]
    plan: dict[str, Any] = {
        "schema": CAM_PLAN_SCHEMA,
        "provenance": CAM_PROVENANCE,
        "generator": dict(CAM_GENERATOR),
        "template": validated["template"],
        "artifact_stem": stem,
        "process": PROCESS_LABELS["indexed_5_axis"],
        "process_id": "indexed_5_axis",
        "units": {"input": "m", "gcode": "mm"},
        "coordinate_system": {
            "name": "mill_xyz_ac_indexed",
            "description": "A and C are indexed in degrees before drilling each hole. X and Y are hole positions in millimetres; Z=0 is the top surface and depth_mm is negative in the operation.",
        },
        "machine": machine,
        "settings": {
            "spindle_rpm": _clean(spindle_rpm),
            "feed_mm_min": _clean(feed_mm_min),
            "plunge_mm_min": _clean(plunge_mm_min),
            "safe_z_mm": _clean(safe_z_mm),
            "hole_count": len(holes),
        },
        "tools": tools,
        "operations": operations,
        "estimated_cut_length_mm": _clean(sum(hole["depth_mm"] for hole in holes)),
        "checks": {
            "five_axis_machine_available": True,
            "angles_within_rotary_limits": bool(angles_within_limits),
            "toolpath_in_bounds": True,
            "geometry_matches_request": True,
            "all_coordinates_finite": True,
            "machine_validation": True,
        },
        "limitations": limitations,
    }
    return plan, gcode_text, geometry_bounds_mm


def generate_advanced_cam(
    validated: dict[str, Any],
    geometry_metadata: dict[str, Any],
    outdir: Path,
    *,
    stem: str,
    process: str,
    parameters: dict[str, Any],
    machine: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate inputs, build a deterministic advanced plan, and write files.

    ``process`` must be ``turning``, ``surface_3d``, ``indexed_4_axis``, or
    ``indexed_5_axis``. Files ``<stem>.gcode`` and ``cam-plan.json`` are
    written to ``outdir``. Stale copies are removed first. Validation errors
    raise before any passed artifact is written; post-build check failures
    write a ``passed: false`` plan and raise
    ``ValueError('CAM checks failed: ...')`` so a runner cannot publish the
    result.
    """
    validated, geometry_metadata, output_dir, stem, process = _validate_common(
        validated, geometry_metadata, outdir, stem, process
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    gcode_path, plan_path = _remove_stale(output_dir, stem)
    normalized_machine = (
        validate_machine_profile(machine)
        if machine is not None
        else _default_machine(process)
    )
    if process == "turning":
        plan, gcode_text, geometry_bounds_mm = _turning_plan(
            validated, parameters, normalized_machine, stem
        )
    elif process == "surface_3d":
        plan, gcode_text, geometry_bounds_mm = _surface_plan(
            validated, parameters, normalized_machine, stem
        )
    elif process == "indexed_4_axis":
        plan, gcode_text, geometry_bounds_mm = _indexed_4_axis_plan(
            validated, parameters, normalized_machine, stem
        )
    else:
        plan, gcode_text, geometry_bounds_mm = _indexed_5_axis_plan(
            validated, parameters, normalized_machine, stem
        )

    plan["checks"]["geometry_matches_request"] = bool(
        _geometry_matches_request(process, geometry_bounds_mm, geometry_metadata, plan)
    )
    if "toolpath_in_bounds" in plan["checks"]:
        plan["checks"]["toolpath_in_bounds"] = bool(
            _toolpath_in_bounds(process, geometry_bounds_mm, geometry_metadata, plan)
        )
    plan["checks"]["all_coordinates_finite"] = bool(_all_finite(plan["operations"]))
    machine_validation = validate_gcode_against_machine(gcode_text, normalized_machine)
    plan["checks"]["machine_validation"] = bool(machine_validation["passed"])
    plan["machine_validation"] = machine_validation

    gcode_bytes = gcode_text.encode("utf-8")
    gcode_path.write_bytes(gcode_bytes)
    plan["gcode"] = {
        "path": gcode_path.name,
        "sha256": hashlib.sha256(gcode_bytes).hexdigest(),
        "bytes": len(gcode_bytes),
    }
    plan["checks"]["gcode_nonempty"] = bool(
        gcode_bytes
        and gcode_text.startswith("%\n")
        and gcode_text.rstrip().endswith("M30\n%")
    )
    plan["passed"] = all(bool(value) for value in plan["checks"].values())
    plan_path.write_text(
        json.dumps(plan, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    if not plan["passed"]:
        failed = sorted(key for key, value in plan["checks"].items() if not value)
        raise ValueError(f"CAM checks failed: {', '.join(failed) or 'unknown check'}")
    return plan
