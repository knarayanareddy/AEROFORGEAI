"""Validated feature-tree, STEP-import, and assembly CAD workflows.

This module is original AeroForge code. It executes a small, explicit feature
language with CadQuery and never executes user-supplied code. All dimensions
are in metres. Requests are validated before the CAD kernel is called and any
kernel failure fails closed with a clear error.

Feature language (features are executed in order):
- Base primitives: box, cylinder, sphere, cone, torus, extrude, revolve, sweep,
  loft. A later base feature is joined to the current solid with a union.
- Optional ``translate_m`` / ``rotate_deg`` on base features.
- ``hole`` cuts a blind or through cylindrical hole from the current solid at
  ``position_m`` along a signed X, Y, or Z axis.
- ``fillet`` and ``chamfer`` modifiers applied to all edges of the current solid.
- ``shell`` hollows the current solid inward with optional ``open_face``.
- ``mirror`` reflects the current solid across an origin plane (xy, xz, yz),
  optionally keeping the original and unioning the mirrored copy.
- ``linear_pattern`` unions translated copies along a normalised direction.
- ``circular_pattern`` unions rotated copies around an origin axis.
- ``boolean`` with operation union|cut|intersect and an inline base ``tool``.
- ``translate`` and ``rotate`` transforms applied to the current solid.

Assemblies support optional deterministic ``mates`` (coincident or distance)
that adjust component translations after their initial placement. Mates are
resolved in dependency order and must not form a cycle.
"""
from __future__ import annotations

import base64
import binascii
import copy as _copy_module
import hashlib
import math
import re
import tempfile
from pathlib import Path
from typing import Any

GENERAL_TEMPLATES = ("general-3d", "step-import-3d", "assembly-3d")
MAX_FEATURES = 24
MAX_COMPONENTS = 12
MAX_MATES = 24
MAX_POLYGON_POINTS = 64
MAX_STEP_BYTES = 2_000_000
MIN_DIMENSION_M = 0.0001
MAX_DIMENSION_M = 10.0
MAX_TRANSLATE_M = 20.0
MAX_ANGLE_DEG = 360.0
MAX_LOFT_SECTIONS = 8
MAX_SWEEP_PATH_POINTS = 24
MAX_PATTERN_COUNT = 24

_PRIMITIVE_TYPES = ("box", "cylinder", "sphere", "cone", "torus", "extrude")
_SWEEP_TRANSITIONS = ("right", "transformed")
_SHELL_FACE_SELECTORS = {
    "top": ">Z",
    "bottom": "<Z",
    "front": "<Y",
    "back": ">Y",
    "left": "<X",
    "right": ">X",
    "none": None,
}
_BASE_TYPES = _PRIMITIVE_TYPES + ("revolve", "sweep", "loft")
_ALL_FEATURE_TYPES = _BASE_TYPES + (
    "hole",
    "fillet",
    "chamfer",
    "shell",
    "mirror",
    "linear_pattern",
    "circular_pattern",
    "boolean",
    "translate",
    "rotate",
)
_MIRROR_PLANES = ("xy", "xz", "yz")
_PATTERN_AXES = ("x", "y", "z")
_HOLE_AXES = ("x", "y", "z")
_HOLE_DIRECTIONS = ("positive", "negative")
_MATE_TYPES = ("coincident", "distance", "angle")
_MATE_AXES = ("x", "y", "z")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,31}$")


def _clean(value: float) -> float:
    number = float(value)
    return 0.0 if abs(number) < 1e-15 else number


def _require_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def _check_keys(
    mapping: dict[str, Any],
    *,
    required: set[str],
    optional: set[str],
    context: str,
) -> None:
    keys = set(mapping)
    missing = sorted(required - keys)
    extra = sorted(keys - required - optional)
    if missing:
        raise ValueError(f"{context} is missing required fields: {', '.join(missing)}")
    if extra:
        raise ValueError(f"{context} has unexpected fields: {', '.join(extra)}")


def _number(
    value: Any,
    label: str,
    *,
    low: float,
    high: float,
    low_inclusive: bool = True,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number")
    low_ok = number >= low if low_inclusive else number > low
    if not (low_ok and number <= high):
        left = "[" if low_inclusive else "("
        raise ValueError(f"{label} is outside the allowed range {left}{low}, {high}]")
    return number


def _whole_number(value: Any, label: str, *, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a whole number")
    number = float(value)
    if not math.isfinite(number) or not number.is_integer():
        raise ValueError(f"{label} must be a whole number")
    whole = int(number)
    if not low <= whole <= high:
        raise ValueError(f"{label} is outside the allowed range [{low}, {high}]")
    return whole


def _dimension(value: Any, label: str) -> float:
    return _number(value, label, low=MIN_DIMENSION_M, high=MAX_DIMENSION_M)


def _vector3(
    value: Any,
    label: str,
    *,
    low: float,
    high: float,
) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{label} must be a list of three finite numbers")
    return [
        _number(component, f"{label}[{index}]", low=low, high=high)
        for index, component in enumerate(value)
    ]


def _safe_name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{label} must be a short safe name without leading or trailing spaces")
    if len(value) > 32 or not _SAFE_NAME.fullmatch(value) or ".." in value:
        raise ValueError(
            f"{label} must match letters, digits, spaces, underscores, or hyphens and be at most 32 characters"
        )
    return value


def _polygon_points(
    value: Any,
    label: str,
    *,
    low: float = -MAX_DIMENSION_M,
    high: float = MAX_DIMENSION_M,
) -> list[list[float]]:
    if not isinstance(value, (list, tuple)) or not 3 <= len(value) <= MAX_POLYGON_POINTS:
        raise ValueError(f"{label} must contain 3 to {MAX_POLYGON_POINTS} points")
    points: list[list[float]] = []
    for index, point in enumerate(value):
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError(f"{label}[{index}] must be [x, y]")
        points.append(
            [
                _number(
                    coordinate,
                    f"{label}[{index}][{axis}]",
                    low=low,
                    high=high,
                )
                for axis, coordinate in enumerate(point)
            ]
        )
    for first in range(len(points)):
        for second in range(first + 1, len(points)):
            if math.dist(points[first], points[second]) <= 1e-12:
                raise ValueError(f"{label} must not contain repeated points")
    area_twice = 0.0
    for index, point in enumerate(points):
        next_point = points[(index + 1) % len(points)]
        area_twice += point[0] * next_point[1] - next_point[0] * point[1]
    if abs(area_twice) < 1e-12:
        raise ValueError(f"{label} must enclose a non-zero area")

    def _cross(
        origin: list[float], first: list[float], second: list[float]
    ) -> float:
        return (first[0] - origin[0]) * (second[1] - origin[1]) - (
            first[1] - origin[1]
        ) * (second[0] - origin[0])

    def _on_segment(
        start: list[float], end: list[float], point: list[float]
    ) -> bool:
        return (
            abs(_cross(start, end, point)) <= 1e-12
            and min(start[0], end[0]) - 1e-12 <= point[0] <= max(start[0], end[0]) + 1e-12
            and min(start[1], end[1]) - 1e-12 <= point[1] <= max(start[1], end[1]) + 1e-12
        )

    count = len(points)
    for first in range(count):
        a = points[first]
        b = points[(first + 1) % count]
        for second in range(first + 1, count):
            if second == first or (second + 1) % count == first or (first + 1) % count == second:
                continue
            c = points[second]
            d = points[(second + 1) % count]
            ab_c = _cross(a, b, c)
            ab_d = _cross(a, b, d)
            cd_a = _cross(c, d, a)
            cd_b = _cross(c, d, b)
            proper = (
                (ab_c > 1e-12 and ab_d < -1e-12) or (ab_c < -1e-12 and ab_d > 1e-12)
            ) and (
                (cd_a > 1e-12 and cd_b < -1e-12) or (cd_a < -1e-12 and cd_b > 1e-12)
            )
            touching = (
                (abs(ab_c) <= 1e-12 and _on_segment(a, b, c))
                or (abs(ab_d) <= 1e-12 and _on_segment(a, b, d))
                or (abs(cd_a) <= 1e-12 and _on_segment(c, d, a))
                or (abs(cd_b) <= 1e-12 and _on_segment(c, d, b))
            )
            if proper or touching:
                raise ValueError(f"{label} must be a simple non-self-intersecting polygon")
    return points


def _with_optional_transform(
    raw: dict[str, Any], normalized: dict[str, Any], context: str
) -> dict[str, Any]:
    if "translate_m" in raw:
        normalized["translate_m"] = _vector3(
            raw["translate_m"],
            f"{context}.translate_m",
            low=-MAX_TRANSLATE_M,
            high=MAX_TRANSLATE_M,
        )
    if "rotate_deg" in raw:
        normalized["rotate_deg"] = _vector3(
            raw["rotate_deg"],
            f"{context}.rotate_deg",
            low=-MAX_ANGLE_DEG,
            high=MAX_ANGLE_DEG,
        )
    return normalized


def _normalize_extrude(feature: dict[str, Any], context: str) -> dict[str, Any]:
    shape = feature.get("shape")
    if shape not in ("rectangle", "circle", "polygon"):
        raise ValueError(f"{context}: extrude shape must be rectangle, circle, or polygon")
    if shape == "rectangle":
        _check_keys(
            feature,
            required={"type", "shape", "height_m", "width_m", "depth_m"},
            optional={"translate_m", "rotate_deg"},
            context=context,
        )
        normalized: dict[str, Any] = {
            "type": "extrude",
            "shape": "rectangle",
            "height_m": _dimension(feature["height_m"], f"{context}.height_m"),
            "width_m": _dimension(feature["width_m"], f"{context}.width_m"),
            "depth_m": _dimension(feature["depth_m"], f"{context}.depth_m"),
        }
    elif shape == "circle":
        _check_keys(
            feature,
            required={"type", "shape", "height_m", "radius_m"},
            optional={"translate_m", "rotate_deg"},
            context=context,
        )
        normalized = {
            "type": "extrude",
            "shape": "circle",
            "height_m": _dimension(feature["height_m"], f"{context}.height_m"),
            "radius_m": _dimension(feature["radius_m"], f"{context}.radius_m"),
        }
    else:
        _check_keys(
            feature,
            required={"type", "shape", "height_m", "points_m"},
            optional={"translate_m", "rotate_deg"},
            context=context,
        )
        points = feature["points_m"]
        if (
            not isinstance(points, (list, tuple))
            or not 3 <= len(points) <= MAX_POLYGON_POINTS
        ):
            raise ValueError(
                f"{context}.points_m must contain 3 to {MAX_POLYGON_POINTS} points"
            )
        normalized = {
            "type": "extrude",
            "shape": "polygon",
            "height_m": _dimension(feature["height_m"], f"{context}.height_m"),
            "points_m": _polygon_points(points, f"{context}.points_m"),
        }
    return _with_optional_transform(feature, normalized, context)


def _normalize_primitive(feature: Any, context: str) -> dict[str, Any]:
    raw = _require_object(feature, context)
    feature_type = raw.get("type")
    if feature_type not in _PRIMITIVE_TYPES:
        allowed = ", ".join(_PRIMITIVE_TYPES)
        raise ValueError(f"{context}: base primitive type must be one of {allowed}")
    if feature_type == "box":
        _check_keys(
            raw,
            required={"type", "length_m", "width_m", "height_m"},
            optional={"translate_m", "rotate_deg"},
            context=context,
        )
        normalized: dict[str, Any] = {
            "type": "box",
            "length_m": _dimension(raw["length_m"], f"{context}.length_m"),
            "width_m": _dimension(raw["width_m"], f"{context}.width_m"),
            "height_m": _dimension(raw["height_m"], f"{context}.height_m"),
        }
    elif feature_type == "cylinder":
        _check_keys(
            raw,
            required={"type", "radius_m", "height_m"},
            optional={"translate_m", "rotate_deg"},
            context=context,
        )
        normalized = {
            "type": "cylinder",
            "radius_m": _dimension(raw["radius_m"], f"{context}.radius_m"),
            "height_m": _dimension(raw["height_m"], f"{context}.height_m"),
        }
    elif feature_type == "sphere":
        _check_keys(
            raw,
            required={"type", "radius_m"},
            optional={"translate_m", "rotate_deg"},
            context=context,
        )
        normalized = {
            "type": "sphere",
            "radius_m": _dimension(raw["radius_m"], f"{context}.radius_m"),
        }
    elif feature_type == "cone":
        _check_keys(
            raw,
            required={"type", "bottom_radius_m", "top_radius_m", "height_m"},
            optional={"translate_m", "rotate_deg"},
            context=context,
        )
        bottom_radius = _dimension(raw["bottom_radius_m"], f"{context}.bottom_radius_m")
        top_radius = _number(
            raw["top_radius_m"],
            f"{context}.top_radius_m",
            low=0.0,
            high=MAX_DIMENSION_M,
        )
        if abs(bottom_radius - top_radius) < 1e-12:
            raise ValueError(f"{context}: cone radii must differ")
        normalized = {
            "type": "cone",
            "bottom_radius_m": bottom_radius,
            "top_radius_m": top_radius,
            "height_m": _dimension(raw["height_m"], f"{context}.height_m"),
        }
    elif feature_type == "torus":
        _check_keys(
            raw,
            required={"type", "major_radius_m", "minor_radius_m"},
            optional={"translate_m", "rotate_deg"},
            context=context,
        )
        major_radius = _dimension(raw["major_radius_m"], f"{context}.major_radius_m")
        minor_radius = _dimension(raw["minor_radius_m"], f"{context}.minor_radius_m")
        if major_radius <= minor_radius:
            raise ValueError(
                f"{context}: major_radius_m must be greater than minor_radius_m"
            )
        normalized = {
            "type": "torus",
            "major_radius_m": major_radius,
            "minor_radius_m": minor_radius,
        }
    else:
        return _normalize_extrude(raw, context)
    return _with_optional_transform(raw, normalized, context)


def _normalize_profile(value: Any, context: str) -> dict[str, Any]:
    raw = _require_object(value, context)
    shape = raw.get("shape")
    if shape == "circle":
        _check_keys(raw, required={"shape", "radius_m"}, optional=set(), context=context)
        return {
            "shape": "circle",
            "radius_m": _dimension(raw["radius_m"], f"{context}.radius_m"),
        }
    if shape == "rectangle":
        _check_keys(
            raw,
            required={"shape", "width_m", "height_m"},
            optional=set(),
            context=context,
        )
        return {
            "shape": "rectangle",
            "width_m": _dimension(raw["width_m"], f"{context}.width_m"),
            "height_m": _dimension(raw["height_m"], f"{context}.height_m"),
        }
    if shape == "polygon":
        _check_keys(raw, required={"shape", "points_m"}, optional=set(), context=context)
        return {
            "shape": "polygon",
            "points_m": _polygon_points(raw["points_m"], f"{context}.points_m"),
        }
    raise ValueError(f"{context}.shape must be circle, rectangle, or polygon")


def _normalize_revolve(raw: dict[str, Any], context: str) -> dict[str, Any]:
    _check_keys(
        raw,
        required={"type", "points_m", "angle_deg"},
        optional={"translate_m", "rotate_deg"},
        context=context,
    )
    raw_points = raw["points_m"]
    if (
        not isinstance(raw_points, (list, tuple))
        or not 3 <= len(raw_points) <= MAX_POLYGON_POINTS
    ):
        raise ValueError(
            f"{context}.points_m must contain 3 to {MAX_POLYGON_POINTS} [radius_m, axial_m] points"
        )
    points: list[list[float]] = []
    for index, point in enumerate(raw_points):
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError(f"{context}.points_m[{index}] must be [radius_m, axial_m]")
        radius = _number(
            point[0], f"{context}.points_m[{index}][0]", low=0.0, high=MAX_DIMENSION_M
        )
        axial = _number(
            point[1],
            f"{context}.points_m[{index}][1]",
            low=-MAX_DIMENSION_M,
            high=MAX_DIMENSION_M,
        )
        points.append([radius, axial])
    area_twice = 0.0
    for index, point in enumerate(points):
        next_point = points[(index + 1) % len(points)]
        area_twice += point[0] * next_point[1] - next_point[0] * point[1]
    if abs(area_twice) < 1e-12:
        raise ValueError(f"{context}.points_m must enclose a non-zero area")
    angle = _number(
        raw["angle_deg"],
        f"{context}.angle_deg",
        low=0.0,
        high=MAX_ANGLE_DEG,
        low_inclusive=False,
    )
    normalized = {"type": "revolve", "points_m": points, "angle_deg": angle}
    return _with_optional_transform(raw, normalized, context)


def _normalize_sweep(raw: dict[str, Any], context: str) -> dict[str, Any]:
    _check_keys(
        raw,
        required={"type", "path_m", "profile"},
        optional={"transition", "translate_m", "rotate_deg"},
        context=context,
    )
    raw_path = raw["path_m"]
    if (
        not isinstance(raw_path, (list, tuple))
        or not 2 <= len(raw_path) <= MAX_SWEEP_PATH_POINTS
    ):
        raise ValueError(
            f"{context}.path_m must contain 2 to {MAX_SWEEP_PATH_POINTS} [x_m, y_m, z_m] points"
        )
    path = [
        _vector3(
            point,
            f"{context}.path_m[{index}]",
            low=-MAX_TRANSLATE_M,
            high=MAX_TRANSLATE_M,
        )
        for index, point in enumerate(raw_path)
    ]
    for index in range(1, len(path)):
        if math.dist(path[index - 1], path[index]) <= 1e-9:
            raise ValueError(f"{context}.path_m must not contain repeated consecutive points")
    transition = raw.get("transition", "right")
    if not isinstance(transition, str) or transition not in _SWEEP_TRANSITIONS:
        raise ValueError(
            f"{context}.transition must be one of {', '.join(_SWEEP_TRANSITIONS)}"
        )
    normalized = {
        "type": "sweep",
        "path_m": path,
        "profile": _normalize_profile(raw["profile"], f"{context}.profile"),
        "transition": transition,
    }
    return _with_optional_transform(raw, normalized, context)


def _normalize_loft(raw: dict[str, Any], context: str) -> dict[str, Any]:
    _check_keys(
        raw,
        required={"type", "sections"},
        optional={"ruled", "translate_m", "rotate_deg"},
        context=context,
    )
    raw_sections = raw["sections"]
    if (
        not isinstance(raw_sections, (list, tuple))
        or not 2 <= len(raw_sections) <= MAX_LOFT_SECTIONS
    ):
        raise ValueError(
            f"{context}.sections must contain 2 to {MAX_LOFT_SECTIONS} sections"
        )
    sections: list[dict[str, Any]] = []
    for index, item in enumerate(raw_sections):
        label = f"{context}.sections[{index}]"
        section = _require_object(item, label)
        shape = section.get("shape")
        if shape == "circle":
            _check_keys(
                section,
                required={"shape", "z_m", "radius_m"},
                optional=set(),
                context=label,
            )
            base: dict[str, Any] = {
                "shape": "circle",
                "radius_m": _dimension(section["radius_m"], f"{label}.radius_m"),
            }
        elif shape == "rectangle":
            _check_keys(
                section,
                required={"shape", "z_m", "width_m", "height_m"},
                optional=set(),
                context=label,
            )
            base = {
                "shape": "rectangle",
                "width_m": _dimension(section["width_m"], f"{label}.width_m"),
                "height_m": _dimension(section["height_m"], f"{label}.height_m"),
            }
        elif shape == "polygon":
            _check_keys(
                section,
                required={"shape", "z_m", "points_m"},
                optional=set(),
                context=label,
            )
            base = {
                "shape": "polygon",
                "points_m": _polygon_points(section["points_m"], f"{label}.points_m"),
            }
        else:
            raise ValueError(f"{label}.shape must be circle, rectangle, or polygon")
        base["z_m"] = _number(
            section["z_m"], f"{label}.z_m", low=-MAX_TRANSLATE_M, high=MAX_TRANSLATE_M
        )
        sections.append(base)
    sections.sort(key=lambda item: item["z_m"])
    for index in range(1, len(sections)):
        if sections[index]["z_m"] - sections[index - 1]["z_m"] <= 1e-9:
            raise ValueError(f"{context}.sections z_m values must be distinct")
    ruled = raw.get("ruled", False)
    if not isinstance(ruled, bool):
        raise ValueError(f"{context}.ruled must be true or false")
    normalized = {"type": "loft", "sections": sections, "ruled": ruled}
    return _with_optional_transform(raw, normalized, context)


def _normalize_shell(raw: dict[str, Any], context: str) -> dict[str, Any]:
    _check_keys(
        raw,
        required={"type", "thickness_m"},
        optional={"open_face"},
        context=context,
    )
    open_face = raw.get("open_face", "top")
    if not isinstance(open_face, str) or open_face not in _SHELL_FACE_SELECTORS:
        raise ValueError(
            f"{context}.open_face must be one of {', '.join(_SHELL_FACE_SELECTORS)}"
        )
    return {
        "type": "shell",
        "thickness_m": _dimension(raw["thickness_m"], f"{context}.thickness_m"),
        "open_face": open_face,
    }


def _normalize_base_feature(raw: Any, context: str) -> dict[str, Any]:
    feature = _require_object(raw, context)
    feature_type = feature.get("type")
    if feature_type in _PRIMITIVE_TYPES:
        return _normalize_primitive(feature, context)
    if feature_type == "revolve":
        return _normalize_revolve(feature, context)
    if feature_type == "sweep":
        return _normalize_sweep(feature, context)
    if feature_type == "loft":
        return _normalize_loft(feature, context)
    raise ValueError(
        f"{context}: base primitive type must be one of {', '.join(_BASE_TYPES)}"
    )


def _normalize_hole(raw: dict[str, Any], context: str) -> dict[str, Any]:
    _check_keys(
        raw,
        required={"type", "diameter_m", "position_m"},
        optional={"axis", "direction", "depth_m", "through"},
        context=context,
    )
    diameter = _dimension(raw["diameter_m"], f"{context}.diameter_m")
    position = _vector3(
        raw["position_m"],
        f"{context}.position_m",
        low=-MAX_TRANSLATE_M,
        high=MAX_TRANSLATE_M,
    )
    axis = raw.get("axis", "z")
    if not isinstance(axis, str) or axis not in _HOLE_AXES:
        raise ValueError(f"{context}.axis must be one of {', '.join(_HOLE_AXES)}")
    direction = raw.get("direction", "negative")
    if not isinstance(direction, str) or direction not in _HOLE_DIRECTIONS:
        raise ValueError(
            f"{context}.direction must be one of {', '.join(_HOLE_DIRECTIONS)}"
        )
    through = raw.get("through", False)
    if not isinstance(through, bool):
        raise ValueError(f"{context}.through must be true or false")
    if through:
        if "depth_m" in raw:
            raise ValueError(f"{context}.depth_m must be omitted when through is true")
        depth: float | None = None
    else:
        if "depth_m" not in raw:
            raise ValueError(f"{context}.depth_m is required when through is false")
        depth = _dimension(raw["depth_m"], f"{context}.depth_m")
    normalized: dict[str, Any] = {
        "type": "hole",
        "diameter_m": diameter,
        "position_m": position,
        "axis": axis,
        "direction": direction,
        "through": through,
    }
    if depth is not None:
        normalized["depth_m"] = depth
    return normalized


def _normalize_feature(feature: Any, index: int) -> dict[str, Any]:
    context = f"features[{index}]"
    raw = _require_object(feature, context)
    feature_type = raw.get("type")
    if not isinstance(feature_type, str) or feature_type not in _ALL_FEATURE_TYPES:
        raise ValueError(f"{context}: unknown feature type {feature_type!r}")
    if feature_type in _BASE_TYPES:
        return _normalize_base_feature(raw, context)
    if feature_type == "hole":
        return _normalize_hole(raw, context)
    if feature_type == "shell":
        return _normalize_shell(raw, context)
    if feature_type == "fillet":
        _check_keys(
            raw,
            required={"type", "radius_m"},
            optional=set(),
            context=context,
        )
        return {
            "type": "fillet",
            "radius_m": _dimension(raw["radius_m"], f"{context}.radius_m"),
        }
    if feature_type == "chamfer":
        _check_keys(
            raw,
            required={"type", "distance_m"},
            optional=set(),
            context=context,
        )
        return {
            "type": "chamfer",
            "distance_m": _dimension(raw["distance_m"], f"{context}.distance_m"),
        }
    if feature_type == "mirror":
        _check_keys(
            raw,
            required={"type", "plane"},
            optional={"keep_original"},
            context=context,
        )
        plane = raw["plane"]
        if not isinstance(plane, str) or plane not in _MIRROR_PLANES:
            raise ValueError(
                f"{context}.plane must be one of {', '.join(_MIRROR_PLANES)}"
            )
        keep_original = raw.get("keep_original", True)
        if not isinstance(keep_original, bool):
            raise ValueError(f"{context}.keep_original must be true or false")
        return {"type": "mirror", "plane": plane, "keep_original": keep_original}
    if feature_type == "linear_pattern":
        _check_keys(
            raw,
            required={"type", "direction", "spacing_m", "count"},
            optional=set(),
            context=context,
        )
        direction = _vector3(
            raw["direction"],
            f"{context}.direction",
            low=-MAX_TRANSLATE_M,
            high=MAX_TRANSLATE_M,
        )
        length = math.sqrt(sum(value * value for value in direction))
        if length <= 1e-12:
            raise ValueError(f"{context}.direction must be a non-zero vector")
        spacing = _number(
            raw["spacing_m"],
            f"{context}.spacing_m",
            low=0.0,
            high=MAX_TRANSLATE_M,
            low_inclusive=False,
        )
        count = _whole_number(
            raw["count"],
            f"{context}.count",
            low=2,
            high=MAX_PATTERN_COUNT,
        )
        return {
            "type": "linear_pattern",
            "direction": [value / length for value in direction],
            "spacing_m": spacing,
            "count": count,
        }
    if feature_type == "circular_pattern":
        _check_keys(
            raw,
            required={"type", "axis", "count"},
            optional={"angle_deg"},
            context=context,
        )
        axis = raw["axis"]
        if not isinstance(axis, str) or axis not in _PATTERN_AXES:
            raise ValueError(
                f"{context}.axis must be one of {', '.join(_PATTERN_AXES)}"
            )
        count = _whole_number(
            raw["count"],
            f"{context}.count",
            low=2,
            high=MAX_PATTERN_COUNT,
        )
        angle = _number(
            raw.get("angle_deg", 360.0),
            f"{context}.angle_deg",
            low=0.0,
            high=MAX_ANGLE_DEG,
            low_inclusive=False,
        )
        return {
            "type": "circular_pattern",
            "axis": axis,
            "count": count,
            "angle_deg": angle,
        }
    if feature_type == "boolean":
        _check_keys(
            raw,
            required={"type", "operation", "tool"},
            optional=set(),
            context=context,
        )
        operation = raw["operation"]
        if operation not in ("union", "cut", "intersect"):
            raise ValueError(f"{context}: boolean operation must be union, cut, or intersect")
        tool = _normalize_base_feature(raw["tool"], f"{context}.tool")
        return {"type": "boolean", "operation": operation, "tool": tool}
    if feature_type == "translate":
        _check_keys(
            raw,
            required={"type", "vector_m"},
            optional=set(),
            context=context,
        )
        return {
            "type": "translate",
            "vector_m": _vector3(
                raw["vector_m"],
                f"{context}.vector_m",
                low=-MAX_TRANSLATE_M,
                high=MAX_TRANSLATE_M,
            ),
        }
    if feature_type == "rotate":
        _check_keys(
            raw,
            required={"type", "angles_deg"},
            optional=set(),
            context=context,
        )
        return {
            "type": "rotate",
            "angles_deg": _vector3(
                raw["angles_deg"],
                f"{context}.angles_deg",
                low=-MAX_ANGLE_DEG,
                high=MAX_ANGLE_DEG,
            ),
        }
    raise ValueError(f"{context}: unsupported feature type {feature_type!r}")


def _normalize_features(value: Any, context: str) -> list[dict[str, Any]]:
    if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= MAX_FEATURES:
        raise ValueError(f"{context} must contain 1 to {MAX_FEATURES} features")
    features = [_normalize_feature(item, index) for index, item in enumerate(value)]
    if features[0]["type"] not in _BASE_TYPES:
        raise ValueError(f"{context}[0] must be a base primitive")
    return features


def _decode_step_base64(raw_value: Any, *, context: str = "step_base64") -> tuple[str, bytes]:
    if not isinstance(raw_value, str):
        raise ValueError(f"{context} must be a base64 string")
    encoded = "".join(raw_value.split())
    if not encoded:
        raise ValueError(f"{context} must not be empty")
    if len(encoded) > ((MAX_STEP_BYTES * 4) // 3) + 8:
        raise ValueError(f"{context} exceeds the {MAX_STEP_BYTES} byte STEP limit")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"{context} is not valid base64") from exc
    if not data:
        raise ValueError(f"{context} decoded to an empty STEP file")
    if len(data) > MAX_STEP_BYTES:
        raise ValueError(f"{context} exceeds the {MAX_STEP_BYTES} byte STEP limit")
    if b"\x00" in data:
        raise ValueError(f"{context} decoded STEP contains NUL bytes")
    start = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    if not start.lstrip().startswith(b"ISO-10303-21;"):
        raise ValueError(f"{context} decoded data is not an ISO-10303-21 STEP file")
    if b"END-ISO-10303-21;" not in data[-4096:]:
        raise ValueError(f"{context} decoded STEP is missing the END-ISO-10303-21 terminator")
    return encoded, data


def decode_step_bytes(parameters: dict[str, Any]) -> bytes:
    """Strictly decode validated step-import parameters."""
    _, data = _decode_step_base64(parameters["step_base64"])
    return data


def _normalize_mates(
    raw_mates: Any, component_names: list[str], context: str
) -> list[dict[str, Any]]:
    if not isinstance(raw_mates, (list, tuple)) or not 1 <= len(raw_mates) <= MAX_MATES:
        raise ValueError(f"{context} must contain 1 to {MAX_MATES} mates")
    known_names = set(component_names)
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(raw_mates):
        label = f"{context}[{index}]"
        raw = _require_object(item, label)
        _check_keys(
            raw,
            required={"type", "component", "target"},
            optional={
                "component_point_m",
                "target_point_m",
                "axis",
                "offset_m",
                "angle_deg",
            },
            context=label,
        )
        mate_type = raw["type"]
        if not isinstance(mate_type, str) or mate_type not in _MATE_TYPES:
            raise ValueError(f"{label}.type must be one of {', '.join(_MATE_TYPES)}")
        component = raw["component"]
        target = raw["target"]
        if not isinstance(component, str) or component not in known_names:
            raise ValueError(f"{label}.component must name an existing component")
        if not isinstance(target, str) or target not in known_names:
            raise ValueError(f"{label}.target must name an existing component")
        if component == target:
            raise ValueError(f"{label}: component and target must differ")
        if mate_type == "angle":
            forbidden = sorted(
                set(raw) & {"component_point_m", "target_point_m", "offset_m"}
            )
            if forbidden:
                raise ValueError(
                    f"{label}: angle mates must not set {', '.join(forbidden)}"
                )
            if "axis" not in raw or "angle_deg" not in raw:
                raise ValueError(f"{label}: angle mates require axis and angle_deg")
            axis = raw["axis"]
            if not isinstance(axis, str) or axis not in _MATE_AXES:
                raise ValueError(
                    f"{label}.axis must be one of {', '.join(_MATE_AXES)}"
                )
            angle_deg = _number(
                raw["angle_deg"],
                f"{label}.angle_deg",
                low=-MAX_ANGLE_DEG,
                high=MAX_ANGLE_DEG,
            )
            normalized.append(
                {
                    "type": "angle",
                    "component": component,
                    "target": target,
                    "axis": axis,
                    "angle_deg": angle_deg,
                }
            )
            continue
        component_point = _vector3(
            raw["component_point_m"] if "component_point_m" in raw else [0.0, 0.0, 0.0],
            f"{label}.component_point_m",
            low=-MAX_TRANSLATE_M,
            high=MAX_TRANSLATE_M,
        )
        target_point = _vector3(
            raw["target_point_m"] if "target_point_m" in raw else [0.0, 0.0, 0.0],
            f"{label}.target_point_m",
            low=-MAX_TRANSLATE_M,
            high=MAX_TRANSLATE_M,
        )
        mate: dict[str, Any] = {
            "type": mate_type,
            "component": component,
            "target": target,
            "component_point_m": component_point,
            "target_point_m": target_point,
        }
        if mate_type == "coincident":
            if "axis" in raw or "offset_m" in raw or "angle_deg" in raw:
                raise ValueError(
                    f"{label}: coincident mates must not set axis, offset_m, or angle_deg"
                )
        else:
            if "angle_deg" in raw:
                raise ValueError(f"{label}: distance mates must not set angle_deg")
            if "axis" not in raw or "offset_m" not in raw:
                raise ValueError(f"{label}: distance mates require axis and offset_m")
            axis = _vector3(
                raw["axis"],
                f"{label}.axis",
                low=-MAX_TRANSLATE_M,
                high=MAX_TRANSLATE_M,
            )
            length = math.sqrt(sum(value * value for value in axis))
            if length <= 1e-12:
                raise ValueError(f"{label}.axis must be a non-zero vector")
            mate["axis"] = [value / length for value in axis]
            mate["offset_m"] = _number(
                raw["offset_m"],
                f"{label}.offset_m",
                low=-MAX_TRANSLATE_M,
                high=MAX_TRANSLATE_M,
            )
        normalized.append(mate)
    by_component: dict[str, list[str]] = {name: [] for name in component_names}
    for mate in normalized:
        by_component[mate["component"]].append(mate["target"])
    state = {name: 0 for name in component_names}

    def visit(name: str) -> None:
        current = state[name]
        if current == 1:
            raise ValueError(f"{context} must not contain a dependency cycle")
        if current == 2:
            return
        state[name] = 1
        for target_name in by_component[name]:
            visit(target_name)
        state[name] = 2

    for name in component_names:
        visit(name)
    return normalized


def _matmul(left: list[list[float]], right: list[list[float]]) -> list[list[float]]:
    return [
        [
            sum(left[row][k] * right[k][column] for k in range(3))
            for column in range(3)
        ]
        for row in range(3)
    ]


def _matvec(matrix: list[list[float]], vector: list[float]) -> list[float]:
    return [
        sum(matrix[row][column] * vector[column] for column in range(3))
        for row in range(3)
    ]


def _rotation_matrix(rotation_deg: list[float]) -> list[list[float]]:
    rx, ry, rz = (math.radians(float(value)) for value in rotation_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    rot_x = [[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]]
    rot_y = [[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]]
    rot_z = [[cz, -sz, 0.0], [sz, cz, 0.0], [0.0, 0.0, 1.0]]
    return _matmul(rot_z, _matmul(rot_y, rot_x))


def _axis_rotation_matrix(axis: str, angle_deg: float) -> list[list[float]]:
    angle = math.radians(float(angle_deg))
    cosine, sine = math.cos(angle), math.sin(angle)
    if axis == "x":
        return [[1.0, 0.0, 0.0], [0.0, cosine, -sine], [0.0, sine, cosine]]
    if axis == "y":
        return [[cosine, 0.0, sine], [0.0, 1.0, 0.0], [-sine, 0.0, cosine]]
    if axis == "z":
        return [[cosine, -sine, 0.0], [sine, cosine, 0.0], [0.0, 0.0, 1.0]]
    raise ValueError(f"unsupported rotation axis: {axis!r}")


def _rotation_deg_from_matrix(matrix: list[list[float]]) -> list[float]:
    """Return canonical XYZ Euler degrees for ``Rz * Ry * Rx == matrix``.

    Angles are normalised to (-180, 180]. Gimbal lock uses rx=0, which still
    reproduces the same orientation. This matches CadQuery's sequential
    X-then-Y-then-Z rotation in ``_apply_transform``.
    """
    if (
        len(matrix) != 3
        or any(len(row) != 3 for row in matrix)
        or not all(math.isfinite(float(value)) for row in matrix for value in row)
    ):
        raise ValueError("rotation matrix must be a finite 3x3 matrix")
    sy = max(-1.0, min(1.0, -float(matrix[2][0])))
    ry = math.asin(sy)
    cy = math.cos(ry)
    if abs(cy) > 1e-9:
        rx = math.atan2(float(matrix[2][1]), float(matrix[2][2]))
        rz = math.atan2(float(matrix[1][0]), float(matrix[0][0]))
    elif sy > 0.0:
        rx = 0.0
        rz = -math.atan2(float(matrix[0][1]), float(matrix[0][2]))
    else:
        rx = 0.0
        rz = math.atan2(-float(matrix[0][1]), -float(matrix[0][2]))

    def normalize(radians: float) -> float:
        degrees = math.degrees(radians)
        degrees = ((degrees + 180.0) % 360.0) - 180.0
        if abs(degrees + 180.0) < 1e-9:
            degrees = 180.0
        return _clean(degrees)

    return [normalize(rx), normalize(ry), normalize(rz)]


def _resolve_assembly_mates(
    components: list[dict[str, Any]], mates: list[dict[str, Any]]
) -> tuple[dict[str, dict[str, list[float]]], list[dict[str, Any]]]:
    placements: dict[str, dict[str, list[float]]] = {
        component["name"]: {
            "translation_m": [
                float(value) for value in component.get("translation_m", [0.0, 0.0, 0.0])
            ],
            "rotation_deg": [
                float(value) for value in component.get("rotation_deg", [0.0, 0.0, 0.0])
            ],
        }
        for component in components
    }
    mates_by_component: dict[str, list[dict[str, Any]]] = {
        name: [] for name in placements
    }
    for mate in mates:
        mates_by_component[mate["component"]].append(mate)
    state = {name: 0 for name in placements}
    resolved: list[dict[str, Any]] = []

    def resolve(name: str) -> None:
        if state[name] == 1:
            raise ValueError("assembly mates must not contain a dependency cycle")
        if state[name] == 2:
            return
        state[name] = 1
        placement = placements[name]
        for mate in mates_by_component[name]:
            resolve(mate["target"])
            target_placement = placements[mate["target"]]
            if mate["type"] == "angle":
                # Angle mate: component orientation is target orientation
                # composed with a rotation about the target-frame axis. The
                # component's configured translation is preserved until a
                # later coincident/distance mate changes it.
                composed = _matmul(
                    _rotation_matrix(target_placement["rotation_deg"]),
                    _axis_rotation_matrix(mate["axis"], mate["angle_deg"]),
                )
                placement["rotation_deg"] = _rotation_deg_from_matrix(composed)
                resolved.append(
                    {
                        "type": "angle",
                        "component": mate["component"],
                        "target": mate["target"],
                        "axis": mate["axis"],
                        "angle_deg": _clean(mate["angle_deg"]),
                        "resolved_translation_m": [
                            _clean(value) for value in placement["translation_m"]
                        ],
                        "resolved_rotation_deg": [
                            _clean(value) for value in placement["rotation_deg"]
                        ],
                    }
                )
                continue
            rotation = _rotation_matrix(placement["rotation_deg"])
            target_rotation = _rotation_matrix(target_placement["rotation_deg"])
            component_point_world = [
                placement["translation_m"][axis]
                + _matvec(rotation, mate["component_point_m"])[axis]
                for axis in range(3)
            ]
            target_point_world = [
                target_placement["translation_m"][axis]
                + _matvec(target_rotation, mate["target_point_m"])[axis]
                for axis in range(3)
            ]
            if mate["type"] == "distance":
                offset = _matvec(target_rotation, mate["axis"])
                desired = [
                    target_point_world[axis] + offset[axis] * mate["offset_m"]
                    for axis in range(3)
                ]
            else:
                desired = target_point_world
            placement["translation_m"] = [
                placement["translation_m"][axis]
                + desired[axis]
                - component_point_world[axis]
                for axis in range(3)
            ]
            record: dict[str, Any] = {
                "type": mate["type"],
                "component": mate["component"],
                "target": mate["target"],
                "component_point_m": [
                    _clean(value) for value in mate["component_point_m"]
                ],
                "target_point_m": [
                    _clean(value) for value in mate["target_point_m"]
                ],
                "resolved_translation_m": [
                    _clean(value) for value in placement["translation_m"]
                ],
                "resolved_rotation_deg": [
                    _clean(value) for value in placement["rotation_deg"]
                ],
            }
            if mate["type"] == "distance":
                record["axis"] = [_clean(value) for value in mate["axis"]]
                record["offset_m"] = _clean(mate["offset_m"])
            resolved.append(record)
        state[name] = 2

    for name in placements:
        resolve(name)
    return placements, resolved


def normalize_general_parameters(template: str, params: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalise parameters for the general 3D templates."""
    if template == "general-3d":
        if set(params) != {"features"}:
            raise ValueError("general-3d parameters must contain exactly: features")
        return {"features": _normalize_features(params["features"], "features")}

    if template == "step-import-3d":
        _check_keys(
            params,
            required={"step_base64"},
            optional={"name"},
            context="step-import-3d parameters",
        )
        name = _safe_name(params.get("name", "imported"), "parameters.name")
        encoded, data = _decode_step_base64(params["step_base64"])
        try:
            from .step_units import parse_step_length_unit_factor

            parse_step_length_unit_factor(data)
        except ValueError as exc:
            raise ValueError(f"step_base64 has an invalid STEP length unit: {exc}") from exc
        return {"step_base64": encoded, "name": name}

    if template == "assembly-3d":
        _check_keys(
            params,
            required={"components"},
            optional={"name", "mates"},
            context="assembly-3d parameters",
        )
        assembly_name = _safe_name(params.get("name", "assembly"), "parameters.name")
        components = params["components"]
        if (
            not isinstance(components, (list, tuple))
            or not 2 <= len(components) <= MAX_COMPONENTS
        ):
            raise ValueError(f"components must contain 2 to {MAX_COMPONENTS} components")
        normalized_components: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for index, item in enumerate(components):
            context = f"components[{index}]"
            raw = _require_object(item, context)
            _check_keys(
                raw,
                required={"name", "features"},
                optional={"translation_m", "rotation_deg"},
                context=context,
            )
            name = _safe_name(raw["name"], f"{context}.name")
            if name.lower() in seen_names:
                raise ValueError(f"{context}.name must be unique in the assembly")
            seen_names.add(name.lower())
            component: dict[str, Any] = {
                "name": name,
                "features": _normalize_features(raw["features"], f"{context}.features"),
            }
            if "translation_m" in raw:
                component["translation_m"] = _vector3(
                    raw["translation_m"],
                    f"{context}.translation_m",
                    low=-MAX_TRANSLATE_M,
                    high=MAX_TRANSLATE_M,
                )
            if "rotation_deg" in raw:
                component["rotation_deg"] = _vector3(
                    raw["rotation_deg"],
                    f"{context}.rotation_deg",
                    low=-MAX_ANGLE_DEG,
                    high=MAX_ANGLE_DEG,
                )
            normalized_components.append(component)
        normalized: dict[str, Any] = {
            "name": assembly_name,
            "components": normalized_components,
        }
        if "mates" in params:
            normalized["mates"] = _normalize_mates(
                params["mates"],
                [component["name"] for component in normalized_components],
                "mates",
            )
        return normalized

    raise ValueError(f"unknown general CAD template: {template!r}")


def _apply_transform(
    cq: Any,
    workplane: Any,
    translate_m: list[float] | None = None,
    rotate_deg: list[float] | None = None,
) -> Any:
    result = workplane
    if rotate_deg and any(abs(value) > 1e-15 for value in rotate_deg):
        axes = (
            (cq.Vector(1, 0, 0), float(rotate_deg[0])),
            (cq.Vector(0, 1, 0), float(rotate_deg[1])),
            (cq.Vector(0, 0, 1), float(rotate_deg[2])),
        )
        for axis, angle in axes:
            if abs(angle) > 1e-15:
                result = result.rotate((0, 0, 0), axis, angle)
    if translate_m and any(abs(value) > 1e-15 for value in translate_m):
        result = result.translate(tuple(float(value) for value in translate_m))
    return result


def _profile_wire(cq: Any, profile: dict[str, Any], z_m: float) -> Any:
    shape = profile["shape"]
    if shape == "circle":
        return cq.Wire.makeCircle(
            profile["radius_m"], cq.Vector(0, 0, z_m), cq.Vector(0, 0, 1)
        )
    if shape == "rectangle":
        width = profile["width_m"]
        height = profile["height_m"]
        points = [
            (-width / 2.0, -height / 2.0, z_m),
            (width / 2.0, -height / 2.0, z_m),
            (width / 2.0, height / 2.0, z_m),
            (-width / 2.0, height / 2.0, z_m),
        ]
    else:
        points = [(x, y, z_m) for x, y in profile["points_m"]]
    return cq.Wire.makePolygon(
        [cq.Vector(x, y, z) for x, y, z in points], close=True
    )


def _build_primitive(cq: Any, feature: dict[str, Any], context: str) -> Any:
    feature_type = feature["type"]
    try:
        if feature_type == "box":
            workplane = cq.Workplane("XY").box(
                feature["length_m"],
                feature["width_m"],
                feature["height_m"],
                centered=(True, True, True),
            )
        elif feature_type == "cylinder":
            height = feature["height_m"]
            workplane = (
                cq.Workplane("XY")
                .circle(feature["radius_m"])
                .extrude(height)
                .translate((0, 0, -height / 2.0))
            )
        elif feature_type == "sphere":
            workplane = cq.Workplane("XY").sphere(feature["radius_m"])
        elif feature_type == "cone":
            height = feature["height_m"]
            solid = cq.Solid.makeCone(
                feature["bottom_radius_m"],
                feature["top_radius_m"],
                height,
                pnt=cq.Vector(0, 0, -height / 2.0),
                dir=cq.Vector(0, 0, 1),
            )
            workplane = cq.Workplane("XY").newObject([solid])
        elif feature_type == "torus":
            solid = cq.Solid.makeTorus(
                feature["major_radius_m"],
                feature["minor_radius_m"],
                pnt=cq.Vector(0, 0, 0),
                dir=cq.Vector(0, 0, 1),
            )
            workplane = cq.Workplane("XY").newObject([solid])
        elif feature_type == "extrude":
            height = feature["height_m"]
            if feature["shape"] == "rectangle":
                workplane = cq.Workplane("XY").rect(
                    feature["width_m"], feature["depth_m"]
                )
            elif feature["shape"] == "circle":
                workplane = cq.Workplane("XY").circle(feature["radius_m"])
            else:
                points = [tuple(point) for point in feature["points_m"]]
                workplane = cq.Workplane("XY").polyline(points).close()
            workplane = workplane.extrude(height).translate((0, 0, -height / 2.0))
        elif feature_type == "revolve":
            points = [tuple(point) for point in feature["points_m"]]
            workplane = (
                cq.Workplane("XZ")
                .polyline(points)
                .close()
                .revolve(feature["angle_deg"], (0, 0, 0), (0, 1, 0))
            )
        elif feature_type == "sweep":
            path_points = feature["path_m"]
            edges = [
                cq.Edge.makeLine(cq.Vector(*start), cq.Vector(*end))
                for start, end in zip(path_points, path_points[1:])
            ]
            path = cq.Workplane("XY").newObject([cq.Wire.assembleEdges(edges)])
            p0 = cq.Vector(*path_points[0])
            p1 = cq.Vector(*path_points[1])
            tangent = (p1 - p0).normalized()
            reference = cq.Vector(0, 0, 1) if abs(tangent.z) < 0.9 else cq.Vector(1, 0, 0)
            x_dir = reference.cross(tangent).normalized()
            plane = cq.Plane(origin=p0, xDir=x_dir, normal=tangent)
            profile = feature["profile"]
            if profile["shape"] == "circle":
                profile_workplane = cq.Workplane(plane).circle(profile["radius_m"])
            elif profile["shape"] == "rectangle":
                profile_workplane = cq.Workplane(plane).rect(
                    profile["width_m"], profile["height_m"]
                )
            else:
                profile_workplane = (
                    cq.Workplane(plane)
                    .polyline([tuple(point) for point in profile["points_m"]])
                    .close()
                )
            workplane = profile_workplane.sweep(path, transition=feature["transition"])
        elif feature_type == "loft":
            wires = [
                _profile_wire(cq, section, section["z_m"])
                for section in feature["sections"]
            ]
            solid = cq.Solid.makeLoft(wires, ruled=feature["ruled"])
            workplane = cq.Workplane("XY").newObject([solid])
        else:  # pragma: no cover - validation rejects unknown base types
            raise ValueError(f"{context}: unsupported base feature {feature_type!r}")
        return _apply_transform(
            cq,
            workplane,
            feature.get("translate_m"),
            feature.get("rotate_deg"),
        )
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 - kernel failures fail closed
        raise ValueError(f"{context} failed to build: {type(exc).__name__}: {exc}") from exc


def _assert_shape(shape: Any, context: str) -> dict[str, Any]:
    if shape is None:
        raise ValueError(f"{context} produced no shape")
    try:
        valid = bool(shape.isValid())
        solids = list(shape.Solids())
        solid_count = len(solids)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"{context} produced an unreadable shape: {exc}") from exc
    if not valid:
        raise ValueError(f"{context} produced an invalid shape")
    if solid_count < 1:
        raise ValueError(f"{context} is empty (no solids)")
    try:
        volume = float(shape.Volume())
        area = float(shape.Area())
        bounds = shape.BoundingBox()
        bounds_values = (
            float(bounds.xmin),
            float(bounds.xmax),
            float(bounds.ymin),
            float(bounds.ymax),
            float(bounds.zmin),
            float(bounds.zmax),
        )
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"{context} produced an unreadable shape: {exc}") from exc
    if not math.isfinite(volume) or volume <= 0.0:
        raise ValueError(f"{context} has zero or non-finite volume")
    if not math.isfinite(area) or area <= 0.0:
        raise ValueError(f"{context} has zero or non-finite area")
    if any(not math.isfinite(value) for value in bounds_values):
        raise ValueError(f"{context} has non-finite bounds")
    if any(bounds_values[index] > bounds_values[index + 1] for index in (0, 2, 4)):
        raise ValueError(f"{context} has inverted bounds")
    solid_volumes: list[float] = []
    for index, solid in enumerate(solids):
        try:
            solid_valid = bool(solid.isValid())
            solid_volume = float(solid.Volume())
        except Exception as exc:  # noqa: BLE001
            raise ValueError(
                f"{context} solid {index} is unreadable: {exc}"
            ) from exc
        if not solid_valid:
            raise ValueError(f"{context} solid {index} is invalid")
        if not math.isfinite(solid_volume) or solid_volume <= 0.0:
            raise ValueError(
                f"{context} solid {index} has zero or non-finite volume"
            )
        solid_volumes.append(solid_volume)
    volume_tolerance = max(1e-12, abs(volume) * 1e-6)
    if abs(sum(solid_volumes) - volume) > volume_tolerance:
        raise ValueError(
            f"{context} solid volumes do not match the total shape volume"
        )
    return {
        "solid_count": solid_count,
        "volume_m3": _clean(volume),
        "area_m2": _clean(area),
        "bounds_m": {
            "x": [round(_clean(bounds_values[0]), 12), round(_clean(bounds_values[1]), 12)],
            "y": [round(_clean(bounds_values[2]), 12), round(_clean(bounds_values[3]), 12)],
            "z": [round(_clean(bounds_values[4]), 12), round(_clean(bounds_values[5]), 12)],
        },
    }


def _build_feature_tree(
    cq: Any,
    features: list[dict[str, Any]],
    context: str,
    history: list[dict[str, Any]] | None = None,
) -> Any:
    workplane = _build_primitive(cq, features[0], f"{context}[0]")
    first_stats = _assert_shape(workplane.val(), f"{context}[0]")
    if history is not None:
        history.append(
            {
                "index": 0,
                "type": features[0]["type"],
                "summary": _copy_module.deepcopy(features[0]),
                **first_stats,
            }
        )
    for index, feature in enumerate(features[1:], start=1):
        label = f"{context}[{index}]"
        feature_type = feature["type"]
        try:
            if feature_type in _BASE_TYPES:
                tool = _build_primitive(cq, feature, label)
                workplane = workplane.union(tool)
            elif feature_type == "boolean":
                tool = _build_primitive(cq, feature["tool"], f"{label}.tool")
                operation = feature["operation"]
                if operation == "union":
                    workplane = workplane.union(tool)
                elif operation == "cut":
                    before_volume = float(workplane.val().Volume())
                    workplane = workplane.cut(tool)
                    after_volume = float(workplane.val().Volume())
                    if before_volume - after_volume <= max(1e-15, before_volume * 1e-12):
                        raise ValueError(
                            f"{label}: boolean cut tool does not intersect the current solid"
                        )
                else:
                    workplane = workplane.intersect(tool)
            elif feature_type == "hole":
                shape = workplane.val()
                bounds = shape.BoundingBox()
                axis_index = _HOLE_AXES.index(feature["axis"])
                sign = 1.0 if feature["direction"] == "positive" else -1.0
                hole_start = list(feature["position_m"])
                if feature["through"]:
                    axis_min = (bounds.xmin, bounds.ymin, bounds.zmin)[axis_index]
                    axis_max = (bounds.xmax, bounds.ymax, bounds.zmax)[axis_index]
                    # A through hole must cut the whole solid regardless of
                    # where along the axis the requested position sits. Start
                    # 1 m beyond one face and pass 1 m beyond the other.
                    hole_start[axis_index] = axis_min - 1.0 if sign > 0 else axis_max + 1.0
                    length = _clean((axis_max - axis_min) + 2.0)
                else:
                    length = feature["depth_m"]
                tool_axis = [0.0, 0.0, 0.0]
                tool_axis[axis_index] = sign
                hole_solid = cq.Solid.makeCylinder(
                    feature["diameter_m"] / 2.0,
                    length,
                    pnt=cq.Vector(*hole_start),
                    dir=cq.Vector(*tool_axis),
                )
                tool = cq.Workplane("XY").newObject([hole_solid])
                before_volume = float(workplane.val().Volume())
                workplane = workplane.cut(tool)
                after_volume = float(workplane.val().Volume())
                if before_volume - after_volume <= max(1e-15, before_volume * 1e-12):
                    raise ValueError(
                        f"{label}: hole does not intersect the current solid"
                    )
            elif feature_type == "fillet":
                workplane = workplane.edges().fillet(feature["radius_m"])
            elif feature_type == "chamfer":
                workplane = workplane.edges().chamfer(feature["distance_m"])
            elif feature_type == "shell":
                selector = _SHELL_FACE_SELECTORS[feature["open_face"]]
                if selector is None:
                    workplane = workplane.shell(-feature["thickness_m"])
                else:
                    workplane = workplane.faces(selector).shell(-feature["thickness_m"])
            elif feature_type == "mirror":
                workplane = workplane.mirror(
                    feature["plane"].upper(), union=feature["keep_original"]
                )
            elif feature_type == "linear_pattern":
                base = workplane.val()
                direction = feature["direction"]
                spacing = feature["spacing_m"]
                for step in range(1, feature["count"]):
                    offset = tuple(value * spacing * step for value in direction)
                    copy = cq.Workplane("XY").newObject([base]).translate(offset)
                    workplane = workplane.union(copy)
            elif feature_type == "circular_pattern":
                base = workplane.val()
                axis = {
                    "x": (1.0, 0.0, 0.0),
                    "y": (0.0, 1.0, 0.0),
                    "z": (0.0, 0.0, 1.0),
                }[feature["axis"]]
                count = feature["count"]
                if feature["angle_deg"] < MAX_ANGLE_DEG:
                    angles = [
                        feature["angle_deg"] * index / (count - 1)
                        for index in range(1, count)
                    ]
                else:
                    angles = [
                        MAX_ANGLE_DEG * index / count for index in range(1, count)
                    ]
                for angle in angles:
                    copy = (
                        cq.Workplane("XY")
                        .newObject([base])
                        .rotate((0, 0, 0), axis, angle)
                    )
                    workplane = workplane.union(copy)
            elif feature_type == "translate":
                workplane = workplane.translate(tuple(feature["vector_m"]))
            elif feature_type == "rotate":
                workplane = _apply_transform(
                    cq, workplane, rotate_deg=feature["angles_deg"]
                )
            else:  # pragma: no cover - validation rejects unknown types
                raise ValueError(f"{label}: unsupported feature {feature_type!r}")
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - kernel failures fail closed
            raise ValueError(
                f"{label} ({feature_type}) failed: {type(exc).__name__}: {exc}"
            ) from exc
        stats = _assert_shape(workplane.val(), label)
        if history is not None:
            history.append(
                {
                    "index": index,
                    "type": feature_type,
                    "summary": _copy_module.deepcopy(feature),
                    **stats,
                }
            )
    return workplane


def _expected_metadata(
    shape: Any,
    *,
    stem: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Imported lazily to avoid a module cycle with cad_contract/cad_templates.
    from .cad_templates import describe_shape_entities

    faces = describe_shape_entities(shape, "face")
    if not faces:
        raise ValueError("general CAD shape has no faces")
    bounds = shape.BoundingBox()
    expected: dict[str, Any] = {
        "dimension": 3,
        "artifact_stem": stem,
        "expected_bounds_m": {
            "x": [round(_clean(bounds.xmin), 12), round(_clean(bounds.xmax), 12)],
            "y": [round(_clean(bounds.ymin), 12), round(_clean(bounds.ymax), 12)],
            "z": [round(_clean(bounds.zmin), 12), round(_clean(bounds.zmax), 12)],
        },
        "expected_area_m2": _clean(shape.Area()),
        "expected_volume_m3": _clean(shape.Volume()),
        "tags": {"body": faces},
        "solid_count": len(shape.Solids()),
    }
    if extra:
        expected.update(extra)
    return expected


def build_general_shape(
    cq: Any,
    template: str,
    parameters: dict[str, Any],
) -> tuple[Any, dict[str, Any]]:
    """Build one validated general template and return ``(shape, expected)``."""
    if template == "general-3d":
        history: list[dict[str, Any]] = []
        workplane = _build_feature_tree(
            cq, parameters["features"], "features", history=history
        )
        shape = workplane.val()
        _assert_shape(shape, "general-3d")
        return shape, _expected_metadata(
            shape, stem="model", extra={"feature_history": history}
        )

    if template == "step-import-3d":
        data = decode_step_bytes(parameters)
        from .step_units import step_import_unit

        try:
            with tempfile.TemporaryDirectory(prefix="aeroforge-step-import-") as tmp:
                step_path = Path(tmp) / "model.step"
                step_path.write_bytes(data)
                # Read with metre cascade units so the imported numeric shape is
                # always in AeroForge metres, including millimetre/inch STEP files.
                with step_import_unit("M"):
                    imported = cq.importers.importStep(str(step_path))
                shape = imported.val() if hasattr(imported, "val") else imported
        except Exception as exc:  # noqa: BLE001 - import failures fail closed
            raise ValueError(f"STEP import failed: {type(exc).__name__}: {exc}") from exc
        _assert_shape(shape, "STEP import")
        return shape, _expected_metadata(
            shape,
            stem="imported",
            extra={
                "step_bytes": len(data),
                "step_sha256": hashlib.sha256(data).hexdigest(),
            },
        )

    if template == "assembly-3d":
        placements, resolved_mates = _resolve_assembly_mates(
            parameters["components"], parameters.get("mates", [])
        )
        component_shapes: list[Any] = []
        component_metadata: list[dict[str, Any]] = []
        feature_history: list[dict[str, Any]] = []
        for index, component in enumerate(parameters["components"]):
            name = component["name"]
            placement = placements[name]
            component_history: list[dict[str, Any]] = []
            workplane = _build_feature_tree(
                cq,
                component["features"],
                f"component {name!r} features",
                history=component_history,
            )
            workplane = _apply_transform(
                cq,
                workplane,
                placement["translation_m"],
                placement["rotation_deg"],
            )
            shape = workplane.val()
            component_stats = _assert_shape(shape, f"component {name!r}")
            bounds = shape.BoundingBox()
            component_metadata.append(
                {
                    "name": name,
                    "translation_m": [
                        _clean(value) for value in placement["translation_m"]
                    ],
                    "rotation_deg": [
                        _clean(value) for value in placement["rotation_deg"]
                    ],
                    "solid_count": len(shape.Solids()),
                    "bounds_m": {
                        "x": [round(_clean(bounds.xmin), 12), round(_clean(bounds.xmax), 12)],
                        "y": [round(_clean(bounds.ymin), 12), round(_clean(bounds.ymax), 12)],
                        "z": [round(_clean(bounds.zmin), 12), round(_clean(bounds.zmax), 12)],
                    },
                }
            )
            feature_history.append(
                {
                    "index": index,
                    "component": name,
                    "type": "component",
                    "summary": {
                        "name": name,
                        "translation_m": [
                            _clean(value) for value in placement["translation_m"]
                        ],
                        "rotation_deg": [
                            _clean(value) for value in placement["rotation_deg"]
                        ],
                        "feature_count": len(component_history),
                    },
                    "solid_count": component_stats["solid_count"],
                    "volume_m3": component_stats["volume_m3"],
                    "bounds_m": component_stats["bounds_m"],
                    "features": component_history,
                }
            )
            component_shapes.extend(list(shape.Solids()))
        if len(component_shapes) < 2:
            raise ValueError("assembly-3d must contain at least two solids")
        try:
            assembled = cq.Compound.makeCompound(component_shapes)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"assembly combination failed: {exc}") from exc
        _assert_shape(assembled, "assembly-3d")
        overall = assembled.BoundingBox()
        assembly_metadata: dict[str, Any] = {
            "name": parameters.get("name", "assembly"),
            "component_count": len(parameters["components"]),
            "solid_count": len(assembled.Solids()),
            "bounds_m": {
                "x": [round(_clean(overall.xmin), 12), round(_clean(overall.xmax), 12)],
                "y": [round(_clean(overall.ymin), 12), round(_clean(overall.ymax), 12)],
                "z": [round(_clean(overall.zmin), 12), round(_clean(overall.zmax), 12)],
            },
            "components": component_metadata,
        }
        if "mates" in parameters:
            assembly_metadata["mates"] = resolved_mates
        return assembled, _expected_metadata(
            assembled,
            stem="assembly",
            extra={
                "component_count": len(parameters["components"]),
                "assembly": assembly_metadata,
                "feature_history": feature_history,
            },
        )

    raise ValueError(f"unknown general CAD template: {template!r}")
