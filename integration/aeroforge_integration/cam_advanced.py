"""Original deterministic advanced CAM planning and machine-limit validation.

This module is independent of OpenCADStudio and of any external CAM service.
It produces deterministic starting plans and G-code for five advanced
processes:

* ``turning`` — two-axis lathe profile turning (X diameter, Z long axis).
* ``surface_3d`` — three-axis heightfield surface finishing with bilinear
  sampling.
* ``indexed_4_axis`` — indexed four-axis drilling at A-axis positions.
* ``indexed_5_axis`` — indexed five-axis drilling with A- and C-axis positions.
* ``contour_5_axis`` — linear X/Y/Z/A/C interpolation between supplied
  simultaneous five-axis contour poses.

It also validates a declarative machine profile and checks rendered G-code
against the declared travel, rotary, feed, spindle, axis, and tool-change
limits. Optional profile limits add rapid-clearance, tool-reach, and
simultaneous 5-axis rotary-rate checks. It does not execute G-code, simulate
full collisions, certify a machine, or claim physical validation. All generated
output is a deterministic starting plan; an operator must review it before
machining.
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
    "contour_5_axis",
)
PROCESS_LABELS = {
    "surface_3d": "cnc_milling_3d_surface",
    "turning": "cnc_turning_2_axis",
    "indexed_4_axis": "cnc_milling_4_axis_indexed",
    "indexed_5_axis": "cnc_milling_5_axis_indexed",
    "contour_5_axis": "cnc_milling_5_axis_contour",
}

_SAFE_STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SAFE_TEMPLATE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_MACHINE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")

_MAX_LINEAR_MM = 1_000_000.0
_MAX_FEED = 1_000_000.0
_MAX_SPINDLE_RPM = 1_000_000.0
_MAX_ROTARY_DEG = 360_000.0
_MAX_ROTARY_SPEED_DEG_MIN = 1_000_000.0
_MAX_SURFACE_GRID = 200
_MAX_SURFACE_SAMPLES = 50_000
_MAX_TURNING_POINTS = 200
_MAX_HOLES = 200

_TOKEN_RE = re.compile(
    r"([A-Za-z])([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
)
_COMMENT_RE = re.compile(r"\([^()]*\)")
_ALLOWED_G_CODES = {0, 1, 2, 3, 17, 18, 19, 21, 40, 43, 49, 54, 80, 90, 94, 95}
_ALLOWED_M_CODES = {3, 5, 6, 8, 9, 30}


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
        optional=(
            "max_a_deg",
            "max_c_deg",
            "min_clearance_mm",
            "max_tool_length_mm",
            "max_rotary_speed_deg_min",
        ),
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
    min_clearance_mm = _positive(
        profile.get("min_clearance_mm", 1.0),
        "min_clearance_mm",
        maximum=_MAX_LINEAR_MM,
    )
    max_tool_length_mm: float | None = None
    if "max_tool_length_mm" in profile and profile["max_tool_length_mm"] is not None:
        max_tool_length_mm = _positive(
            profile["max_tool_length_mm"],
            "max_tool_length_mm",
            maximum=_MAX_LINEAR_MM,
        )
    max_rotary_speed_deg_min: float | None = None
    if (
        "max_rotary_speed_deg_min" in profile
        and profile["max_rotary_speed_deg_min"] is not None
    ):
        max_rotary_speed_deg_min = _positive(
            profile["max_rotary_speed_deg_min"],
            "max_rotary_speed_deg_min",
            maximum=_MAX_ROTARY_SPEED_DEG_MIN,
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
        "min_clearance_mm": min_clearance_mm,
        "max_tool_length_mm": max_tool_length_mm,
        "max_rotary_speed_deg_min": max_rotary_speed_deg_min,
    }


def _default_machine(process: str) -> dict[str, Any]:
    axes = 3
    if process == "indexed_4_axis":
        axes = 4
    elif process in ("indexed_5_axis", "contour_5_axis"):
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
        "min_clearance_mm": 1.0,
    }
    if process == "indexed_4_axis":
        profile["max_a_deg"] = 360.0
    elif process in ("indexed_5_axis", "contour_5_axis"):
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


def _arc_geometry_violation(
    line_number: int,
    line_axes: dict[str, float],
    line_arc_words: dict[str, float],
    current_position: dict[str, float | None],
    plane: str,
    clockwise: bool,
    travel_limits: dict[str, float],
) -> str | None:
    """Return a fail-closed travel or geometry violation for a G2/G3 arc."""
    if plane == "G17":
        axis1, offset1, axis2, offset2, other_offsets = "X", "I", "Y", "J", ("K",)
    elif plane == "G18":
        axis1, offset1, axis2, offset2, other_offsets = "X", "I", "Z", "K", ("J",)
    elif plane == "G19":
        axis1, offset1, axis2, offset2, other_offsets = "Y", "J", "Z", "K", ("I",)
    else:  # pragma: no cover - plane values are fixed by the validator
        return f"line {line_number}: G2/G3 arc cannot be checked in unknown plane {plane}"

    for unsupported in other_offsets:
        if unsupported in line_arc_words:
            return (
                f"line {line_number}: arc word {unsupported} is not supported in the {plane} plane"
            )

    start1 = current_position[axis1]
    start2 = current_position[axis2]
    if start1 is None or start2 is None:
        return (
            f"line {line_number}: G2/G3 arc cannot be checked without prior "
            f"{axis1}/{axis2} position"
        )
    end1 = line_axes.get(axis1, start1)
    end2 = line_axes.get(axis2, start2)

    if "R" in line_arc_words:
        raw_radius = line_arc_words["R"]
        radius = abs(raw_radius)
        if radius <= 0.0:
            return f"line {line_number}: arc radius R must not be zero"
        dx = end1 - start1
        dy = end2 - start2
        chord = math.hypot(dx, dy)
        if chord <= 1e-12:
            return (
                f"line {line_number}: G2/G3 radius arc needs distinct start and end points"
            )
        tolerance = max(1e-9, radius * 1e-6)
        if chord > 2.0 * radius + tolerance:
            return (
                f"line {line_number}: arc radius R{_format(raw_radius)} is too small for the start and end points"
            )
        half_chord = chord / 2.0
        height = math.sqrt(max(radius * radius - half_chord * half_chord, 0.0))
        mid1 = (start1 + end1) / 2.0
        mid2 = (start2 + end2) / 2.0
        normal1 = -dy / chord
        normal2 = dx / chord
        direction_sign = -1.0 if clockwise else 1.0
        radius_sign = 1.0 if raw_radius > 0.0 else -1.0
        side = direction_sign * radius_sign
        center1 = mid1 + side * height * normal1
        center2 = mid2 + side * height * normal2
        arc_radius = radius
    else:
        offset_a = line_arc_words.get(offset1, 0.0)
        offset_b = line_arc_words.get(offset2, 0.0)
        center1 = start1 + offset_a
        center2 = start2 + offset_b
        arc_radius = math.hypot(start1 - center1, start2 - center2)
        if arc_radius <= 1e-12:
            return f"line {line_number}: G2/G3 arc radius must be positive"

    # Full-circle bounds are deliberately conservative: an arc that reaches
    # outside a declared travel limit is rejected even when only part of the
    # circle is interpolated. This prevents hidden overtravel through offsets.
    for axis, center in ((axis1, center1), (axis2, center2)):
        limit = travel_limits[axis.lower()]
        if abs(center) + arc_radius > limit + 1e-9:
            return (
                f"line {line_number}: G2/G3 arc extents on {axis} axis exceed "
                f"travel limit +/-{_format(limit)} mm"
            )

    if "R" not in line_arc_words:
        end_radius = math.hypot(end1 - center1, end2 - center2)
        if abs(end_radius - arc_radius) > max(1e-6, arc_radius * 1e-4):
            return (
                f"line {line_number}: G2/G3 arc endpoint does not match the center radius"
            )
    return None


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
    plane = "G17"
    feed_mode = "G94"
    active_feed: float | None = None
    motion_mode: int | None = None
    current_spindle: float | None = None
    current_position: dict[str, float | None] = {"X": None, "Y": None, "Z": None}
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
        line_g_codes: list[int] = []
        line_arc_words: dict[str, float] = {}
        line_arc_words_duplicate = False
        line_feed: float | None = None
        line_has_tool_offset_register = False
        for letter, value in tokens:
            if letter == "G":
                if not value.is_integer():
                    violations.append(f"line {line_number}: G code must be a whole number")
                    continue
                code = int(value)
                if code not in _ALLOWED_G_CODES:
                    violations.append(f"line {line_number}: unsupported G{code}")
                line_g_codes.append(code)
                if code == 21:
                    saw_g21 = True
                if code == 90:
                    saw_g90 = True
                if code == 91:
                    violations.append(
                        f"line {line_number}: incremental mode G91 is not supported"
                    )
                if code in (17, 18, 19):
                    plane = f"G{code}"
                if code in (94, 95):
                    feed_mode = f"G{code}"
                if code in (0, 1, 2, 3):
                    motion_mode = code
            elif letter == "M":
                if not value.is_integer():
                    violations.append(f"line {line_number}: M code must be a whole number")
                    continue
                code = int(value)
                if code not in _ALLOWED_M_CODES:
                    violations.append(f"line {line_number}: unsupported M{code}")
                if code == 30:
                    saw_m30 = True
                if code == 5:
                    current_spindle = 0.0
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
            elif letter == "H":
                if not value.is_integer() or value < 0 or value > 999:
                    violations.append(
                        f"line {line_number}: tool length offset register H must be a whole number from 0 to 999"
                    )
                else:
                    line_has_tool_offset_register = True
            elif letter == "F":
                if value <= 0.0:
                    violations.append(
                        f"line {line_number}: feed F{_format(value)} must be positive"
                    )
                line_feed = value
            elif letter == "S":
                if value < 0.0:
                    violations.append(
                        f"line {line_number}: spindle S{_format(value)} must not be negative"
                    )
                if value > normalized["max_spindle_rpm"]:
                    violations.append(
                        f"line {line_number}: spindle S{_format(value)} exceeds max_spindle_rpm {_format(normalized['max_spindle_rpm'])}"
                    )
                current_spindle = value
            elif letter in ("I", "J", "K", "R"):
                if letter in line_arc_words:
                    line_arc_words_duplicate = True
                    violations.append(
                        f"line {line_number}: duplicate {letter} arc word on one line"
                    )
                line_arc_words[letter] = value
                if letter == "R" and value == 0.0:
                    violations.append(
                        f"line {line_number}: arc radius R must not be zero"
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

        if 43 in line_g_codes and not line_has_tool_offset_register:
            violations.append(
                f"line {line_number}: G43 requires a tool length offset register H"
            )

        if line_feed is not None:
            max_feed = normalized["max_feed_mm_min"]
            if feed_mode == "G94":
                if line_feed > max_feed:
                    violations.append(
                        f"line {line_number}: feed F{_format(line_feed)} exceeds max_feed_mm_min {_format(max_feed)}"
                    )
            else:
                if current_spindle is None or current_spindle <= 0.0:
                    violations.append(
                        f"line {line_number}: G95 feed F{_format(line_feed)} requires a positive spindle speed S before feed-rate validation"
                    )
                else:
                    effective_feed = line_feed * current_spindle
                    if not math.isfinite(effective_feed) or effective_feed > max_feed:
                        violations.append(
                            f"line {line_number}: G95 feed F{_format(line_feed)} at S{_format(current_spindle)} "
                            f"({_format(effective_feed)} mm/min) exceeds max_feed_mm_min {_format(max_feed)}"
                        )
            if line_feed > 0.0 and math.isfinite(line_feed):
                active_feed = line_feed

        is_cutting_move = motion_mode in (1, 2, 3) and bool(line_axes)
        if is_cutting_move and line_feed is None:
            max_feed = normalized["max_feed_mm_min"]
            if active_feed is None:
                violations.append(
                    f"line {line_number}: cutting move requires an active feed rate F"
                )
            elif feed_mode == "G95":
                if current_spindle is None or current_spindle <= 0.0:
                    violations.append(
                        f"line {line_number}: G95 cutting move requires a positive spindle speed S before feed-rate validation"
                    )
                else:
                    effective_feed = active_feed * current_spindle
                    if not math.isfinite(effective_feed) or effective_feed > max_feed:
                        violations.append(
                            f"line {line_number}: G95 feed F{_format(active_feed)} at S{_format(current_spindle)} "
                            f"({_format(effective_feed)} mm/min) exceeds max_feed_mm_min {_format(max_feed)}"
                        )
            elif active_feed > max_feed:
                violations.append(
                    f"line {line_number}: active feed F{_format(active_feed)} exceeds max_feed_mm_min {_format(max_feed)}"
                )

        has_arc_g_code = any(code in (2, 3) for code in line_g_codes)
        arc_syntax_ok = False
        if line_arc_words:
            if not has_arc_g_code:
                violations.append(
                    f"line {line_number}: arc words I/J/K/R require G2 or G3"
                )
            else:
                has_center = any(word in line_arc_words for word in ("I", "J", "K"))
                has_radius = "R" in line_arc_words
                if has_center and has_radius:
                    violations.append(
                        f"line {line_number}: arc cannot use both R and I/J/K"
                    )
                elif not has_center and not has_radius:
                    violations.append(
                        f"line {line_number}: G2/G3 arc requires I, J, K, or R"
                    )
                elif not line_arc_words_duplicate:
                    arc_syntax_ok = True
        elif has_arc_g_code:
            violations.append(
                f"line {line_number}: G2/G3 arc requires I, J, K, or R"
            )

        if has_arc_g_code and arc_syntax_ok:
            arc_problem = _arc_geometry_violation(
                line_number,
                line_axes,
                line_arc_words,
                current_position,
                plane,
                clockwise=any(code == 2 for code in line_g_codes),
                travel_limits=normalized["max_travel_mm"],
            )
            if arc_problem is not None:
                violations.append(arc_problem)

        for axis in ("X", "Y", "Z"):
            if axis in line_axes:
                current_position[axis] = line_axes[axis]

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


def _milling_rapid_clearance_check(
    gcode: Any, required_z_mm: float
) -> dict[str, Any]:
    """Check every rapid XY/A/C reposition stays above a required Z height.

    This is a conservative safety screen for G-code generated by AeroForge.
    It tracks modal G0/G1/G2/G3 motion, starting Z, and target Z. A rapid move
    that changes X, Y, A, or C must have both its starting and ending Z at or
    above ``required_z_mm``. Malformed lines are left for the main G-code
    validator to reject; they are not silently treated as safe.
    """
    violations: list[str] = []
    if not isinstance(gcode, str):
        return {
            "checked": True,
            "passed": False,
            "required_z_mm": _clean(float(required_z_mm)),
            "violations": ["G-code must be a string for rapid-clearance validation"],
        }
    if not math.isfinite(float(required_z_mm)):
        return {
            "checked": True,
            "passed": False,
            "required_z_mm": None,
            "violations": ["required rapid-clearance Z must be finite"],
        }
    current: dict[str, float | None] = {"X": None, "Y": None, "Z": None, "A": None, "C": None}
    motion_mode: int | None = None
    for line_number, raw_line in enumerate(gcode.splitlines(), start=1):
        text = _strip_line(raw_line)
        if not text:
            continue
        tokens: list[tuple[str, float]] = []
        position = 0
        malformed = False
        for match in _TOKEN_RE.finditer(text):
            if text[position : match.start()].strip():
                malformed = True
                break
            try:
                value = float(match.group(2))
            except ValueError:
                malformed = True
                break
            if not math.isfinite(value):
                malformed = True
                break
            tokens.append((match.group(1).upper(), value))
            position = match.end()
        if malformed or text[position:].strip():
            continue
        g_codes: list[int] = []
        axes: dict[str, float] = {}
        for letter, value in tokens:
            if letter == "G" and value.is_integer():
                g_codes.append(int(value))
            elif letter in ("X", "Y", "Z", "A", "C"):
                axes[letter] = value
        for code in g_codes:
            if code in (0, 1, 2, 3):
                motion_mode = code
        if motion_mode == 0 and axes:
            start_z = current["Z"]
            target_z = axes.get("Z", start_z)
            horizontal_axes: list[str] = []
            for axis in ("X", "Y", "A", "C"):
                if axis not in axes:
                    continue
                prior = current[axis]
                if prior is None or abs(axes[axis] - prior) > 1e-12:
                    horizontal_axes.append(axis)
            if horizontal_axes:
                moved = "".join(horizontal_axes)
                if start_z is None or target_z is None:
                    violations.append(
                        f"line {line_number}: rapid {moved} reposition has no Z height for clearance check"
                    )
                elif min(start_z, target_z) < required_z_mm - 1e-6:
                    violations.append(
                        f"line {line_number}: rapid {moved} reposition at Z {_format(min(start_z, target_z))} mm "
                        f"is below required clearance Z {_format(required_z_mm)} mm"
                    )
        for axis in ("X", "Y", "Z", "A", "C"):
            if axis in axes:
                current[axis] = axes[axis]
    return {
        "checked": True,
        "passed": not violations,
        "required_z_mm": _clean(required_z_mm),
        "violations": violations,
    }


def _turning_rapid_clearance_check(
    plan: dict[str, Any], gcode: Any, machine: dict[str, Any]
) -> dict[str, Any]:
    """Check turning retracts clear the stock/profile envelope."""
    min_clearance = float(machine["min_clearance_mm"])
    settings = plan["settings"]
    stock_diameter = float(settings["stock_diameter_mm"])
    safe_x = float(settings["safe_x_mm"])
    clearance_z = float(settings["clearance_z_mm"])
    passes = plan["operations"][0]["passes"]
    max_abs_z = max(
        abs(float(point[1]))
        for path_pass in passes
        for point in path_pass["points_mm"]
    )
    radial_gap = safe_x / 2.0 - stock_diameter / 2.0
    z_gap = clearance_z - max_abs_z
    tolerance = max(1e-6, max(abs(safe_x), abs(clearance_z), stock_diameter, 1.0) * 1e-9)
    violations: list[str] = []
    if radial_gap < min_clearance - tolerance:
        violations.append(
            f"turning safe_x_mm {_format(safe_x)} leaves radial clearance {_format(radial_gap)} mm "
            f"above the {_format(stock_diameter)} mm stock, below required {_format(min_clearance)} mm"
        )
    if z_gap < min_clearance - tolerance:
        violations.append(
            f"turning clearance_z_mm {_format(clearance_z)} leaves Z clearance {_format(z_gap)} mm "
            f"beyond profile extreme, below required {_format(min_clearance)} mm"
        )
    safe_retract_seen = False
    if isinstance(gcode, str):
        for raw_line in gcode.splitlines():
            text = _strip_line(raw_line)
            if not text:
                continue
            tokens = [
                (match.group(1).upper(), float(match.group(2)))
                for match in _TOKEN_RE.finditer(text)
            ]
            if not any(letter == "G" and value.is_integer() and int(value) == 0 for letter, value in tokens):
                continue
            axes = {letter: value for letter, value in tokens if letter in ("X", "Z")}
            if (
                "X" in axes
                and "Z" in axes
                and abs(axes["X"] - safe_x) <= 1e-6
                and abs(axes["Z"] - clearance_z) <= 1e-6
            ):
                safe_retract_seen = True
                break
    if not safe_retract_seen:
        violations.append(
            "turning G-code does not contain a rapid retract to safe_x_mm and clearance_z_mm"
        )
    return {
        "checked": True,
        "passed": not violations,
        "min_clearance_mm": _clean(min_clearance),
        "radial_clearance_mm": _clean(radial_gap),
        "z_clearance_mm": _clean(z_gap),
        "violations": violations,
    }


def _tool_reach_check(
    process: str,
    plan: dict[str, Any],
    metadata: dict[str, Any],
    machine: dict[str, Any],
) -> dict[str, Any]:
    """Compare deepest cutting extent with optional max_tool_length_mm."""
    limit = machine.get("max_tool_length_mm")
    bounds = _expected_bounds_mm(metadata)
    required_reach: float | None = None
    violations: list[str] = []
    operation = plan["operations"][0]
    if process == "turning":
        finish = next(
            (path_pass for path_pass in operation["passes"] if path_pass["kind"] == "finish"),
            operation["passes"][-1],
        )
        min_diameter = min(float(point[0]) for point in finish["points_mm"])
        stock_diameter = float(plan["settings"]["stock_diameter_mm"])
        required_reach = max(0.0, (stock_diameter - min_diameter) / 2.0)
    else:
        if bounds is None:
            if limit is not None:
                violations.append(
                    "geometry metadata has no valid expected_bounds_m for tool-reach validation"
                )
        else:
            part_top_mm = bounds["z"][1]
            if process == "surface_3d":
                min_cut_z = min(
                    float(point[2])
                    for path_pass in operation["passes"]
                    for point in path_pass["points_mm"]
                )
            elif process in ("indexed_4_axis", "indexed_5_axis"):
                min_cut_z = min(float(hole["depth_mm"]) for hole in operation["holes"])
            else:
                min_cut_z = min(float(point["z_mm"]) for point in operation["points"])
            required_reach = max(0.0, part_top_mm - min_cut_z)
    if (
        limit is not None
        and required_reach is not None
        and required_reach > float(limit) + 1e-6
    ):
        violations.append(
            f"required tool reach {_format(required_reach)} mm exceeds max_tool_length_mm {_format(float(limit))} mm"
        )
    return {
        "checked": limit is not None,
        "passed": not violations,
        "required_reach_mm": None if required_reach is None else _clean(required_reach),
        "max_tool_length_mm": None if limit is None else _clean(float(limit)),
        "violations": violations,
    }


def _simultaneous_rotary_rate_check(
    process: str, plan: dict[str, Any], machine: dict[str, Any]
) -> dict[str, Any]:
    """Check simultaneous 5-axis segment rotary rates against a machine limit."""
    limit = machine.get("max_rotary_speed_deg_min")
    if process != "contour_5_axis" or limit is None:
        return {
            "checked": False,
            "passed": True,
            "max_rotary_speed_deg_min": None if limit is None else _clean(float(limit)),
            "max_rate_deg_min": None,
            "violations": [],
        }
    points = plan["operations"][0]["points"]
    feed_mm_min = float(plan["settings"]["feed_mm_min"])
    max_rate = 0.0
    violations: list[str] = []
    for index in range(1, len(points)):
        previous = points[index - 1]
        current = points[index]
        linear = math.sqrt(
            sum(
                (float(current[axis]) - float(previous[axis])) ** 2
                for axis in ("x_mm", "y_mm", "z_mm")
            )
        )
        max_rotary = max(
            abs(float(current["a_deg"]) - float(previous["a_deg"])),
            abs(float(current["c_deg"]) - float(previous["c_deg"])),
        )
        if linear <= 1e-12:
            if max_rotary > 1e-9:
                violations.append(
                    f"segment {index}: zero-length linear path has {_format(max_rotary)} deg rotary motion"
                )
            continue
        if max_rotary <= 1e-12:
            continue
        time_min = linear / feed_mm_min
        rate = max_rotary / time_min
        max_rate = max(max_rate, rate)
        if rate > float(limit) + 1e-9:
            violations.append(
                f"segment {index}: simultaneous rotary rate {_format(rate)} deg/min exceeds max_rotary_speed_deg_min {_format(float(limit))} deg/min"
            )
    return {
        "checked": True,
        "passed": not violations,
        "max_rotary_speed_deg_min": _clean(float(limit)),
        "max_rate_deg_min": _clean(max_rate),
        "violations": violations,
    }


def _bounds_match(derived_mm: dict[str, list[float]], metadata: dict[str, Any]) -> bool:
    expected = _expected_bounds_mm(metadata)
    if expected is None:
        return False
    for axis in ("x", "y", "z"):
        exp_low, exp_high = expected[axis]
        low, high = derived_mm[axis]
        scale = max(abs(low), abs(high), abs(exp_low), abs(exp_high), 1.0)
        # CAD kernel bounding boxes include a small tolerance pad (about
        # 0.0001 mm per side). Allow 0.001 mm so nominal toolpath bounds still
        # match the padded metadata without accepting real size mismatches.
        tolerance = max(1e-3, scale * 1e-5)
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


def _contour_path_within_bounds(
    plan: dict[str, Any], metadata: dict[str, Any]
) -> bool:
    bounds = _expected_bounds_mm(metadata)
    if bounds is None:
        return False
    operations = plan.get("operations")
    if not isinstance(operations, list) or not operations:
        return False
    points = operations[0].get("points")
    if not isinstance(points, list) or not points:
        return False
    for point in points:
        if not isinstance(point, dict):
            return False
        for axis in ("x", "y", "z"):
            value = point.get(f"{axis}_mm")
            if not _is_number(value):
                return False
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
    if process == "contour_5_axis":
        return _contour_path_within_bounds(plan, metadata)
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
    if process == "contour_5_axis":
        return _contour_path_within_bounds(plan, metadata)
    return _bounds_match(geometry_bounds_mm, metadata)


def _normalize_turning_parameters(parameters: Any) -> dict[str, Any]:
    _check_keys(
        parameters,
        "turning parameters",
        required=("profile", "stock_diameter_mm", "feed_mm_per_rev", "spindle_rpm"),
        optional=("depth_of_cut_mm", "finish_allowance_mm"),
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
    finish_allowance_mm = _number(
        parameters.get("finish_allowance_mm", 0.0),
        "finish_allowance_mm",
        low=0.0,
        high=stock_diameter_mm / 2.0,
    )
    max_profile_diameter = max(point["diameter_mm"] for point in profile)
    rough_target_diameter = max_profile_diameter + finish_allowance_mm
    if stock_diameter_mm < rough_target_diameter - 1e-12:
        raise ValueError(
            "turning stock_diameter_mm must cover the profile and finish allowance"
        )
    if stock_diameter_mm - rough_target_diameter < 1e-12 and finish_allowance_mm > 0.0:
        raise ValueError(
            "turning finish_allowance_mm leaves no stock for roughing"
        )
    return {
        "profile": profile,
        "stock_diameter_mm": stock_diameter_mm,
        "feed_mm_per_rev": feed_mm_per_rev,
        "spindle_rpm": spindle_rpm,
        "depth_of_cut_mm": depth_of_cut_mm,
        "finish_allowance_mm": finish_allowance_mm,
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
        optional=("safe_z_mm", "direction", "tool_type"),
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
    direction = parameters.get("direction", "x")
    if not isinstance(direction, str) or direction not in ("x", "y"):
        raise ValueError("surface direction must be 'x' or 'y'")
    tool_type = parameters.get("tool_type", "end_mill")
    if not isinstance(tool_type, str) or tool_type not in (
        "end_mill",
        "ball_end_mill",
        "bull_end_mill",
    ):
        raise ValueError(
            "surface tool_type must be 'end_mill', 'ball_end_mill', or 'bull_end_mill'"
        )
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
        "direction": direction,
        "tool_type": tool_type,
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


def _normalize_contour_5_parameters(parameters: Any) -> dict[str, Any]:
    _check_keys(
        parameters,
        "contour_5_axis parameters",
        required=("path", "tool_diameter_mm", "spindle_rpm", "feed_mm_min"),
        optional=("safe_z_mm",),
    )
    raw_path = parameters["path"]
    if not isinstance(raw_path, list) or not 2 <= len(raw_path) <= 500:
        raise ValueError("contour_5_axis path must be a list of 2 to 500 points")
    path: list[dict[str, float]] = []
    for index, point in enumerate(raw_path):
        _check_keys(
            point,
            f"contour_5_axis path[{index}]",
            required=("x_mm", "y_mm", "z_mm", "a_deg", "c_deg"),
        )
        parsed = {
            "x_mm": _number(
                point["x_mm"],
                f"contour_5_axis path[{index}].x_mm",
                low=-_MAX_LINEAR_MM,
                high=_MAX_LINEAR_MM,
            ),
            "y_mm": _number(
                point["y_mm"],
                f"contour_5_axis path[{index}].y_mm",
                low=-_MAX_LINEAR_MM,
                high=_MAX_LINEAR_MM,
            ),
            "z_mm": _number(
                point["z_mm"],
                f"contour_5_axis path[{index}].z_mm",
                low=-_MAX_LINEAR_MM,
                high=_MAX_LINEAR_MM,
            ),
            "a_deg": _number(
                point["a_deg"],
                f"contour_5_axis path[{index}].a_deg",
                low=-180.0,
                high=180.0,
            ),
            "c_deg": _number(
                point["c_deg"],
                f"contour_5_axis path[{index}].c_deg",
                low=0.0,
                high=360.0,
            ),
        }
        if path:
            previous = path[-1]
            if all(
                abs(parsed[key] - previous[key]) <= 1e-9
                for key in ("x_mm", "y_mm", "z_mm", "a_deg", "c_deg")
            ):
                raise ValueError(
                    "contour_5_axis path must not contain repeated consecutive poses"
                )
        path.append(parsed)
    tool_diameter_mm = _positive(
        parameters["tool_diameter_mm"], "tool_diameter_mm"
    )
    spindle_rpm = _positive(
        parameters["spindle_rpm"], "spindle_rpm", maximum=_MAX_SPINDLE_RPM
    )
    feed_mm_min = _positive(
        parameters["feed_mm_min"], "feed_mm_min", maximum=_MAX_FEED
    )
    max_path_z = max(point["z_mm"] for point in path)
    if "safe_z_mm" in parameters:
        safe_z_mm = _positive(parameters["safe_z_mm"], "safe_z_mm")
    else:
        safe_z_mm = _clean(max(5.0, max_path_z + 10.0))
    if safe_z_mm <= max_path_z:
        raise ValueError(
            "contour_5_axis safe_z_mm must be above the highest path z value"
        )
    if safe_z_mm > _MAX_LINEAR_MM:
        raise ValueError("contour_5_axis safe_z_mm exceeds the allowed limit")
    return {
        "path": path,
        "tool_diameter_mm": tool_diameter_mm,
        "spindle_rpm": spindle_rpm,
        "feed_mm_min": feed_mm_min,
        "safe_z_mm": safe_z_mm,
    }


_PROCESS_PARAMETER_NORMALIZERS = {
    "turning": _normalize_turning_parameters,
    "surface_3d": _normalize_surface_parameters,
    "indexed_4_axis": _normalize_indexed_4_parameters,
    "indexed_5_axis": _normalize_indexed_5_parameters,
    "contour_5_axis": _normalize_contour_5_parameters,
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
    if process == "turning":
        feed_mm_per_rev = normalized_parameters["feed_mm_per_rev"]
        effective_feed_mm_min = feed_mm_per_rev * spindle_rpm
        if (
            not math.isfinite(effective_feed_mm_min)
            or effective_feed_mm_min > normalized_machine["max_feed_mm_min"]
        ):
            raise ValueError(
                "process turning feed rate feed_mm_per_rev * spindle_rpm must not exceed "
                f"machine max_feed_mm_min {normalized_machine['max_feed_mm_min']:g}"
            )
    if process in ("surface_3d", "indexed_4_axis", "indexed_5_axis", "contour_5_axis"):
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
    if process == "contour_5_axis":
        if normalized_machine["axes"] != 5:
            raise ValueError(
                "contour_5_axis requires a machine profile with exactly 5 axes"
            )
        if normalized_machine["max_a_deg"] is None or normalized_machine["max_c_deg"] is None:
            raise ValueError(
                "contour_5_axis requires machine max_a_deg and max_c_deg rotary limits"
            )
        max_a_deg = normalized_machine["max_a_deg"]
        max_c_deg = normalized_machine["max_c_deg"]
        for point in normalized_parameters["path"]:
            if abs(point["a_deg"]) > max_a_deg:
                raise ValueError(
                    f"contour_5_axis path A angle exceeds machine max_a_deg {max_a_deg:g}"
                )
            if abs(point["c_deg"]) > max_c_deg:
                raise ValueError(
                    f"contour_5_axis path C angle exceeds machine max_c_deg {max_c_deg:g}"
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
    finish_allowance_mm = normalized["finish_allowance_mm"]
    z_values = [point["z_mm"] for point in profile]
    max_profile_diameter = max(point["diameter_mm"] for point in profile)
    rough_target_diameter = max_profile_diameter + finish_allowance_mm
    min_z = min(z_values)
    max_z = max(z_values)
    clearance_gap_mm = max(
        5.0, depth_of_cut_mm, float(machine["min_clearance_mm"])
    )
    clearance_z_mm = _clean(max(abs(min_z), abs(max_z)) + clearance_gap_mm)
    safe_x_mm = _clean(stock_diameter_mm + 2.0 * clearance_gap_mm)

    rough_diameters: list[float] = []
    current_diameter = stock_diameter_mm
    while current_diameter - depth_of_cut_mm > rough_target_diameter + 1e-9:
        current_diameter -= depth_of_cut_mm
        rough_diameters.append(_clean(current_diameter))
    if current_diameter > rough_target_diameter + 1e-9:
        rough_diameters.append(_clean(rough_target_diameter))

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
        "Machine validation includes declared limits, rapid-clearance, tool-reach, and configured rotary-rate checks; it is not full collision simulation, dynamics, or machine certification.",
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
            "finish_allowance_mm": _clean(finish_allowance_mm),
            "rough_target_diameter_mm": _clean(rough_target_diameter),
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
            "finish_allowance_valid": True,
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
    direction = normalized["direction"]
    tool_type = normalized["tool_type"]
    x_samples = _axis_positions(xs, stepover_mm)
    y_samples = _axis_positions(ys, stepover_mm)
    min_z = min(min(row) for row in zs)
    max_z = max(max(row) for row in zs)
    passes: list[dict[str, Any]] = []
    cut_length = 0.0
    if direction == "x":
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
    else:
        for column_index, x_value in enumerate(x_samples):
            y_line = y_samples if column_index % 2 == 0 else list(reversed(y_samples))
            points = [
                [
                    _clean(x_value),
                    _clean(y_value),
                    _clean(_bilinear(surface, x_value, y_value)),
                ]
                for y_value in y_line
            ]
            passes.append({"column": column_index, "points_mm": points})
            cut_length += _path_length(points, 3)
    cut_length = _clean(cut_length)
    tool_name = {
        "end_mill": "flat end mill",
        "ball_end_mill": "ball end mill",
        "bull_end_mill": "bull end mill",
    }[tool_type]
    tools = [
        {
            "id": "T1",
            "number": 1,
            "type": tool_type,
            "name": tool_name,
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
            "direction": direction,
            "tool_type": tool_type,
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
        "Machine validation includes declared limits, rapid-clearance, tool-reach, and configured rotary-rate checks; it is not full collision simulation, dynamics, or machine certification.",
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
            "direction": direction,
            "tool_type": tool_type,
            "sample_count": len(x_samples) * len(y_samples),
        },
        "tools": tools,
        "operations": operations,
        "estimated_cut_length_mm": cut_length,
        "checks": {
            "surface_grid_valid": True,
            "stepover_within_tool": True,
            "scan_direction_valid": True,
            "tool_type_valid": True,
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
        # Retract before indexing the rotary axis so the tool cannot drag or
        # collide with the part during an A-axis move.
        lines.append(f"G0 Z{_format(safe_z_mm)}")
        if current_angle is None or abs(hole["angle_deg"] - current_angle) > 1e-12:
            lines.append(f"G0 A{_format(hole['angle_deg'])}")
            current_angle = hole["angle_deg"]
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
        "Machine validation includes declared travel, rotary, feed, spindle, axes, tool-change limits, rapid-clearance, tool-reach, and configured rotary-rate checks; it is not full collision simulation, dynamics, or machine certification.",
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
        # Retract before indexing A/C so rotary motion occurs at safe height.
        lines.append(f"G0 Z{_format(safe_z_mm)}")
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
        "Machine validation includes declared travel, rotary, feed, spindle, axes, tool-change limits, rapid-clearance, tool-reach, and configured rotary-rate checks; it is not full collision simulation, dynamics, or machine certification.",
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


def _contour_5_axis_plan(
    validated: dict[str, Any],
    parameters: Any,
    machine: dict[str, Any],
    stem: str,
) -> tuple[dict[str, Any], str, dict[str, list[float]]]:
    if machine["axes"] != 5:
        raise ValueError(
            "contour_5_axis requires a machine profile with exactly 5 axes"
        )
    if machine["max_a_deg"] is None or machine["max_c_deg"] is None:
        raise ValueError(
            "contour_5_axis requires machine max_a_deg and max_c_deg rotary limits"
        )
    normalized = _normalize_contour_5_parameters(parameters)
    path = normalized["path"]
    tool_diameter_mm = normalized["tool_diameter_mm"]
    spindle_rpm = normalized["spindle_rpm"]
    feed_mm_min = normalized["feed_mm_min"]
    safe_z_mm = normalized["safe_z_mm"]
    max_a_deg = float(machine["max_a_deg"])
    max_c_deg = float(machine["max_c_deg"])
    angles_within_limits = all(
        abs(point["a_deg"]) <= max_a_deg and abs(point["c_deg"]) <= max_c_deg
        for point in path
    )
    operation_points = [
        {
            "x_mm": _clean(point["x_mm"]),
            "y_mm": _clean(point["y_mm"]),
            "z_mm": _clean(point["z_mm"]),
            "a_deg": _clean(point["a_deg"]),
            "c_deg": _clean(point["c_deg"]),
        }
        for point in path
    ]
    cut_length_mm = _clean(
        _path_length(
            [
                [point["x_mm"], point["y_mm"], point["z_mm"]]
                for point in operation_points
            ],
            3,
        )
    )
    tools = [
        {
            "id": "T1",
            "number": 1,
            "type": "ball_end_mill",
            "name": "5-axis ball end mill",
            "diameter_mm": _clean(tool_diameter_mm),
            "flutes": 2,
            "spindle_rpm": _clean(spindle_rpm),
            "feed_mm_min": _clean(feed_mm_min),
        }
    ]
    operations = [
        {
            "id": "contour_5_axis",
            "type": "contour_5_axis",
            "tool": "T1",
            "feed_mm_min": _clean(feed_mm_min),
            "points": operation_points,
            "cut_length_mm": cut_length_mm,
        }
    ]
    lines: list[str] = [
        "%",
        f"(AEROFORGE CAM {CAM_GENERATOR['version']})",
        f"(TEMPLATE: {validated['template']})",
        f"(PROCESS: {PROCESS_LABELS['contour_5_axis']})",
        "(UNITS: mm)",
        f"(PROVENANCE: {CAM_PROVENANCE})",
        "(WORK_ORIGIN: part XY datum at Z=0; X/Y/Z linear, A/C rotary degrees)",
        "G21",
        "G90",
        "G94",
        "G17",
        f"S{_format(spindle_rpm)} M3",
        f"G0 Z{_format(safe_z_mm)}",
        "(OP: contour_5_axis)",
    ]
    first = operation_points[0]
    lines.append(
        "G0 "
        f"X{_format(first['x_mm'])} Y{_format(first['y_mm'])} "
        f"A{_format(first['a_deg'])} C{_format(first['c_deg'])}"
    )
    lines.append(f"G1 Z{_format(first['z_mm'])} F{_format(feed_mm_min)}")
    for point in operation_points[1:]:
        lines.append(
            "G1 "
            f"X{_format(point['x_mm'])} Y{_format(point['y_mm'])} "
            f"Z{_format(point['z_mm'])} "
            f"A{_format(point['a_deg'])} C{_format(point['c_deg'])} "
            f"F{_format(feed_mm_min)}"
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
    xs = [point["x_mm"] for point in operation_points]
    ys = [point["y_mm"] for point in operation_points]
    zs = [point["z_mm"] for point in operation_points]
    geometry_bounds_mm = {
        "x": [_clean(min(xs)), _clean(max(xs))],
        "y": [_clean(min(ys)), _clean(max(ys))],
        "z": [_clean(min(zs)), _clean(max(zs))],
    }
    limitations = [
        "Deterministic simultaneous 5-axis contour starting plan interpolates linearly between supplied X/Y/Z/A/C poses; it is not a collision-checked, singularity-aware, or controller-certified 5-axis plan.",
        "Machine validation includes declared travel, rotary, feed, spindle, axes, tool-change limits, rapid-clearance, tool-reach, and configured rotary-rate checks; it is not full collision simulation, dynamics, or machine certification.",
        "Verify tooling, work holding, feeds, speeds, post-processor kinematics, and controller dialect before machining.",
    ]
    plan: dict[str, Any] = {
        "schema": CAM_PLAN_SCHEMA,
        "provenance": CAM_PROVENANCE,
        "generator": dict(CAM_GENERATOR),
        "template": validated["template"],
        "artifact_stem": stem,
        "process": PROCESS_LABELS["contour_5_axis"],
        "process_id": "contour_5_axis",
        "units": {"input": "m", "gcode": "mm"},
        "coordinate_system": {
            "name": "mill_xyz_ac_contour",
            "description": "X, Y, and Z are linear millimetres; A and C are rotary degrees interpolated along the contour.",
        },
        "machine": machine,
        "settings": {
            "tool_diameter_mm": _clean(tool_diameter_mm),
            "spindle_rpm": _clean(spindle_rpm),
            "feed_mm_min": _clean(feed_mm_min),
            "safe_z_mm": _clean(safe_z_mm),
            "point_count": len(operation_points),
        },
        "tools": tools,
        "operations": operations,
        "estimated_cut_length_mm": cut_length_mm,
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

    ``process`` must be ``turning``, ``surface_3d``, ``indexed_4_axis``,
    ``indexed_5_axis``, or ``contour_5_axis``. Files ``<stem>.gcode`` and ``cam-plan.json`` are
    written to ``outdir``. Stale copies are removed first. Validation errors
    raise before any passed artifact is written; post-build check failures
    write a ``passed: false`` plan and raise
    ``ValueError('CAM checks failed: ...')`` so a runner cannot publish the
    result.
    """
    if (
        isinstance(stem, str)
        and _SAFE_STEM.fullmatch(stem)
        and isinstance(outdir, (str, Path))
    ):
        _remove_stale(Path(outdir), stem)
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
    elif process == "indexed_5_axis":
        plan, gcode_text, geometry_bounds_mm = _indexed_5_axis_plan(
            validated, parameters, normalized_machine, stem
        )
    else:
        plan, gcode_text, geometry_bounds_mm = _contour_5_axis_plan(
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

    if process == "turning":
        rapid_check = _turning_rapid_clearance_check(
            plan, gcode_text, normalized_machine
        )
    else:
        bounds = _expected_bounds_mm(geometry_metadata)
        if bounds is None:
            rapid_check = {
                "checked": True,
                "passed": False,
                "required_z_mm": None,
                "violations": [
                    "geometry metadata has no valid expected_bounds_m for rapid-clearance validation"
                ],
            }
        else:
            required_clearance_z = _clean(
                bounds["z"][1] + float(normalized_machine["min_clearance_mm"])
            )
            rapid_check = _milling_rapid_clearance_check(
                gcode_text, required_clearance_z
            )
    reach_check = _tool_reach_check(
        process, plan, geometry_metadata, normalized_machine
    )
    rotary_rate_check = _simultaneous_rotary_rate_check(
        process, plan, normalized_machine
    )
    plan["toolpath_checks"] = {
        "rapid_clearance": rapid_check,
        "tool_reach": reach_check,
        "simultaneous_rotary_rate": rotary_rate_check,
    }
    plan["checks"]["rapid_clearance"] = bool(rapid_check["passed"])
    plan["checks"]["tool_reach"] = bool(reach_check["passed"])
    if process == "contour_5_axis":
        plan["checks"]["simultaneous_rotary_rate"] = bool(
            rotary_rate_check["passed"]
        )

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
