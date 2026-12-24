"""Deterministic CAM toolpath generation and G-code export for CAD templates.

This module is independent of OpenCADStudio and of the CAD kernel. It turns a
validated ``aeroforge.cad-request.v1`` request plus the CAD geometry metadata
(``faces.json``) into an explicit 2.5-D CNC milling plan for the fixed
templates, or dispatches general templates to the advanced CAM planner
(turning, 3-D surface finishing, indexed 4-axis drilling, and indexed 5-axis
drilling). It does not guess machine parameters from external services,
does not execute generated code, and never claims machine certification or
collision simulation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from .cad_contract import validate_cad_request
from .cam_advanced import (
    ADVANCED_PROCESSES,
    CAM_GENERATOR,
    CAM_PLAN_SCHEMA,
    GEOMETRY_SCHEMA,
    _all_finite,
    _clean,
    _default_machine,
    _format,
    _milling_rapid_clearance_check,
    generate_advanced_cam,
    validate_gcode_against_machine,
    validate_machine_profile,
)

CAM_GENERATOR_NAME = CAM_GENERATOR["name"]
CAM_GENERATOR_VERSION = CAM_GENERATOR["version"]
CAM_PROCESS = "cnc_milling_2_5d"
CAM_STEM_BY_TEMPLATE = {
    "wedge-2d": "wedge",
    "mounting-bracket-3d": "part",
    "flange-3d": "flange",
    "general-3d": "model",
    "step-import-3d": "imported",
    "assembly-3d": "assembly",
}
GENERAL_CAM_TEMPLATES = ("general-3d", "step-import-3d", "assembly-3d")

SAFE_Z_MM = 10.0
STOCK_MARGIN_MM = 5.0
THROUGH_ALLOWANCE_MM = 0.5
MAX_STEPDOWN_MM = 3.0
END_MILL_DIAMETER_MM = 3.0
END_MILL_RADIUS_MM = END_MILL_DIAMETER_MM / 2.0
END_MILL_FLUTES = 2
END_MILL_SPINDLE_RPM = 12000
END_MILL_FEED_MM_MIN = 300.0
END_MILL_PLUNGE_MM_MIN = 100.0
DRILL_FLUTES = 2
DRILL_SPINDLE_RPM = 3000
DRILL_FEED_MM_MIN = 80.0
DRILL_PLUNGE_MM_MIN = 80.0
WEDGE_ASSUMED_STOCK_THICKNESS_MM = 6.0
CORNER_ARC_SEGMENTS = 16
CIRCLE_SEGMENTS = 64
BORE_STEPOVER_FRACTION = 0.5
DRILL_PECK_FRACTION = 0.5
DRILL_PECK_MAX_MM = 3.0
DRILL_PECK_MIN_MM = 0.5
DEFAULT_TAB_COUNT = 4
DEFAULT_TAB_WIDTH_MM = 4.0
CONTROLLER_DIALECT = "aeroforge_absolute_g0_g1_v1"
CONTROLLER_DIALECT_DESCRIPTION = (
    "Absolute millimetre G0/G1 moves only; G43 H tool length offset; M3/M5 spindle; "
    "M8/M9 coolant; M6/T tool changes for multi-tool plans; G49 cancel. No canned "
    "cycles, incremental moves, arcs, or subprograms."
)
DEFAULT_MATERIAL = "aluminum_6061"
MATERIAL_PROFILES: dict[str, dict[str, Any]] = {
    "aluminum_6061": {
        "label": "Aluminum 6061-T6",
        "spindle_rpm": 12000,
        "feed_mm_min": 300.0,
        "plunge_mm_min": 100.0,
        "drill_spindle_rpm": 3000,
        "drill_feed_mm_min": 80.0,
        "drill_plunge_mm_min": 80.0,
    },
    "mild_steel_1018": {
        "label": "Mild steel 1018",
        "spindle_rpm": 6000,
        "feed_mm_min": 180.0,
        "plunge_mm_min": 60.0,
        "drill_spindle_rpm": 1800,
        "drill_feed_mm_min": 50.0,
        "drill_plunge_mm_min": 50.0,
    },
    "brass_360": {
        "label": "Brass C360",
        "spindle_rpm": 10000,
        "feed_mm_min": 350.0,
        "plunge_mm_min": 115.0,
        "drill_spindle_rpm": 4000,
        "drill_feed_mm_min": 100.0,
        "drill_plunge_mm_min": 100.0,
    },
}


def _point(x: float, y: float) -> list[float]:
    return [_clean(x), _clean(y)]


def _signed_area(points_m: list[tuple[float, float]]) -> float:
    total = 0.0
    count = len(points_m)
    for index in range(count):
        x0, y0 = points_m[index]
        x1, y1 = points_m[(index + 1) % count]
        total += x0 * y1 - y0 * x1
    return total / 2.0


def _outline_bounds_m(points_m: list[tuple[float, float]]) -> dict[str, list[float]]:
    xs = [point[0] for point in points_m]
    ys = [point[1] for point in points_m]
    return {
        "x": [_clean(min(xs), 12), _clean(max(xs), 12)],
        "y": [_clean(min(ys), 12), _clean(max(ys), 12)],
    }


def _wedge_outline_m(parameters: dict[str, float]) -> list[tuple[float, float]]:
    theta_deg = parameters["theta_deg"]
    x0, nose_x, ramp_end_x, x1, height = -1.0, 0.0, 1.0, 3.0, 1.0
    ramp_y = math.tan(math.radians(theta_deg)) * (ramp_end_x - nose_x)
    outline = [
        (x0, 0.0),
        (nose_x, 0.0),
        (ramp_end_x, ramp_y),
        (x1, ramp_y),
        (x1, height),
        (x0, height),
    ]
    if _signed_area(outline) < 0.0:
        outline.reverse()
    return outline


def _bracket_outline_m(parameters: dict[str, float]) -> list[tuple[float, float]]:
    half_length = parameters["length_m"] / 2.0
    half_width = parameters["width_m"] / 2.0
    radius = parameters["corner_radius_m"]
    if radius <= 0.0:
        outline = [
            (-half_length, -half_width),
            (half_length, -half_width),
            (half_length, half_width),
            (-half_length, half_width),
        ]
        return outline if _signed_area(outline) > 0.0 else list(reversed(outline))

    points: list[tuple[float, float]] = [(-(half_length - radius), -half_width)]
    corners = [
        (half_length - radius, -half_width + radius, -90.0, 0.0),
        (half_length - radius, half_width - radius, 0.0, 90.0),
        (-half_length + radius, half_width - radius, 90.0, 180.0),
        (-half_length + radius, -half_width + radius, 180.0, 270.0),
    ]
    for cx, cy, start_deg, end_deg in corners:
        for index in range(CORNER_ARC_SEGMENTS + 1):
            angle = math.radians(start_deg + (end_deg - start_deg) * index / CORNER_ARC_SEGMENTS)
            points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))

    deduped: list[tuple[float, float]] = []
    for point in points:
        if deduped and math.hypot(point[0] - deduped[-1][0], point[1] - deduped[-1][1]) < 1e-12:
            continue
        deduped.append(point)
    if len(deduped) > 1 and math.hypot(deduped[0][0] - deduped[-1][0], deduped[0][1] - deduped[-1][1]) < 1e-12:
        deduped.pop()
    if _signed_area(deduped) < 0.0:
        deduped.reverse()
    return deduped


def _bracket_hole_centres_m(parameters: dict[str, float]) -> list[tuple[float, float]]:
    length = parameters["length_m"]
    width = parameters["width_m"]
    inset = parameters["hole_inset_m"]
    return [
        (sx * (length / 2.0 - inset), sy * (width / 2.0 - inset))
        for sx in (-1.0, 1.0)
        for sy in (-1.0, 1.0)
    ]


def _circle_outline_m(
    radius_m: float, segments: int = CIRCLE_SEGMENTS
) -> list[tuple[float, float]]:
    if not math.isfinite(radius_m) or radius_m <= 0.0:
        raise ValueError("CAM circle outline radius must be positive and finite")
    return [
        (
            radius_m * math.cos(2.0 * math.pi * index / segments),
            radius_m * math.sin(2.0 * math.pi * index / segments),
        )
        for index in range(segments)
    ]


def _flange_bolt_circle_centres_m(parameters: dict[str, Any]) -> list[tuple[float, float]]:
    radius = parameters["bolt_circle_diameter_m"] / 2.0
    count = int(parameters["bolt_hole_count"])
    return [
        (
            radius * math.cos(2.0 * math.pi * index / count),
            radius * math.sin(2.0 * math.pi * index / count),
        )
        for index in range(count)
    ]


def _inside_tab_spans(arc_pos: float, spans: list[list[float]]) -> bool:
    return any(float(start) < arc_pos < float(end) for start, end in spans)


def _peck_depths(depth_mm: float, peck_mm: float) -> list[float]:
    if not math.isfinite(depth_mm) or depth_mm >= 0.0:
        raise ValueError("drill depth must be negative and finite")
    if not math.isfinite(peck_mm) or peck_mm <= 0.0:
        raise ValueError("drill peck depth must be positive and finite")
    depths: list[float] = []
    current = 0.0
    while current - peck_mm > depth_mm + 1e-9:
        current -= peck_mm
        depths.append(_clean(current))
    if not depths or abs(depths[-1] - depth_mm) > 1e-9:
        depths.append(_clean(depth_mm))
    return depths


def _build_tabs(
    tool_path_mm: list[list[float]],
    *,
    stock_thickness_mm: float,
    tool_diameter_mm: float,
    overrides: dict[str, Any],
) -> dict[str, Any]:
    perimeter = _path_length(tool_path_mm, closed=True)
    if not math.isfinite(perimeter) or perimeter <= 0.0:
        raise ValueError("outer profile perimeter must be positive and finite for holding tabs")
    if not math.isfinite(stock_thickness_mm) or stock_thickness_mm <= 0.0:
        raise ValueError("stock thickness must be positive and finite for holding tabs")
    count = int(overrides.get("count", DEFAULT_TAB_COUNT))
    width_mm = float(overrides.get("width_mm", tool_diameter_mm + DEFAULT_TAB_WIDTH_MM))
    height_mm = float(
        overrides.get("height_mm", min(1.5, stock_thickness_mm * 0.4))
    )
    if not 2 <= count <= 8:
        raise ValueError("holding tab count must be a whole number from 2 to 8")
    if not math.isfinite(width_mm) or width_mm <= 0.0:
        raise ValueError("holding tab width must be positive and finite")
    if not math.isfinite(height_mm) or height_mm <= 0.0:
        raise ValueError("holding tab height must be positive and finite")
    if height_mm >= stock_thickness_mm - 1e-6:
        raise ValueError(
            "holding tab height must be less than the stock thickness; "
            "tabs cannot remain if the cut goes through the full stock"
        )
    min_gap_mm = max(1.0, tool_diameter_mm * 0.5)
    required_mm = count * (width_mm + min_gap_mm)
    if perimeter < required_mm - 1e-9:
        raise ValueError(
            "holding tabs cannot be placed on outer profile: perimeter "
            f"{_format(perimeter)} mm is too short for {count} tabs of "
            f"{_format(width_mm)} mm with {_format(min_gap_mm)} mm gaps"
        )
    spans_mm: list[list[float]] = []
    for index in range(count):
        center = perimeter * (index + 0.5) / count
        start = center - width_mm / 2.0
        end = center + width_mm / 2.0
        if start <= 1e-9 or end >= perimeter - 1e-9:
            raise ValueError(
                "holding tabs cannot be placed without crossing the outer profile start point"
            )
        spans_mm.append([_clean(start), _clean(end)])
    tab_z_mm = _clean(-(stock_thickness_mm - height_mm))
    if not (-stock_thickness_mm < tab_z_mm < 0.0):
        raise ValueError("holding tab height leaves an invalid tab Z height")
    return {
        "required": True,
        "applied": True,
        "strategy": "raised_holding_tabs_on_outer_through_profile",
        "count": count,
        "width_mm": _clean(width_mm),
        "height_mm": _clean(height_mm),
        "tab_z_mm": tab_z_mm,
        "perimeter_mm": _clean(perimeter),
        "spans_mm": spans_mm,
        "source": "request_cam_tabs" if overrides else "default",
        "removal": "Remove holding tabs after machining and deburr; confirm workholding before cutting.",
    }


def _circle_path_mm(radius_mm: float, segments: int = CIRCLE_SEGMENTS) -> list[list[float]]:
    if not math.isfinite(radius_mm) or radius_mm <= 0.0:
        raise ValueError("CAM circle path radius must be positive and finite")
    return [
        _point(
            radius_mm * math.cos(2.0 * math.pi * index / segments),
            radius_mm * math.sin(2.0 * math.pi * index / segments),
        )
        for index in range(segments)
    ]


def _circular_pocket_rings_mm(
    bore_diameter_mm: float,
    tool_radius_mm: float,
    segments: int = CIRCLE_SEGMENTS,
) -> list[list[list[float]]]:
    if not math.isfinite(bore_diameter_mm) or bore_diameter_mm <= 0.0:
        raise ValueError("CAM flange bore diameter must be positive and finite")
    if not math.isfinite(tool_radius_mm) or tool_radius_mm <= 0.0:
        raise ValueError("CAM tool radius must be positive and finite")
    bore_radius_mm = bore_diameter_mm / 2.0
    max_radius_mm = bore_radius_mm - tool_radius_mm
    if max_radius_mm <= 1e-9:
        raise ValueError("CAM tool diameter must be smaller than the flange bore diameter")
    stepover_mm = max(0.01, tool_radius_mm * 2.0 * BORE_STEPOVER_FRACTION)
    current = min(tool_radius_mm, max_radius_mm)
    radii: list[float] = []
    while current < max_radius_mm - 1e-9:
        radii.append(round(current, 6))
        current += stepover_mm
    radii.append(round(max_radius_mm, 6))
    return [_circle_path_mm(radius, segments) for radius in radii]


def _offset_polygon(points: list[list[float]], distance: float) -> list[list[float]]:
    """Offset a CCW polygon outward by ``distance`` with miter joins."""
    count = len(points)
    if count < 3:
        raise ValueError("CAM profile needs at least three points")
    normals: list[tuple[float, float]] = []
    directions: list[tuple[float, float]] = []
    for index in range(count):
        x0, y0 = points[index]
        x1, y1 = points[(index + 1) % count]
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy)
        if length <= 1e-12:
            raise ValueError("CAM profile has a zero-length edge")
        directions.append((dx / length, dy / length))
        normals.append((dy / length, -dx / length))

    result: list[list[float]] = []
    for index in range(count):
        p = points[index]
        prev_n = normals[index - 1]
        cur_n = normals[index]
        ax, ay = p[0] + prev_n[0] * distance, p[1] + prev_n[1] * distance
        bx, by = p[0] + cur_n[0] * distance, p[1] + cur_n[1] * distance
        d1 = directions[index - 1]
        d2 = directions[index]
        denominator = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(denominator) <= 1e-12:
            result.append(_point(bx, by))
            continue
        t = ((bx - ax) * d2[1] - (by - ay) * d2[0]) / denominator
        result.append(_point(ax + d1[0] * t, ay + d1[1] * t))
    return result


def _distance(a: list[float], b: list[float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _path_length(points: list[list[float]], *, closed: bool) -> float:
    total = 0.0
    for index in range(len(points) - 1):
        total += _distance(points[index], points[index + 1])
    if closed and len(points) > 1:
        total += _distance(points[-1], points[0])
    return total


def _depth_passes(total_depth_mm: float, stepdown_mm: float = MAX_STEPDOWN_MM) -> list[float]:
    if not math.isfinite(total_depth_mm) or total_depth_mm <= 0.0:
        raise ValueError("CAM cut depth must be positive and finite")
    if not math.isfinite(stepdown_mm) or stepdown_mm <= 0.0:
        raise ValueError("CAM stepdown must be positive and finite")
    depths: list[float] = []
    current = 0.0
    while current + stepdown_mm < total_depth_mm - 1e-9:
        current += stepdown_mm
        depths.append(_clean(-current))
    depths.append(_clean(-total_depth_mm))
    return depths


def _end_mill_tool(settings: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "T1",
        "number": 1,
        "type": "end_mill",
        "diameter_mm": settings["tool_diameter_mm"],
        "flutes": END_MILL_FLUTES,
        "spindle_rpm": settings["spindle_rpm"],
        "feed_mm_min": settings["feed_mm_min"],
        "plunge_mm_min": settings["plunge_mm_min"],
        "material": settings["material"],
    }


def _drill_tool(hole_diameter_mm: float, settings: dict[str, Any]) -> dict[str, Any]:
    profile = settings["material_profile"]
    return {
        "id": "T2",
        "number": 2,
        "type": "drill",
        "diameter_mm": _clean(hole_diameter_mm),
        "flutes": DRILL_FLUTES,
        "spindle_rpm": int(profile["drill_spindle_rpm"]),
        "feed_mm_min": _clean(float(profile["drill_feed_mm_min"])),
        "plunge_mm_min": _clean(float(profile["drill_plunge_mm_min"])),
        "material": settings["material"],
    }


def _check_geometry_metadata(
    validated: dict[str, Any],
    geometry_metadata: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(geometry_metadata, dict):
        raise ValueError("CAD geometry metadata must be a JSON object")
    if geometry_metadata.get("schema") != GEOMETRY_SCHEMA:
        raise ValueError(f"CAM requires geometry metadata schema {GEOMETRY_SCHEMA!r}")
    if geometry_metadata.get("template") != validated["template"]:
        raise ValueError("CAD geometry metadata template does not match the CAM request")
    qa = geometry_metadata.get("qa")
    if not isinstance(qa, dict) or qa.get("passed") is not True:
        raise ValueError("CAM requires a passed CAD geometry QA report")
    dimension = geometry_metadata.get("dimension")
    expected_dimension = 2 if validated["template"] == "wedge-2d" else 3
    if isinstance(dimension, bool) or dimension != expected_dimension:
        raise ValueError(f"CAM template requires dimension {expected_dimension}")
    bounds = geometry_metadata.get("expected_bounds_m")
    if not isinstance(bounds, dict):
        raise ValueError("CAD geometry metadata is missing expected bounds")
    for axis in ("x", "y", "z"):
        values = bounds.get(axis)
        if (
            not isinstance(values, list)
            or len(values) != 2
            or any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in values)
            or float(values[0]) > float(values[1])
        ):
            raise ValueError(f"CAD geometry metadata bounds.{axis} is invalid")
    return bounds


def _bounds_close(
    actual: dict[str, list[float]],
    expected: dict[str, Any],
    *,
    tolerance: float,
) -> bool:
    for axis in ("x", "y", "z"):
        for index in (0, 1):
            if abs(float(actual[axis][index]) - float(expected[axis][index])) > tolerance:
                return False
    return True


def _toolpath_within_stock(plan: dict[str, Any]) -> bool:
    bounds = plan["stock"]["bounds_mm"]
    x_low, x_high = bounds["x"]
    y_low, y_high = bounds["y"]
    z_low = bounds["z"][0]
    for operation in plan["operations"]:
        tool = next(item for item in plan["tools"] if item["id"] == operation["tool"])
        radius = float(tool["diameter_mm"]) / 2.0
        if operation["type"] in ("profile", "pocket"):
            for path_pass in operation["passes"]:
                if not (z_low - THROUGH_ALLOWANCE_MM - 1e-6 <= path_pass["z_mm"] <= 0.0):
                    return False
                for x, y in path_pass["points_mm"]:
                    if (
                        x - radius < x_low - 1e-6
                        or x + radius > x_high + 1e-6
                        or y - radius < y_low - 1e-6
                        or y + radius > y_high + 1e-6
                    ):
                        return False
        elif operation["type"] == "drill":
            for hole in operation["holes"]:
                if not (z_low - THROUGH_ALLOWANCE_MM - 1e-6 <= hole["depth_mm"] <= 0.0):
                    return False
                if (
                    hole["x_mm"] - radius < x_low - 1e-6
                    or hole["x_mm"] + radius > x_high + 1e-6
                    or hole["y_mm"] - radius < y_low - 1e-6
                    or hole["y_mm"] + radius > y_high + 1e-6
                ):
                    return False
    return True


def _resolved_cam_settings(validated: dict[str, Any]) -> dict[str, Any]:
    template = validated["template"]
    parameters = validated["parameters"]
    overrides = validated.get("cam") or {}
    warnings: list[str] = []
    assumptions: list[str] = []

    raw_material = overrides.get("material")
    if raw_material is None:
        material_key = DEFAULT_MATERIAL
        material_source = "assumed_default"
        assumptions.append(
            f"CAM material omitted; assumed {DEFAULT_MATERIAL} "
            f"({MATERIAL_PROFILES[DEFAULT_MATERIAL]['label']}) feed/speed profile."
        )
        warnings.append(
            "Material was not specified; feeds and speeds use aluminum_6061 defaults. "
            "Confirm the real material before machining."
        )
    else:
        if not isinstance(raw_material, str) or raw_material not in MATERIAL_PROFILES:
            raise ValueError(
                "unknown CAM material "
                f"{raw_material!r}; use one of: {', '.join(MATERIAL_PROFILES)}"
            )
        material_key = raw_material
        material_source = "request_cam_material"
    material_profile = MATERIAL_PROFILES[material_key]

    if template == "wedge-2d":
        default_stock_thickness_mm = WEDGE_ASSUMED_STOCK_THICKNESS_MM
        stock_thickness_source = "assumed_default_6_mm_plate"
    else:
        default_stock_thickness_mm = _clean(parameters["thickness_m"] * 1000.0)
        stock_thickness_source = "cad_thickness_parameter"
    if "stock_thickness_mm" in overrides:
        stock_thickness_mm = _clean(float(overrides["stock_thickness_mm"]))
        stock_thickness_source = "request_cam_stock_thickness"
    else:
        stock_thickness_mm = default_stock_thickness_mm
        if template == "wedge-2d":
            assumptions.append(
                "Wedge-2d has no CAD thickness parameter; stock thickness assumed "
                "6 mm plate unless cam.stock_thickness_mm is supplied."
            )
            warnings.append("Wedge-2d stock thickness was not specified; assumed 6 mm plate.")

    tool_diameter_mm = _clean(float(overrides.get("tool_diameter_mm", END_MILL_DIAMETER_MM)))
    tool_radius_mm = _clean(tool_diameter_mm / 2.0)
    feed_mm_min = _clean(
        float(overrides.get("feed_mm_min", material_profile["feed_mm_min"]))
    )
    plunge_mm_min = _clean(
        float(overrides.get("plunge_mm_min", material_profile["plunge_mm_min"]))
    )
    spindle_rpm = int(overrides.get("spindle_rpm", material_profile["spindle_rpm"]))
    if "feed_mm_min" in overrides or "plunge_mm_min" in overrides or "spindle_rpm" in overrides:
        assumptions.append(
            "One or more end-mill feed/speed overrides in cam replace the selected "
            "material profile values for the end mill only."
        )
    return {
        "stock_thickness_mm": stock_thickness_mm,
        "stock_thickness_source": stock_thickness_source,
        "tool_diameter_mm": tool_diameter_mm,
        "tool_radius_mm": tool_radius_mm,
        "feed_mm_min": feed_mm_min,
        "plunge_mm_min": plunge_mm_min,
        "spindle_rpm": spindle_rpm,
        "stock_margin_mm": _clean(max(STOCK_MARGIN_MM, tool_diameter_mm + 2.0)),
        "material": material_key,
        "material_label": material_profile["label"],
        "material_source": material_source,
        "material_profile": material_profile,
        "material_assumed": raw_material is None,
        "tabs_override": dict(overrides.get("tabs") or {}),
        "warnings": warnings,
        "assumptions": assumptions,
    }


def _build_plan(
    validated: dict[str, Any],
    geometry_metadata: dict[str, Any],
) -> dict[str, Any]:
    template = validated["template"]
    parameters = validated["parameters"]
    stem = CAM_STEM_BY_TEMPLATE[template]
    expected_geometry_bounds = _check_geometry_metadata(validated, geometry_metadata)
    settings = _resolved_cam_settings(validated)

    bore_diameter_mm: float | None = None
    if template == "wedge-2d":
        outline_m = _wedge_outline_m(parameters)
        geometry_bounds = _outline_bounds_m(outline_m)
        geometry_bounds["z"] = [0.0, 0.0]
        outline_mm = [_point(x * 1000.0, y * 1000.0) for x, y in outline_m]
        hole_centres_mm: list[list[float]] = []
        hole_diameter_mm = 0.0
    elif template == "mounting-bracket-3d":
        outline_m = _bracket_outline_m(parameters)
        geometry_bounds = _outline_bounds_m(outline_m)
        geometry_bounds["z"] = [0.0, _clean(parameters["thickness_m"], 12)]
        outline_mm = [_point(x * 1000.0, y * 1000.0) for x, y in outline_m]
        hole_centres_mm = [
            _point(x * 1000.0, y * 1000.0)
            for x, y in _bracket_hole_centres_m(parameters)
        ]
        hole_diameter_mm = _clean(parameters["hole_diameter_m"] * 1000.0)
    else:
        outline_m = _circle_outline_m(parameters["outer_diameter_m"] / 2.0)
        geometry_bounds = _outline_bounds_m(outline_m)
        geometry_bounds["z"] = [0.0, _clean(parameters["thickness_m"], 12)]
        outline_mm = [_point(x * 1000.0, y * 1000.0) for x, y in outline_m]
        hole_centres_mm = [
            _point(x * 1000.0, y * 1000.0)
            for x, y in _flange_bolt_circle_centres_m(parameters)
        ]
        hole_diameter_mm = _clean(parameters["bolt_hole_diameter_m"] * 1000.0)
        bore_diameter_mm = _clean(parameters["bore_diameter_m"] * 1000.0)

    stock_thickness_mm = settings["stock_thickness_mm"]
    stock_thickness_source = settings["stock_thickness_source"]
    stock_margin_mm = settings["stock_margin_mm"]

    span_m = max(
        float(geometry_bounds["x"][1]) - float(geometry_bounds["x"][0]),
        float(geometry_bounds["y"][1]) - float(geometry_bounds["y"][0]),
        abs(float(geometry_bounds["z"][1]) - float(geometry_bounds["z"][0])),
        1e-6,
    )
    geometry_matches_request = _bounds_close(
        geometry_bounds,
        expected_geometry_bounds,
        tolerance=max(1e-9, span_m * 1e-6),
    )

    x_values = [point[0] for point in outline_mm]
    y_values = [point[1] for point in outline_mm]
    part_bounds_mm = {
        "x": [_clean(min(x_values)), _clean(max(x_values))],
        "y": [_clean(min(y_values)), _clean(max(y_values))],
    }
    stock_bounds = {
        "x": [_clean(part_bounds_mm["x"][0] - stock_margin_mm), _clean(part_bounds_mm["x"][1] + stock_margin_mm)],
        "y": [_clean(part_bounds_mm["y"][0] - stock_margin_mm), _clean(part_bounds_mm["y"][1] + stock_margin_mm)],
        "z": [_clean(-stock_thickness_mm), 0.0],
    }

    if template == "flange-3d":
        profile_radius_mm = (parameters["outer_diameter_m"] / 2.0) * 1000.0 + settings["tool_radius_mm"]
        tool_path_mm = _circle_path_mm(profile_radius_mm)
    else:
        tool_path_mm = _offset_polygon(outline_mm, settings["tool_radius_mm"])
    total_cut_depth_mm = stock_thickness_mm + THROUGH_ALLOWANCE_MM
    depths = _depth_passes(total_cut_depth_mm)
    tabs = _build_tabs(
        tool_path_mm,
        stock_thickness_mm=stock_thickness_mm,
        tool_diameter_mm=settings["tool_diameter_mm"],
        overrides=settings["tabs_override"],
    )
    profile_passes = [
        {
            "z_mm": depth,
            "points_mm": tool_path_mm,
            "tab_applied": bool(float(depth) < float(tabs["tab_z_mm"]) - 1e-9),
        }
        for depth in depths
    ]
    if not any(item["tab_applied"] for item in profile_passes):
        raise ValueError(
            "outer profile has no through pass below the holding-tab Z height; "
            "cannot guarantee holding tabs"
        )
    profile_cut_length = _path_length(tool_path_mm, closed=True) * len(profile_passes)

    tools: list[dict[str, Any]] = []
    operations: list[dict[str, Any]] = []
    if template in ("mounting-bracket-3d", "flange-3d"):
        drill_tool = _drill_tool(hole_diameter_mm, settings)
        tools.append(drill_tool)
        holes = [
            {
                "x_mm": x,
                "y_mm": y,
                "depth_mm": _clean(-total_cut_depth_mm),
            }
            for x, y in hole_centres_mm
        ]
        peck_depth_mm = _clean(
            max(DRILL_PECK_MIN_MM, min(DRILL_PECK_MAX_MM, hole_diameter_mm * DRILL_PECK_FRACTION))
        )
        drill_id = "drill_mounting_holes" if template == "mounting-bracket-3d" else "drill_bolt_holes"
        operations.append(
            {
                "id": drill_id,
                "type": "drill",
                "tool": drill_tool["id"],
                "holes": holes,
                "feed_mm_min": drill_tool["feed_mm_min"],
                "plunge_mm_min": drill_tool["plunge_mm_min"],
                "peck_depth_mm": peck_depth_mm,
                "pecking": {
                    "strategy": "explicit_G0_G1_peck_with_retract",
                    "peck_depth_mm": peck_depth_mm,
                    "retract_z_mm": SAFE_Z_MM,
                    "canned_cycle": False,
                    "controller_dialect": CONTROLLER_DIALECT,
                },
                "cut_length_mm": _clean(len(holes) * total_cut_depth_mm),
            }
        )

    end_mill = _end_mill_tool(settings)
    tools.append(end_mill)
    if template == "flange-3d":
        if bore_diameter_mm is None:
            raise ValueError("flange CAM requires a center bore diameter")
        bore_rings = _circular_pocket_rings_mm(bore_diameter_mm, settings["tool_radius_mm"])
        pocket_passes: list[dict[str, Any]] = []
        pocket_cut_length = 0.0
        for depth in depths:
            for ring in bore_rings:
                pocket_passes.append({"z_mm": depth, "points_mm": ring})
                pocket_cut_length += _path_length(ring, closed=True)
        operations.append(
            {
                "id": "pocket_center_bore",
                "type": "pocket",
                "tool": end_mill["id"],
                "closed": True,
                "passes": pocket_passes,
                "feed_mm_min": end_mill["feed_mm_min"],
                "plunge_mm_min": end_mill["plunge_mm_min"],
                "cut_length_mm": _clean(pocket_cut_length),
            }
        )
    operations.append(
        {
            "id": "profile_outer",
            "type": "profile",
            "tool": end_mill["id"],
            "closed": True,
            "offset_mm": settings["tool_radius_mm"],
            "passes": profile_passes,
            "tabs": tabs,
            "feed_mm_min": end_mill["feed_mm_min"],
            "plunge_mm_min": end_mill["plunge_mm_min"],
            "cut_length_mm": _clean(profile_cut_length),
        }
    )

    estimated_cut_length_mm = _clean(
        sum(float(operation["cut_length_mm"]) for operation in operations)
    )
    warnings = list(settings["warnings"])
    warnings.append(tabs["removal"])
    assumptions = list(settings["assumptions"])
    assumptions.append(
        "Holding tabs are left on the outer through profile; confirm the tab "
        "count, width, height and workholding for the real setup."
    )
    plan: dict[str, Any] = {
        "schema": CAM_PLAN_SCHEMA,
        "provenance": "DETERMINISTIC_CAM_GENERATED",
        "generator": {"name": CAM_GENERATOR_NAME, "version": CAM_GENERATOR_VERSION},
        "template": template,
        "artifact_stem": stem,
        "process": CAM_PROCESS,
        "units": {"input": "m", "gcode": "mm"},
        "coordinate_system": {
            "name": "part_xy_datum_stock_top",
            "description": "G-code is in millimetres. X and Y match the CAD axes. Z=0 is the stock top surface; all cutting depths are negative.",
            "z_offset_mm": _clean(-stock_thickness_mm) if template != "wedge-2d" else 0.0,
        },
        "stock": {
            "bounds_mm": stock_bounds,
            "thickness_mm": stock_thickness_mm,
            "thickness_source": stock_thickness_source,
            "margin_mm": stock_margin_mm,
            "part_bounds_mm": part_bounds_mm,
        },
        "material": {
            "key": settings["material"],
            "label": settings["material_label"],
            "source": settings["material_source"],
            "assumed": bool(settings["material_assumed"]),
            "spindle_rpm": settings["spindle_rpm"],
            "feed_mm_min": settings["feed_mm_min"],
            "plunge_mm_min": settings["plunge_mm_min"],
            "drill_spindle_rpm": int(settings["material_profile"]["drill_spindle_rpm"]),
            "drill_feed_mm_min": settings["material_profile"]["drill_feed_mm_min"],
            "drill_plunge_mm_min": settings["material_profile"]["drill_plunge_mm_min"],
        },
        "settings": {
            "stock_thickness_mm": stock_thickness_mm,
            "tool_diameter_mm": settings["tool_diameter_mm"],
            "feed_mm_min": settings["feed_mm_min"],
            "plunge_mm_min": settings["plunge_mm_min"],
            "spindle_rpm": settings["spindle_rpm"],
            "material": settings["material"],
            "overrides": dict(validated.get("cam") or {}),
        },
        "safe_z_mm": SAFE_Z_MM,
        "main_tool_number": end_mill["number"],
        "controller": {
            "dialect": CONTROLLER_DIALECT,
            "description": CONTROLLER_DIALECT_DESCRIPTION,
            "canned_cycles": False,
            "arcs": False,
            "incremental_moves": False,
        },
        "warnings": warnings,
        "assumptions": assumptions,
        "release_gate": {
            "status": "requires_human_review",
            "safe_for_machining": False,
            "machine_certified": False,
            "message": (
                "Generated G-code is a starting plan. A qualified operator must "
                "review tooling, workholding, tabs, feeds/speeds, offsets, "
                "controller dialect and machine setup, and run a dry run before "
                "machining. This plan is not machine certification."
            ),
        },
        "tools": tools,
        "operations": operations,
        "estimated_cut_length_mm": estimated_cut_length_mm,
        "checks": {
            "geometry_matches_request": bool(geometry_matches_request),
            "all_coordinates_finite": _all_finite(
                {
                    "stock": stock_bounds,
                    "operations": [
                        [
                            {
                                "z_mm": item["z_mm"],
                                "points_mm": item["points_mm"],
                            }
                            for item in operation.get("passes", [])
                        ]
                        + list(operation.get("holes", []))
                        for operation in operations
                    ],
                    "tabs": {
                        "count": tabs["count"],
                        "width_mm": tabs["width_mm"],
                        "height_mm": tabs["height_mm"],
                        "tab_z_mm": tabs["tab_z_mm"],
                        "perimeter_mm": tabs["perimeter_mm"],
                        "spans_mm": tabs["spans_mm"],
                    },
                }
            ),
            "material_profile_known": settings["material"] in MATERIAL_PROFILES,
            "holding_tabs_placed": bool(
                tabs.get("applied")
                and tabs.get("count", 0) >= 2
                and any(item["tab_applied"] for item in profile_passes)
            ),
            "drill_pecking_configured": all(
                operation.get("type") != "drill"
                or float(operation.get("peck_depth_mm", 0.0)) > 0.0
                for operation in operations
            ),
            "controller_dialect_defined": bool(CONTROLLER_DIALECT),
        },
        "limitations": [
            "Deterministic 2.5-D template CAM only; advanced templates use turning, 3-D surface, indexed 4-axis, or indexed 5-axis plans. No arbitrary B-rep surface strategies, rest machining, collision simulation, or post-processor tuning.",
            f"Controller dialect is {CONTROLLER_DIALECT}: absolute G0/G1 with G43 H tool length offset, M8/M9 coolant, and explicit G0/G1 peck drilling; no canned cycles, arcs, incremental moves, or subprograms. Confirm the target controller supports this dialect before machining.",
            "Holding tabs are raised on the outer through profile; remove them after machining and confirm that the workholding, clamps and sacrificial board suit the real setup.",
            "Generated G-code is a starting plan. Verify tooling, work holding, feeds, speeds, offsets, and machine post requirements before machining. It is not machine certification.",
            "Wedge-2d has no CAD thickness parameter; stock thickness defaults to 6 mm and can be set with cam.stock_thickness_mm.",
            "Machine validation includes declared profile limits, rapid-clearance, and configured tool-reach checks; it is not full collision simulation, dynamics, or machine certification.",
            "Feeds and speeds come from a small material profile table and may be overridden with cam.feed_mm_min, cam.plunge_mm_min and cam.spindle_rpm; confirm tooling manufacturer data and accepted shop practice.",
        ],
    }
    plan["checks"]["toolpath_within_stock"] = _toolpath_within_stock(plan)
    return plan


def _render_tabbed_closed_path(
    lines: list[str],
    points: list[list[float]],
    *,
    z_mm: float,
    tabs: dict[str, Any],
    feed_mm_min: float,
    plunge_mm_min: float,
) -> None:
    if len(points) < 3:
        raise ValueError("CAM profile needs at least three points")
    tab_z_mm = float(tabs["tab_z_mm"])
    spans = [[float(start), float(end)] for start, end in tabs["spans_mm"]]
    if _inside_tab_spans(0.0, spans):
        raise ValueError("holding tab spans cross the outer profile start point")
    inside = False
    arc = 0.0
    point_count = len(points)
    for index in range(point_count):
        p0 = points[index]
        p1 = points[(index + 1) % point_count]
        segment_length = _distance(p0, p1)
        if not math.isfinite(segment_length) or segment_length <= 1e-12:
            raise ValueError("CAM profile has a zero-length edge")
        segment_start = arc
        segment_end = arc + segment_length
        boundaries = {segment_start, segment_end}
        for start, end in spans:
            for boundary in (start, end):
                if segment_start + 1e-9 < boundary < segment_end - 1e-9:
                    boundaries.add(boundary)
        ordered = sorted(boundaries)
        for left, right in zip(ordered, ordered[1:]):
            if right - left <= 1e-9:
                continue
            midpoint = (left + right) / 2.0
            inside_subspan = any(
                start < midpoint < end for start, end in spans
            )
            if inside_subspan != inside:
                if inside_subspan:
                    lines.append(f"G0 Z{_format(tab_z_mm)}")
                else:
                    lines.append(f"G1 Z{_format(z_mm)} F{_format(plunge_mm_min)}")
                inside = inside_subspan
            ratio = (right - segment_start) / segment_length
            x = p0[0] + (p1[0] - p0[0]) * ratio
            y = p0[1] + (p1[1] - p0[1]) * ratio
            lines.append(f"G1 X{_format(x)} Y{_format(y)} F{_format(feed_mm_min)}")
        arc = segment_end
    if inside:
        raise ValueError("holding tab spans cross the outer profile end point")


def _render_gcode(plan: dict[str, Any]) -> str:
    tools = {tool["id"]: tool for tool in plan["tools"]}
    single_tool = len(tools) == 1
    safe_z_mm = plan["safe_z_mm"]
    material = plan["material"]
    lines: list[str] = [
        "%",
        f"(AEROFORGE CAM {CAM_GENERATOR_VERSION})",
        f"(TEMPLATE: {plan['template']})",
        f"(PROCESS: {plan['process']})",
        "(UNITS: mm)",
        "(PROVENANCE: DETERMINISTIC_CAM_GENERATED)",
        "(WORK_ORIGIN: part XY datum at stock top, Z=0 top surface)",
        "(RELEASE GATE: REQUIRES HUMAN REVIEW - NOT MACHINE CERTIFIED)",
        f"(CONTROLLER DIALECT: {CONTROLLER_DIALECT})",
        f"(MATERIAL: {material['key']} - {material['label']})",
        "G21",
        "G90",
        "G94",
        "G17",
        "G40",
        "G49",
        "G54",
        f"G0 Z{_format(safe_z_mm)}",
    ]
    current_tool_id: str | None = None
    for operation in plan["operations"]:
        tool = tools[operation["tool"]]
        lines.append(f"(OP: {operation['id']})")
        if current_tool_id != tool["id"]:
            if current_tool_id is not None:
                # Never change a tool at cutting depth; cancel any prior
                # length offset before the tool change and re-apply the new one.
                lines.append(f"G0 Z{_format(safe_z_mm)}")
                lines.append("G49")
            if single_tool:
                # A single-tool plan must run on a machine without automatic
                # tool change; name the tool in a comment instead of emitting
                # T/M6 commands that require ATC.
                lines.append(f"(TOOL: T{tool['number']})")
            else:
                lines.append(f"T{tool['number']} M6")
            lines.append(f"G43 H{tool['number']} Z{_format(safe_z_mm)}")
            current_tool_id = tool["id"]
        lines.append(f"S{int(tool['spindle_rpm'])} M3")
        lines.append("M8")
        if operation["type"] == "drill":
            peck_depth_mm = float(operation.get("peck_depth_mm", 0.0))
            if peck_depth_mm <= 0.0:
                raise ValueError("drill operation is missing a positive peck depth")
            for hole_index, hole in enumerate(operation["holes"]):
                if hole_index == 0:
                    lines.append(f"G0 Z{_format(safe_z_mm)}")
                lines.append(f"G0 X{_format(hole['x_mm'])} Y{_format(hole['y_mm'])}")
                for peck_z in _peck_depths(float(hole["depth_mm"]), peck_depth_mm):
                    lines.append(
                        f"G1 Z{_format(peck_z)} F{_format(operation['plunge_mm_min'])}"
                    )
                    if abs(peck_z - float(hole["depth_mm"])) > 1e-9:
                        lines.append(f"G0 Z{_format(safe_z_mm)}")
                lines.append(f"G0 Z{_format(safe_z_mm)}")
        elif operation["type"] in ("profile", "pocket"):
            tabs = operation.get("tabs") if operation["type"] == "profile" else None
            if operation["type"] == "profile" and not isinstance(tabs, dict):
                raise ValueError("outer profile is missing holding-tab metadata")
            tabbed_passes = 0
            for path_pass in operation["passes"]:
                points = path_pass["points_mm"]
                if not points:
                    raise ValueError("CAM profile pass has no points")
                start = points[0]
                lines.append(f"G0 Z{_format(safe_z_mm)}")
                lines.append(f"G0 X{_format(start[0])} Y{_format(start[1])}")
                lines.append(
                    f"G1 Z{_format(path_pass['z_mm'])} F{_format(operation['plunge_mm_min'])}"
                )
                if operation["type"] == "profile" and path_pass.get("tab_applied"):
                    if not isinstance(tabs, dict) or not tabs.get("applied"):
                        raise ValueError("holding-tab metadata is not active for this profile")
                    _render_tabbed_closed_path(
                        lines,
                        points,
                        z_mm=float(path_pass["z_mm"]),
                        tabs=tabs,
                        feed_mm_min=float(operation["feed_mm_min"]),
                        plunge_mm_min=float(operation["plunge_mm_min"]),
                    )
                    tabbed_passes += 1
                else:
                    for x, y in points[1:]:
                        lines.append(
                            f"G1 X{_format(x)} Y{_format(y)} F{_format(operation['feed_mm_min'])}"
                        )
                    if operation.get("closed"):
                        lines.append(
                            f"G1 X{_format(start[0])} Y{_format(start[1])} F{_format(operation['feed_mm_min'])}"
                        )
                lines.append(f"G0 Z{_format(safe_z_mm)}")
            if operation["type"] == "profile" and tabbed_passes < 1:
                raise ValueError("outer profile has no holding-tab pass in G-code")
        else:
            raise ValueError(f"unsupported CAM operation type: {operation['type']!r}")
        lines.append(f"G0 Z{_format(safe_z_mm)}")
        lines.append("M9")
        lines.append("M5")
    lines.extend(["G49", "M30", "%"])
    return "\n".join(lines) + "\n"


def _fixed_tool_reach_check(
    plan: dict[str, Any], max_tool_length_mm: float | None
) -> dict[str, Any]:
    """Check fixed-template cutting depth against an optional tool overhang."""
    depths: list[float] = []
    for operation in plan["operations"]:
        for path_pass in operation.get("passes", []):
            depths.append(float(path_pass["z_mm"]))
        for hole in operation.get("holes", []):
            depths.append(float(hole["depth_mm"]))
    deepest = min(depths) if depths else 0.0
    part_top_mm = float(plan["stock"]["bounds_mm"]["z"][1])
    required_reach = max(0.0, part_top_mm - deepest)
    violations: list[str] = []
    if (
        max_tool_length_mm is not None
        and required_reach > float(max_tool_length_mm) + 1e-6
    ):
        violations.append(
            f"required tool reach {_format(required_reach)} mm exceeds "
            f"max_tool_length_mm {_format(float(max_tool_length_mm))} mm"
        )
    return {
        "checked": max_tool_length_mm is not None,
        "passed": not violations,
        "required_reach_mm": _clean(required_reach),
        "max_tool_length_mm": (
            None if max_tool_length_mm is None else _clean(float(max_tool_length_mm))
        ),
        "violations": violations,
    }


def _remove_stale_outputs(outdir: Path, stem: str) -> None:
    """Remove a previous fixed-template CAM result before a new attempt."""
    for path in (outdir / f"{stem}.gcode", outdir / "cam-plan.json"):
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            raise ValueError(f"stale CAM output path is not a file: {path.name}")


def generate_cam(
    request: dict[str, Any],
    geometry_metadata: dict[str, Any],
    outdir: Path,
) -> dict[str, Any]:
    """Validate inputs, build a toolpath plan, and write G-code plus plan JSON."""
    out_path = Path(outdir)
    template_hint = request.get("template") if isinstance(request, dict) else None
    if isinstance(template_hint, str):
        stem_hint = CAM_STEM_BY_TEMPLATE.get(template_hint)
        if stem_hint is not None:
            _remove_stale_outputs(out_path, stem_hint)
    validated = validate_cad_request(request)
    template = validated["template"]
    if template in GENERAL_CAM_TEMPLATES:
        _check_geometry_metadata(validated, geometry_metadata)
        cam_settings = validated.get("cam")
        if not isinstance(cam_settings, dict):
            raise ValueError(
                f"{template} requires cam.process, cam.process_parameters, and cam.machine"
            )
        process = cam_settings.get("process")
        if not isinstance(process, str) or process not in ADVANCED_PROCESSES:
            raise ValueError(
                f"{template} requires an advanced cam.process: {', '.join(ADVANCED_PROCESSES)}"
            )
        process_parameters = cam_settings.get("process_parameters")
        if not isinstance(process_parameters, dict):
            raise ValueError(f"{template} requires cam.process_parameters as a JSON object")
        machine = cam_settings.get("machine")
        if not isinstance(machine, dict):
            raise ValueError(f"{template} requires cam.machine as a JSON object")
        return generate_advanced_cam(
            validated,
            geometry_metadata,
            out_path,
            stem=CAM_STEM_BY_TEMPLATE[template],
            process=process,
            parameters=process_parameters,
            machine=machine,
        )
    plan = _build_plan(validated, geometry_metadata)
    gcode_text = _render_gcode(plan)
    gcode_bytes = gcode_text.encode("utf-8")
    outdir = out_path
    outdir.mkdir(parents=True, exist_ok=True)
    stem = CAM_STEM_BY_TEMPLATE[template]
    gcode_path = outdir / f"{stem}.gcode"
    plan_path = outdir / "cam-plan.json"
    plan["gcode"] = {
        "path": gcode_path.name,
        "sha256": None,
        "bytes": 0,
        "written": False,
    }
    plan["checks"]["gcode_nonempty"] = bool(
        gcode_bytes
        and gcode_text.startswith("%\n")
        and gcode_text.rstrip().endswith("M30\n%")
    )
    cam_settings = validated.get("cam") or {}
    machine = cam_settings.get("machine")
    check_machine = (
        validate_machine_profile(machine)
        if machine is not None
        else _default_machine("milling_2_5d")
    )
    required_clearance_z = _clean(
        float(plan["stock"]["bounds_mm"]["z"][1])
        + float(check_machine["min_clearance_mm"])
    )
    rapid_check = _milling_rapid_clearance_check(gcode_text, required_clearance_z)
    reach_check = _fixed_tool_reach_check(
        plan, check_machine.get("max_tool_length_mm")
    )
    plan["toolpath_checks"] = {
        "rapid_clearance": rapid_check,
        "tool_reach": reach_check,
        "simultaneous_rotary_rate": {
            "checked": False,
            "passed": True,
            "max_rotary_speed_deg_min": None,
            "max_rate_deg_min": None,
            "violations": [],
        },
    }
    plan["checks"]["rapid_clearance"] = bool(rapid_check["passed"])
    plan["checks"]["tool_reach"] = bool(reach_check["passed"])
    if machine is not None:
        machine_validation = validate_gcode_against_machine(gcode_text, machine)
        plan["machine"] = machine_validation["machine"]
        plan["machine_validation"] = machine_validation
        plan["checks"]["machine_validation"] = bool(machine_validation["passed"])
    plan["passed"] = all(bool(value) for value in plan["checks"].values())
    if plan["passed"]:
        plan["gcode"] = {
            "path": gcode_path.name,
            "sha256": hashlib.sha256(gcode_bytes).hexdigest(),
            "bytes": len(gcode_bytes),
            "written": True,
        }
        gcode_path.write_bytes(gcode_bytes)
    else:
        # Failed checks must not leave a machinable G-code artifact behind.
        if gcode_path.is_symlink() or gcode_path.is_file():
            gcode_path.unlink()
    plan_path.write_text(
        json.dumps(plan, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    if not plan["passed"]:
        failed = sorted(key for key, value in plan["checks"].items() if not value)
        raise ValueError(f"CAM checks failed: {', '.join(failed) or 'unknown check'}")
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--request",
        type=Path,
        required=True,
        help="Path to a JSON typed CAD request (schema aeroforge.cad-request.v1)",
    )
    parser.add_argument(
        "--metadata",
        type=Path,
        default=None,
        help="Path to faces.json geometry metadata (default: <outdir>/faces.json)",
    )
    parser.add_argument("--outdir", type=Path, default=Path("build/cam"))
    args = parser.parse_args()
    try:
        request = json.loads(args.request.read_text(encoding="utf-8"))
        metadata_path = args.metadata if args.metadata is not None else args.outdir / "faces.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        result = generate_cam(request, metadata, args.outdir)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, RuntimeError) as exc:
        raise SystemExit(f"CAM generation failed: {exc}") from exc
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
