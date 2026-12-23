"""STEP re-import QA and stable-tag matching for the deterministic CAD vertical."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any

from .cad_templates import _require_cadquery, describe_shape_entities
from .step_units import step_import_unit


def shape_bounds(shape: Any) -> dict[str, list[float]]:
    box = shape.BoundingBox()
    return {
        "x": [float(box.xmin), float(box.xmax)],
        "y": [float(box.ymin), float(box.ymax)],
        "z": [float(box.zmin), float(box.zmax)],
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _valid_bounds(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    for axis in ("x", "y", "z"):
        pair = value.get(axis)
        if (
            not isinstance(pair, (list, tuple))
            or len(pair) != 2
            or not all(_finite_number(item) for item in pair)
        ):
            return False
        if float(pair[0]) > float(pair[1]):
            return False
    return True


def _descriptor_valid(descriptor: Any) -> bool:
    if not isinstance(descriptor, dict):
        return False
    entity_type = descriptor.get("entity_type")
    if entity_type not in ("edge", "face"):
        return False
    bbox = descriptor.get("bbox_m")
    center = descriptor.get("center_m")
    if (
        not isinstance(bbox, (list, tuple))
        or len(bbox) != 6
        or not all(_finite_number(item) for item in bbox)
        or not isinstance(center, (list, tuple))
        or len(center) != 3
        or not all(_finite_number(item) for item in center)
    ):
        return False
    metric_key = "length_m" if entity_type == "edge" else "area_m2"
    metric = descriptor.get(metric_key)
    return _finite_number(metric) and float(metric) > 0.0


def _expected_metadata_problem(expected: Any) -> str | None:
    if not isinstance(expected, dict):
        return "expected metadata must be a JSON object"
    dimension = expected.get("dimension")
    if isinstance(dimension, bool) or dimension not in (2, 3):
        return "expected dimension must be 2 or 3"
    bounds = expected.get("expected_bounds_m")
    if not _valid_bounds(bounds):
        return "expected_bounds_m must contain finite ordered x, y, and z bounds"
    area = expected.get("expected_area_m2")
    if not _finite_number(area) or float(area) <= 0.0:
        return "expected_area_m2 must be a finite positive number"
    volume = expected.get("expected_volume_m3")
    if dimension == 3:
        if not _finite_number(volume) or float(volume) <= 0.0:
            return "expected_volume_m3 must be a finite positive number for 3-D geometry"
    elif volume is not None:
        return "expected_volume_m3 must be null for 2-D geometry"
    if "solid_count" in expected:
        solid_count = expected["solid_count"]
        if (
            isinstance(solid_count, bool)
            or not isinstance(solid_count, int)
            or solid_count < (1 if dimension == 3 else 0)
        ):
            return "expected solid_count must be a non-negative whole number (at least 1 for 3-D)"
    tags = expected.get("tags")
    if not isinstance(tags, dict) or not tags:
        return "expected tags must be a non-empty object"
    face_tag_count = 0
    for tag_name, items in tags.items():
        if not isinstance(tag_name, str) or not tag_name.strip():
            return "expected tag names must be non-empty strings"
        if not isinstance(items, list) or not items:
            return f"expected tag {tag_name!r} must contain at least one descriptor"
        if not all(_descriptor_valid(item) for item in items):
            return f"expected tag {tag_name!r} contains an invalid descriptor"
        face_tag_count += sum(1 for item in items if item["entity_type"] == "face")
    if dimension == 3 and face_tag_count == 0:
        return "expected tags for 3-D geometry must include at least one face descriptor"
    return None


def _bounds_match(actual: Any, expected: Any, tol: float) -> bool:
    if not _valid_bounds(actual) or not _valid_bounds(expected):
        return False
    for axis in ("x", "y", "z"):
        for index in (0, 1):
            if abs(float(actual[axis][index]) - float(expected[axis][index])) > tol:
                return False
    return True


def _close(actual: float, expected: float, tol: float) -> bool:
    return math.isfinite(actual) and math.isfinite(expected) and abs(actual - expected) <= tol


def _span(expected: dict[str, Any]) -> float:
    bounds = expected["expected_bounds_m"]
    spans = [
        abs(float(bounds[axis][1]) - float(bounds[axis][0]))
        for axis in ("x", "y", "z")
    ]
    return max(*spans, 1e-3)


def _metric(descriptor: dict[str, Any]) -> float:
    if descriptor["entity_type"] == "edge":
        return float(descriptor["length_m"])
    return float(descriptor["area_m2"])


def _descriptor_distance(
    expected: dict[str, Any],
    actual: dict[str, Any],
    *,
    bbox_tol: float,
    center_tol: float,
) -> float | None:
    if expected.get("entity_type") != actual.get("entity_type"):
        return None
    expected_bbox = expected["bbox_m"]
    actual_bbox = actual["bbox_m"]
    expected_center = expected["center_m"]
    actual_center = actual["center_m"]
    bbox_error = max(abs(float(a) - float(b)) for a, b in zip(expected_bbox, actual_bbox))
    center_error = max(abs(float(a) - float(b)) for a, b in zip(expected_center, actual_center))
    expected_metric = _metric(expected)
    actual_metric = _metric(actual)
    metric_tol = max(1e-12, abs(expected_metric) * 1e-5, 1e-12)
    metric_error = abs(expected_metric - actual_metric)
    if bbox_error > bbox_tol or center_error > center_tol or metric_error > metric_tol:
        return None
    return bbox_error + center_error + metric_error


def verify_step_artifact(
    step_path: Path,
    built_shape: Any,
    expected: dict[str, Any],
    *,
    template: str | None = None,
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """Re-import a STEP file and verify geometry and stable tag coverage.

    Returns ``(qa_report, matched_tags)``. The caller writes the report and
    decides whether to fail closed; this helper never raises for a bad STEP
    file, so a failed QA report can still be recorded.
    """
    cq = _require_cadquery()
    step = Path(step_path)
    step_exists = step.is_file()
    step_bytes = step.stat().st_size if step_exists else 0
    step_sha = _sha256(step) if step_exists else None

    expected_problem = _expected_metadata_problem(expected)
    if expected_problem is not None:
        try:
            built_valid = bool(built_shape.isValid())
        except Exception:  # noqa: BLE001 - malformed expected metadata must fail closed
            built_valid = False
        report: dict[str, Any] = {
            "schema": "aeroforge.geometry-qa.v1",
            "passed": False,
            "tool": {"name": "CadQuery", "version": cq.__version__, "kernel": "OpenCascade"},
            "units": "m",
            "step": {"path": step.name, "sha256": step_sha, "bytes": step_bytes},
            "checks": {
                "built_shape_valid": built_valid,
                "step_nonempty": bool(step_exists and step_bytes > 0),
                "expected_metadata_valid": False,
            },
            "expected": {
                "bounds_m": None,
                "area_m2": None,
                "volume_m3": None,
                "solid_count": None,
                "face_count": None,
                "edge_count": None,
                "error": expected_problem,
            },
            "actual": {
                "bounds_m": None,
                "area_m2": None,
                "volume_m3": None,
                "solid_count": None,
                "face_count": None,
                "edge_count": None,
                "reimport_error": "skipped because expected metadata is invalid",
            },
            "tag_match": {"matched": {}, "missing": [], "unexpected": []},
            "limitations": [
                "STEP re-import QA verifies geometric consistency and stable tagged entities; it is not certification-grade translator validation.",
                "Only approved templates are supported; model repair and fully arbitrary unconstrained CAD are not implemented.",
            ],
        }
        if template is not None:
            report["template"] = template
        return report, {}

    span = _span(expected)
    bbox_tol = max(1e-8, span * 1e-6)
    center_tol = max(1e-7, span * 1e-5)

    expected_bounds = expected["expected_bounds_m"]
    expected_area = float(expected["expected_area_m2"])
    expected_volume = expected["expected_volume_m3"]
    built_counts = {
        "solid_count": len(built_shape.Solids()),
        "face_count": len(built_shape.Faces()),
        "edge_count": len(built_shape.Edges()),
    }
    expected_solid_count = int(
        expected.get("solid_count", 1 if expected["dimension"] == 3 else 0)
    )
    checks: dict[str, bool] = {
        "built_shape_valid": bool(built_shape.isValid()),
        "step_nonempty": bool(step_exists and step_bytes > 0),
        "expected_metadata_valid": True,
    }

    reimported = None
    reimport_error: str | None = None
    if checks["step_nonempty"]:
        try:
            # QA compares against metre metadata, so always import as metres even
            # when a caller invokes this helper outside build_cad's context.
            with step_import_unit("M"):
                reimported = cq.importers.importStep(str(step)).val()
        except Exception as exc:  # noqa: BLE001 - record any STEP import failure as QA failure
            reimport_error = f"{type(exc).__name__}: {exc}"[:512]

    reimport_valid = False
    actual_bounds = None
    actual_area: float | None = None
    actual_volume: float | None = None
    actual_counts = None
    if reimported is not None:
        try:
            reimport_valid = bool(reimported.isValid())
            actual_bounds = shape_bounds(reimported)
            actual_area = float(reimported.Area())
            if expected["dimension"] == 3:
                try:
                    actual_volume = float(reimported.Volume())
                except Exception:  # noqa: BLE001 - a non-solid cannot satisfy volume QA
                    actual_volume = None
            actual_counts = {
                "solid_count": len(reimported.Solids()),
                "face_count": len(reimported.Faces()),
                "edge_count": len(reimported.Edges()),
            }
        except Exception as exc:  # noqa: BLE001 - record any reimport inspection failure as QA failure
            reimport_error = f"{type(exc).__name__}: {exc}"[:512]
            reimport_valid = False
            reimported = None
            actual_bounds = None
            actual_area = None
            actual_volume = None
            actual_counts = None
    checks["reimport_valid"] = reimport_valid
    checks["actual_bounds_valid"] = bool(
        actual_bounds is not None and _valid_bounds(actual_bounds)
    )
    checks["bounds_match"] = bool(
        actual_bounds is not None and _bounds_match(actual_bounds, expected_bounds, bbox_tol)
    )
    checks["entity_counts_match"] = bool(
        actual_counts is not None and actual_counts == built_counts
    )
    checks["solid_count_match"] = bool(
        built_counts["solid_count"] == expected_solid_count
        and actual_counts is not None
        and actual_counts["solid_count"] == expected_solid_count
    )
    checks["area_match"] = bool(
        actual_area is not None
        and _close(actual_area, expected_area, max(1e-12, abs(expected_area) * 1e-5))
        and _close(float(built_shape.Area()), expected_area, max(1e-12, abs(expected_area) * 1e-5))
    )
    if expected["dimension"] == 3:
        expected_volume_float = float(expected_volume)
        checks["volume_match"] = bool(
            actual_volume is not None
            and _close(actual_volume, expected_volume_float, max(1e-14, abs(expected_volume_float) * 1e-5))
            and _close(
                float(built_shape.Volume()),
                expected_volume_float,
                max(1e-14, abs(expected_volume_float) * 1e-5),
            )
        )
    else:
        checks["volume_match"] = True

    expected_types = sorted(
        {item["entity_type"] for items in expected["tags"].values() for item in items}
    )
    checks["expected_face_tags_nonempty"] = bool(
        expected["dimension"] != 3
        or any(
            item["entity_type"] == "face"
            for items in expected["tags"].values()
            for item in items
        )
    )
    built_entities: dict[str, list[dict[str, Any]]] = {}
    actual_entities: dict[str, list[dict[str, Any]]] = {}
    checks["tags_cover_all_entities"] = True
    for entity_type in expected_types:
        built_entities[entity_type] = describe_shape_entities(built_shape, entity_type)
        tagged_count = sum(
            1
            for items in expected["tags"].values()
            for item in items
            if item["entity_type"] == entity_type
        )
        if tagged_count != len(built_entities[entity_type]):
            checks["tags_cover_all_entities"] = False
        if reimported is not None:
            try:
                actual_entities[entity_type] = describe_shape_entities(
                    reimported, entity_type
                )
            except Exception:  # noqa: BLE001 - failed entity inspection is a QA failure
                actual_entities[entity_type] = []

    matched_tags: dict[str, list[dict[str, Any]]] = {name: [] for name in expected["tags"]}
    used: dict[str, set[int]] = {entity_type: set() for entity_type in expected_types}
    missing: list[dict[str, Any]] = []
    for tag_name, items in expected["tags"].items():
        for expected_descriptor in items:
            entity_type = expected_descriptor["entity_type"]
            candidates = actual_entities.get(entity_type, [])
            best_index: int | None = None
            best_distance: float | None = None
            for index, actual_descriptor in enumerate(candidates):
                if index in used[entity_type]:
                    continue
                distance = _descriptor_distance(
                    expected_descriptor,
                    actual_descriptor,
                    bbox_tol=bbox_tol,
                    center_tol=center_tol,
                )
                if distance is None:
                    continue
                if best_distance is None or distance < best_distance:
                    best_index = index
                    best_distance = distance
            if best_index is None:
                missing.append({"tag": tag_name, "descriptor": expected_descriptor})
                continue
            used[entity_type].add(best_index)
            matched_tags[tag_name].append(candidates[best_index])

    unexpected: list[dict[str, Any]] = []
    for entity_type, candidates in actual_entities.items():
        for index, actual_descriptor in enumerate(candidates):
            if index not in used[entity_type]:
                unexpected.append(actual_descriptor)
    checks["tags_match"] = bool(reimported is not None and not missing and not unexpected)
    checks["passed"] = all(checks.values())

    report: dict[str, Any] = {
        "schema": "aeroforge.geometry-qa.v1",
        "passed": bool(checks["passed"]),
        "tool": {"name": "CadQuery", "version": cq.__version__, "kernel": "OpenCascade"},
        "units": "m",
        "step": {
            "path": step.name,
            "sha256": step_sha,
            "bytes": step_bytes,
        },
        "checks": {key: value for key, value in checks.items() if key != "passed"},
        "expected": {
            "bounds_m": expected_bounds,
            "area_m2": expected_area,
            "volume_m3": expected_volume,
            "solid_count": expected_solid_count,
            "face_count": built_counts["face_count"],
            "edge_count": built_counts["edge_count"],
        },
        "actual": {
            "bounds_m": actual_bounds,
            "area_m2": actual_area,
            "volume_m3": actual_volume,
            "solid_count": actual_counts["solid_count"] if actual_counts else None,
            "face_count": actual_counts["face_count"] if actual_counts else None,
            "edge_count": actual_counts["edge_count"] if actual_counts else None,
            "reimport_error": reimport_error,
        },
        "tag_match": {
            "matched": {name: len(items) for name, items in matched_tags.items()},
            "missing": missing,
            "unexpected": unexpected,
        },
        "limitations": [
            "STEP re-import QA verifies geometric consistency and stable tagged entities; it is not certification-grade translator validation.",
            "Only approved templates are supported; model repair and fully arbitrary unconstrained CAD are not implemented.",
        ],
    }
    if template is not None:
        report["template"] = template
    return report, matched_tags
