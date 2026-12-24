"""Deterministic CadQuery templates for the supported CAD vertical.

Only approved parametric templates are built. The output shape and its stable
geometric tag descriptors are used by the adapter for STEP re-import QA and by
the mesher for tag-driven boundary assignment.
"""
from __future__ import annotations

import math
from typing import Any

from .cad_contract import validate_cad_request

_OCC_POOL_CONFIGURED = False


def _require_cadquery():
    try:
        import cadquery as cq
    except ImportError as exc:  # pragma: no cover - exercised only without the cad extra
        raise RuntimeError(
            "CadQuery is unavailable; install the locked integration[cad] dependencies"
        ) from exc
    if getattr(cq, "__version__", None) != "2.5.2":
        raise RuntimeError(f"expected pinned CadQuery 2.5.2, got {getattr(cq, '__version__', 'unknown')}")
    # Keep OpenCASCADE boolean and parallel helpers single-threaded. The engine
    # runs under a per-UID process/thread cap (exec_limited RLIMIT_NPROC=64),
    # where OCC can block if it cannot create worker threads. Initializing the
    # default OSD pool with one thread avoids that thread creation entirely.
    global _OCC_POOL_CONFIGURED
    if not _OCC_POOL_CONFIGURED:
        from OCP.OSD import OSD_ThreadPool
        pool = OSD_ThreadPool.DefaultPool_s(1)
        pool.SetNbDefaultThreadsToLaunch(1)
        _OCC_POOL_CONFIGURED = True
    return cq


def _clean(value: float) -> float:
    number = float(value)
    return 0.0 if abs(number) < 1e-15 else number


def _bbox(shape_entity: Any) -> list[float]:
    box = shape_entity.BoundingBox()
    return [
        _clean(box.xmin),
        _clean(box.ymin),
        _clean(box.zmin),
        _clean(box.xmax),
        _clean(box.ymax),
        _clean(box.zmax),
    ]


def _center(shape_entity: Any) -> list[float]:
    center = shape_entity.Center()
    return [_clean(center.x), _clean(center.y), _clean(center.z)]


def _descriptor_key(descriptor: dict[str, Any]) -> tuple[float, ...]:
    metric = descriptor.get("length_m", descriptor.get("area_m2", 0.0))
    return tuple(round(float(value), 9) for value in [*descriptor["bbox_m"], *descriptor["center_m"], metric])


def describe_shape_entities(shape: Any, entity_type: str) -> list[dict[str, Any]]:
    """Return canonical geometric descriptors for edges or faces of a CadQuery shape.

    Descriptors deliberately contain only geometry derived from the shape itself
    (bounding box, centre, length/area), so the same function can describe a
    freshly built shape and its STEP re-import for one-to-one tag matching.
    """
    if entity_type == "edge":
        descriptors = [
            {
                "entity_type": "edge",
                "bbox_m": _bbox(edge),
                "center_m": _center(edge),
                "length_m": _clean(edge.Length()),
            }
            for edge in shape.Edges()
        ]
    elif entity_type == "face":
        descriptors = [
            {
                "entity_type": "face",
                "bbox_m": _bbox(face),
                "center_m": _center(face),
                "area_m2": _clean(face.Area()),
            }
            for face in shape.Faces()
        ]
    else:
        raise ValueError("entity_type must be 'edge' or 'face'")
    descriptors.sort(key=_descriptor_key)
    return descriptors


def _build_wedge_2d(cq, parameters: dict[str, float]) -> tuple[Any, dict[str, Any]]:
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
    wire = cq.Workplane("XY").polyline(outline).close().val()
    face = cq.Face.makeFromWires(wire)
    if not face.isValid():
        raise RuntimeError("CadQuery produced an invalid wedge face")

    edges = describe_shape_entities(face, "edge")
    scale = max(abs(x0), abs(x1), height, 1.0)
    tol = scale * 1e-7
    tags: dict[str, list[dict[str, Any]]] = {"inlet": [], "outlet": [], "farfield": [], "wall": []}
    for descriptor in edges:
        xmin, ymin, _zmin, xmax, ymax, _zmax = descriptor["bbox_m"]
        if abs(xmin - x0) <= tol and abs(xmax - x0) <= tol:
            tags["inlet"].append(descriptor)
        elif abs(xmin - x1) <= tol and abs(xmax - x1) <= tol:
            tags["outlet"].append(descriptor)
        elif abs(ymin - height) <= tol and abs(ymax - height) <= tol:
            tags["farfield"].append(descriptor)
        else:
            tags["wall"].append(descriptor)
    counts = {name: len(items) for name, items in tags.items()}
    if counts != {"inlet": 1, "outlet": 1, "farfield": 1, "wall": 3}:
        raise RuntimeError(f"wedge boundary tag classification failed: {counts}")
    if sum(counts.values()) != len(edges):
        raise RuntimeError("wedge boundary tags do not cover every edge exactly once")

    expected = {
        "dimension": 2,
        "artifact_stem": "wedge",
        "expected_bounds_m": {
            "x": [_clean(x0), _clean(x1)],
            "y": [_clean(0.0), _clean(height)],
            "z": [0.0, 0.0],
        },
        "expected_area_m2": _clean(face.Area()),
        "expected_volume_m3": None,
        "tags": tags,
    }
    return face, expected


def _build_mounting_bracket_3d(cq, parameters: dict[str, float]) -> tuple[Any, dict[str, Any]]:
    length = parameters["length_m"]
    width = parameters["width_m"]
    thickness = parameters["thickness_m"]
    hole_diameter = parameters["hole_diameter_m"]
    hole_inset = parameters["hole_inset_m"]
    corner_radius = parameters["corner_radius_m"]
    shortest = min(length, width)

    plate = cq.Workplane("XY").rect(length, width).extrude(thickness)
    if corner_radius > 0.0:
        plate = plate.edges("|Z").fillet(corner_radius)
    hole_radius = hole_diameter / 2.0
    hole_centers = [
        (sx * (length / 2.0 - hole_inset), sy * (width / 2.0 - hole_inset))
        for sx in (-1.0, 1.0)
        for sy in (-1.0, 1.0)
    ]
    holes = (
        cq.Workplane("XY")
        .pushPoints(hole_centers)
        .circle(hole_radius)
        .extrude(thickness)
    )
    shape = plate.cut(holes).val()
    if not shape.isValid():
        raise RuntimeError("CadQuery produced an invalid mounting bracket solid")
    solids = shape.Solids()
    if len(solids) != 1:
        raise RuntimeError(f"mounting bracket must be one solid; got {len(solids)}")

    faces = describe_shape_entities(shape, "face")
    tol = max(1e-7, shortest * 1e-5)
    hole_tol = max(1e-7, shortest * 1e-4)
    tags: dict[str, list[dict[str, Any]]] = {
        "base_bottom": [],
        "base_top": [],
        "outer_wall": [],
        "mounting_holes": [],
    }
    for descriptor in faces:
        _xmin, _ymin, zmin, _xmax, _ymax, zmax = descriptor["bbox_m"]
        cx, cy, _cz = descriptor["center_m"]
        if abs(zmin) <= tol and abs(zmax) <= tol:
            tags["base_bottom"].append(descriptor)
        elif abs(zmin - thickness) <= tol and abs(zmax - thickness) <= tol:
            tags["base_top"].append(descriptor)
        elif any(math.hypot(cx - hx, cy - hy) <= hole_tol for hx, hy in hole_centers):
            tags["mounting_holes"].append(descriptor)
        else:
            tags["outer_wall"].append(descriptor)

    if len(tags["base_bottom"]) != 1 or len(tags["base_top"]) != 1:
        raise RuntimeError(
            "mounting bracket base face classification failed: "
            f"bottom={len(tags['base_bottom'])}, top={len(tags['base_top'])}"
        )
    if len(tags["mounting_holes"]) != 4:
        raise RuntimeError(f"expected four mounting hole faces; got {len(tags['mounting_holes'])}")
    if not tags["outer_wall"]:
        raise RuntimeError("mounting bracket has no outer wall faces")
    if sum(len(items) for items in tags.values()) != len(faces):
        raise RuntimeError("mounting bracket tags do not cover every face exactly once")

    expected = {
        "dimension": 3,
        "artifact_stem": "part",
        "expected_bounds_m": {
            "x": [_clean(-length / 2.0), _clean(length / 2.0)],
            "y": [_clean(-width / 2.0), _clean(width / 2.0)],
            "z": [0.0, _clean(thickness)],
        },
        "expected_area_m2": _clean(shape.Area()),
        "expected_volume_m3": _clean(shape.Volume()),
        "tags": tags,
    }
    return shape, expected


def _build_flange_3d(cq, parameters: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    outer_diameter = parameters["outer_diameter_m"]
    thickness = parameters["thickness_m"]
    bore_diameter = parameters["bore_diameter_m"]
    bolt_circle_diameter = parameters["bolt_circle_diameter_m"]
    bolt_hole_diameter = parameters["bolt_hole_diameter_m"]
    bolt_hole_count = int(parameters["bolt_hole_count"])
    outer_radius = outer_diameter / 2.0
    bolt_circle_radius = bolt_circle_diameter / 2.0
    bolt_hole_radius = bolt_hole_diameter / 2.0
    bolt_centers = [
        (
            bolt_circle_radius * math.cos(2.0 * math.pi * index / bolt_hole_count),
            bolt_circle_radius * math.sin(2.0 * math.pi * index / bolt_hole_count),
        )
        for index in range(bolt_hole_count)
    ]

    plate = cq.Workplane("XY").circle(outer_radius).extrude(thickness)
    bore = cq.Workplane("XY").circle(bore_diameter / 2.0).extrude(thickness)
    bolt_holes = (
        cq.Workplane("XY")
        .pushPoints(bolt_centers)
        .circle(bolt_hole_radius)
        .extrude(thickness)
    )
    shape = plate.cut(bore).cut(bolt_holes).val()
    if not shape.isValid():
        raise RuntimeError("CadQuery produced an invalid flange solid")
    solids = shape.Solids()
    if len(solids) != 1:
        raise RuntimeError(f"flange must be one solid; got {len(solids)}")

    faces = describe_shape_entities(shape, "face")
    tol = max(1e-7, outer_diameter * 1e-5)
    position_tol = max(1e-7, outer_diameter * 1e-4)
    diameter_tol = max(1e-6, outer_diameter * 1e-4)
    tags: dict[str, list[dict[str, Any]]] = {
        "base_bottom": [],
        "base_top": [],
        "outer_wall": [],
        "center_bore": [],
        "mounting_holes": [],
    }
    for descriptor in faces:
        xmin, _ymin, zmin, xmax, _ymax, zmax = descriptor["bbox_m"]
        cx, cy, _cz = descriptor["center_m"]
        if abs(zmin) <= tol and abs(zmax) <= tol:
            tags["base_bottom"].append(descriptor)
        elif abs(zmin - thickness) <= tol and abs(zmax - thickness) <= tol:
            tags["base_top"].append(descriptor)
        elif abs(zmin) <= tol and abs(zmax - thickness) <= tol:
            if any(math.hypot(cx - hx, cy - hy) <= position_tol for hx, hy in bolt_centers):
                tags["mounting_holes"].append(descriptor)
            elif math.hypot(cx, cy) <= position_tol:
                span_x = xmax - xmin
                if abs(span_x - outer_diameter) <= diameter_tol:
                    tags["outer_wall"].append(descriptor)
                elif abs(span_x - bore_diameter) <= diameter_tol:
                    tags["center_bore"].append(descriptor)
                else:
                    raise RuntimeError("flange cylindrical face diameter classification failed")
            else:
                raise RuntimeError("flange cylindrical face center classification failed")
        else:
            raise RuntimeError("flange face z-range classification failed")

    if len(tags["base_bottom"]) != 1 or len(tags["base_top"]) != 1:
        raise RuntimeError(
            "flange base face classification failed: "
            f"bottom={len(tags['base_bottom'])}, top={len(tags['base_top'])}"
        )
    if len(tags["outer_wall"]) != 1:
        raise RuntimeError(f"expected one outer wall face; got {len(tags['outer_wall'])}")
    if len(tags["center_bore"]) != 1:
        raise RuntimeError(f"expected one center bore face; got {len(tags['center_bore'])}")
    if len(tags["mounting_holes"]) != bolt_hole_count:
        raise RuntimeError(
            f"expected {bolt_hole_count} bolt hole faces; got {len(tags['mounting_holes'])}"
        )
    if sum(len(items) for items in tags.values()) != len(faces):
        raise RuntimeError("flange tags do not cover every face exactly once")

    expected = {
        "dimension": 3,
        "artifact_stem": "flange",
        "expected_bounds_m": {
            "x": [_clean(-outer_radius), _clean(outer_radius)],
            "y": [_clean(-outer_radius), _clean(outer_radius)],
            "z": [0.0, _clean(thickness)],
        },
        "expected_area_m2": _clean(shape.Area()),
        "expected_volume_m3": _clean(shape.Volume()),
        "tags": tags,
    }
    return shape, expected


def build_cad_shape(request: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    """Validate a CAD request and build its deterministic CadQuery shape.

    Returns ``(shape, expected_meta)``. ``expected_meta`` contains the expected
    bounds, area/volume, and stable tag descriptors used by STEP QA.
    """
    validated = validate_cad_request(request)
    cq = _require_cadquery()
    template = validated["template"]
    parameters = validated["parameters"]
    if template == "wedge-2d":
        shape, expected = _build_wedge_2d(cq, parameters)
    elif template == "mounting-bracket-3d":
        shape, expected = _build_mounting_bracket_3d(cq, parameters)
    elif template == "flange-3d":
        shape, expected = _build_flange_3d(cq, parameters)
    elif template in ("general-3d", "step-import-3d", "assembly-3d"):
        from .general_cad import build_general_shape

        shape, expected = build_general_shape(cq, template, parameters)
    else:  # pragma: no cover - validate_cad_request already rejects unknown templates
        raise ValueError(f"unknown CAD template: {template!r}")
    return shape, expected
