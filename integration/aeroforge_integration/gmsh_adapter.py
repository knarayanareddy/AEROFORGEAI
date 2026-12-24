"""Metadata-tag-driven Gmsh meshing for 2-D planar and 3-D solid STEP files.

Boundary/region tags are read from the ``faces.json`` sidecar emitted by the
CAD adapter (schema ``aeroforge.geometry.v2``). Every Gmsh boundary entity must
match exactly one metadata descriptor by geometry fingerprint, and every
descriptor must match exactly one Gmsh entity. This replaces the old
wedge-only bounding-box extrema classifier and fails closed on missing,
ambiguous, or uncovered tags.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any

from .mesh import convert_msh22_to_su2

GEOMETRY_SCHEMA = "aeroforge.geometry.v2"
GMSH_VERSION = "4.13.1"
_TAG_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_MIN_3D_QUALITY = 0.01


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be a finite number")
    return float(value)


def _number_list(value: Any, count: int, label: str) -> list[float]:
    if not isinstance(value, list) or len(value) != count:
        raise ValueError(f"{label} must be a list of {count} finite numbers")
    return [_finite_number(item, f"{label}[{index}]") for index, item in enumerate(value)]


def _validate_descriptor(raw: Any, *, entity_type: str, label: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be an object")
    if raw.get("entity_type") != entity_type:
        raise ValueError(f"{label} must have entity_type={entity_type!r}")
    bbox = _number_list(raw.get("bbox_m"), 6, f"{label}.bbox_m")
    for low, high in ((0, 3), (1, 4), (2, 5)):
        if bbox[low] > bbox[high]:
            raise ValueError(f"{label}.bbox_m has an inverted range")
    center = _number_list(raw.get("center_m"), 3, f"{label}.center_m")
    if entity_type == "edge":
        length = _finite_number(raw.get("length_m"), f"{label}.length_m")
        if length <= 0:
            raise ValueError(f"{label}.length_m must be positive")
        return {
            "entity_type": "edge",
            "bbox_m": bbox,
            "center_m": center,
            "length_m": length,
        }
    area = _finite_number(raw.get("area_m2"), f"{label}.area_m2")
    if area <= 0:
        raise ValueError(f"{label}.area_m2 must be positive")
    return {
        "entity_type": "face",
        "bbox_m": bbox,
        "center_m": center,
        "area_m2": area,
    }


def _load_metadata(step_path: Path, metadata_path: Path | None) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    path = metadata_path if metadata_path is not None else step_path.parent / "faces.json"
    if not path.is_file():
        raise ValueError(f"geometry metadata sidecar is missing: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"geometry metadata is not valid JSON: {path}") from exc
    if not isinstance(raw, dict) or raw.get("schema") != GEOMETRY_SCHEMA:
        raise ValueError(f"geometry metadata must use schema {GEOMETRY_SCHEMA!r}")
    template = raw.get("template")
    if (
        not isinstance(template, str)
        or not template
        or len(template) > 64
        or ".." in template
        or not _TAG_NAME.fullmatch(template)
    ):
        raise ValueError("geometry metadata template is missing or invalid")
    qa = raw.get("qa")
    if not isinstance(qa, dict) or qa.get("passed") is not True:
        raise ValueError("geometry metadata requires a passed CAD QA gate")
    dimension = raw.get("dimension")
    if isinstance(dimension, bool) or dimension not in (2, 3):
        raise ValueError("geometry metadata dimension must be 2 or 3")
    if "solid_count" in raw:
        solid_count = raw["solid_count"]
        if isinstance(solid_count, bool) or not isinstance(solid_count, int) or solid_count < 0:
            raise ValueError("geometry metadata solid_count must be a non-negative whole number")
        if dimension == 3 and solid_count < 1:
            raise ValueError("geometry metadata solid_count must be at least 1 for 3-D geometry")
    expected_step = raw.get("step")
    if not isinstance(expected_step, dict):
        raise ValueError("geometry metadata step entry is missing")
    actual_sha = _sha256(step_path)
    actual_bytes = step_path.stat().st_size
    if expected_step.get("sha256") != actual_sha:
        raise ValueError("geometry metadata STEP sha256 does not match the input STEP file")
    expected_bytes = expected_step.get("bytes")
    if isinstance(expected_bytes, bool) or not isinstance(expected_bytes, int) or expected_bytes != actual_bytes:
        raise ValueError("geometry metadata STEP byte count does not match the input STEP file")
    raw_tags = raw.get("tags")
    if not isinstance(raw_tags, dict) or not raw_tags:
        raise ValueError("geometry metadata tags must be a non-empty object")
    entity_type = "edge" if dimension == 2 else "face"
    tags: dict[str, list[dict[str, Any]]] = {}
    for name, raw_descriptors in raw_tags.items():
        if not isinstance(name, str) or not _TAG_NAME.fullmatch(name):
            raise ValueError(f"geometry metadata tag name is invalid: {name!r}")
        if not isinstance(raw_descriptors, list) or not raw_descriptors:
            raise ValueError(f"geometry metadata tag {name!r} must contain at least one descriptor")
        tags[name] = [
            _validate_descriptor(
                descriptor,
                entity_type=entity_type,
                label=f"tags.{name}[{index}]",
            )
            for index, descriptor in enumerate(raw_descriptors)
        ]
    return raw, tags


def _gmsh_descriptor(gmsh: Any, dim: int, tag: int, entity_type: str) -> dict[str, Any]:
    bbox_raw = gmsh.model.getBoundingBox(dim, tag)
    bbox = _number_list(list(bbox_raw), 6, f"Gmsh entity({dim},{tag}) bbox")
    center_raw = gmsh.model.occ.getCenterOfMass(dim, tag)
    center = _number_list(list(center_raw), 3, f"Gmsh entity({dim},{tag}) center")
    mass = _finite_number(gmsh.model.occ.getMass(dim, tag), f"Gmsh entity({dim},{tag}) mass")
    if entity_type == "edge":
        if mass <= 0:
            raise ValueError(f"Gmsh curve({tag}) has non-positive length")
        return {
            "entity_type": "edge",
            "bbox_m": bbox,
            "center_m": center,
            "length_m": mass,
        }
    if mass <= 0:
        raise ValueError(f"Gmsh surface({tag}) has non-positive area")
    return {
        "entity_type": "face",
        "bbox_m": bbox,
        "center_m": center,
        "area_m2": mass,
    }


def _tag_span(tags: dict[str, list[dict[str, Any]]], actual: list[dict[str, Any]]) -> float:
    descriptors = list(actual)
    for items in tags.values():
        descriptors.extend(items)
    lows = [min(item["bbox_m"][axis] for item in descriptors) for axis in range(3)]
    highs = [max(item["bbox_m"][axis + 3] for item in descriptors) for axis in range(3)]
    diagonal = math.sqrt(sum((highs[axis] - lows[axis]) ** 2 for axis in range(3)))
    return max(diagonal, 1e-9)


def _descriptor_matches(
    expected: dict[str, Any],
    actual: dict[str, Any],
    *,
    pos_tol: float,
    bbox_tol: float,
    metric_tol: float,
) -> bool:
    if expected["entity_type"] != actual["entity_type"]:
        return False
    # Gmsh/OCC reports a conservative (control-point) bbox for curved B-spline
    # faces such as a torus, which can be wider than CadQuery's optimal bbox.
    # Center and area/length still match, and the caller rejects any ambiguous
    # bbox candidate, so allow a bbox tolerance based on the entity's own size.
    for axis in range(6):
        if abs(expected["bbox_m"][axis] - actual["bbox_m"][axis]) > bbox_tol:
            return False
    for axis in range(3):
        if abs(expected["center_m"][axis] - actual["center_m"][axis]) > pos_tol:
            return False
    if expected["entity_type"] == "edge":
        return abs(expected["length_m"] - actual["length_m"]) <= max(
            metric_tol, expected["length_m"] * 5e-3
        )
    return abs(expected["area_m2"] - actual["area_m2"]) <= max(
        metric_tol, expected["area_m2"] * 5e-3
    )


def _descriptor_bbox_diagonal(descriptor: dict[str, Any]) -> float:
    bbox = descriptor["bbox_m"]
    return math.sqrt(sum((bbox[axis + 3] - bbox[axis]) ** 2 for axis in range(3)))


def _match_entities(
    gmsh: Any,
    tags: dict[str, list[dict[str, Any]]],
    *,
    gmsh_dim: int,
    entity_type: str,
) -> dict[str, list[int]]:
    actual: list[tuple[int, dict[str, Any]]] = []
    for dim, tag in gmsh.model.getEntities(gmsh_dim):
        if dim != gmsh_dim:
            continue
        actual.append((int(tag), _gmsh_descriptor(gmsh, gmsh_dim, int(tag), entity_type)))
    if not actual:
        raise ValueError(f"Gmsh model has no {entity_type} entities at dimension {gmsh_dim}")

    span = _tag_span(tags, [descriptor for _, descriptor in actual])
    # After STEP unit normalization Gmsh/OCC face centers can carry small
    # numerical offsets; keep a tight but practical position tolerance.
    pos_tol = max(span * 2e-4, 1e-9)
    metric_tol = max(span * span * 5e-5, 1e-9)

    assignments: dict[str, list[int]] = {name: [] for name in tags}
    used: set[int] = set()
    # Coincident faces in a mixed-solid assembly have identical geometry. They
    # are valid only when the number of identical metadata descriptors equals
    # the number of identical Gmsh entities, so each face still pairs one-to-one.
    # Group by candidate set, then require every descriptor in a multi-entry
    # group to have the same geometry within the matching tolerances.
    groups: dict[tuple[int, ...], list[tuple[str, int, dict[str, Any]]]] = {}
    for name, expected_list in tags.items():
        for index, expected in enumerate(expected_list):
            # Curved B-spline faces can have conservative Gmsh bboxes; keep the
            # geometric center tight and scale the bbox tolerance to the entity.
            bbox_tol = max(pos_tol, _descriptor_bbox_diagonal(expected) * 0.05)
            candidates = tuple(
                sorted(
                    actual_tag
                    for actual_tag, actual_descriptor in actual
                    if _descriptor_matches(
                        expected,
                        actual_descriptor,
                        pos_tol=pos_tol,
                        bbox_tol=bbox_tol,
                        metric_tol=metric_tol,
                    )
                )
            )
            if not candidates:
                raise ValueError(
                    f"no Gmsh {entity_type} matches metadata tag {name!r}[{index}]"
                )
            groups.setdefault(candidates, []).append((name, index, expected))

    for candidates, entries in sorted(groups.items(), key=lambda item: (len(item[0]), item[0])):
        first_name, first_index, first_expected = entries[0]
        if len(candidates) > 1 and len(entries) != len(candidates):
            raise ValueError(
                f"metadata tag {first_name!r}[{first_index}] matches multiple Gmsh {entity_type} entities: {list(candidates)}"
            )
        if len(candidates) > 1:
            bbox_tol = max(pos_tol, _descriptor_bbox_diagonal(first_expected) * 0.05)
            for name, index, expected in entries[1:]:
                if not _descriptor_matches(
                    first_expected,
                    expected,
                    pos_tol=pos_tol,
                    bbox_tol=bbox_tol,
                    metric_tol=metric_tol,
                ):
                    raise ValueError(
                        f"metadata tag {name!r}[{index}] is ambiguous with duplicate Gmsh {entity_type} entities: {list(candidates)}"
                    )
        for (name, index, _expected), entity_tag in zip(entries, candidates):
            if entity_tag in used:
                raise ValueError(
                    f"Gmsh {entity_type} entity {entity_tag} is matched by more than one metadata descriptor"
                )
            used.add(entity_tag)
            assignments[name].append(entity_tag)

    unmatched = sorted(actual_tag for actual_tag, _ in actual if actual_tag not in used)
    if unmatched:
        raise ValueError(
            f"Gmsh {entity_type} entities are not covered by metadata tags: {unmatched}"
        )
    return {name: sorted(entities) for name, entities in assignments.items()}


def _add_physical_groups(
    gmsh: Any,
    dimension: int,
    groups: dict[str, list[int]],
    *,
    start_id: int = 1,
) -> None:
    for offset, (name, entities) in enumerate(groups.items()):
        physical_id = start_id + offset
        gmsh.model.addPhysicalGroup(dimension, entities, physical_id)
        gmsh.model.setPhysicalName(dimension, physical_id, name)


def _mesh_dimension_2(
    gmsh: Any,
    *,
    step_path: Path,
    metadata: dict[str, Any],
    tags: dict[str, list[dict[str, Any]]],
    outdir: Path,
    target_size_m: float,
    min_angle_deg: float,
) -> dict[str, object]:
    surfaces = gmsh.model.getEntities(2)
    if len(surfaces) != 1:
        raise ValueError(
            f"expected exactly one planar face for 2-D CAD mesh; got {len(surfaces)} faces"
        )
    if gmsh.model.getEntities(3):
        raise ValueError("geometry metadata says dimension 2 but STEP contains a solid volume")
    groups = _match_entities(gmsh, tags, gmsh_dim=1, entity_type="edge")
    _add_physical_groups(gmsh, 1, groups, start_id=1)
    surface_id = len(groups) + 1
    surface_name = "fluid" if metadata.get("template") == "wedge-2d" else "surface"
    gmsh.model.addPhysicalGroup(2, [int(surfaces[0][1])], surface_id)
    gmsh.model.setPhysicalName(2, surface_id, surface_name)
    gmsh.option.setNumber("Mesh.Algorithm", 6)
    gmsh.model.mesh.generate(2)

    stem = step_path.stem
    msh_path = outdir / f"{stem}.msh"
    su2_path = outdir / f"{stem}.su2"
    gmsh.write(str(msh_path))
    gmsh_log = gmsh.logger.get()

    gate = convert_msh22_to_su2(
        msh_path,
        su2_path,
        minimum_angle_deg=min_angle_deg,
        required_markers=set(tags),
    )
    result: dict[str, object] = {
        "schema": "aeroforge.mesh-gate.v1",
        "dimension": 2,
        "provenance": "GMSH_GENERATED",
        "tool": {"name": "Gmsh", "version": GMSH_VERSION},
        "input": {"path": step_path.name, "sha256": _sha256(step_path)},
        "outputs": {
            "msh": {"path": msh_path.name, "sha256": _sha256(msh_path)},
            "su2": {"path": su2_path.name, "sha256": _sha256(su2_path)},
        },
        "tags": {name: len(entities) for name, entities in groups.items()},
        "target_size_m": target_size_m,
        "gmsh_log": gmsh_log,
        "quality": gate.as_dict(),
        "passed": gate.min_angle_deg >= min_angle_deg and gate.min_area >= 1e-14,
        "limitations": [
            "first-order 2-D triangles; no boundary-layer inflation",
            "minimum-angle gate is a basic screen, not full mesh-independence evidence",
        ],
    }
    return result


def _mesh_dimension_3(
    gmsh: Any,
    *,
    step_path: Path,
    metadata: dict[str, Any],
    tags: dict[str, list[dict[str, Any]]],
    outdir: Path,
    target_size_m: float,
) -> dict[str, object]:
    volumes = gmsh.model.getEntities(3)
    if len(volumes) < 1:
        raise ValueError("expected at least one solid volume for 3-D CAD mesh")
    expected_solid_count = metadata.get("solid_count")
    if (
        isinstance(expected_solid_count, int)
        and not isinstance(expected_solid_count, bool)
        and len(volumes) != expected_solid_count
    ):
        raise ValueError(
            f"geometry metadata declares {expected_solid_count} solids but STEP contains {len(volumes)} Gmsh volumes"
        )
    groups = _match_entities(gmsh, tags, gmsh_dim=2, entity_type="face")

    _add_physical_groups(gmsh, 2, groups, start_id=1)
    volume_physical_id = len(groups) + 1
    gmsh.model.addPhysicalGroup(
        3, [int(tag) for _dim, tag in volumes], volume_physical_id
    )
    gmsh.model.setPhysicalName(3, volume_physical_id, "solid")
    gmsh.option.setNumber("Mesh.Algorithm3D", 1)
    gmsh.model.mesh.generate(3)

    element_types, element_tags, _ = gmsh.model.mesh.getElements(3)
    if not element_types or any(int(kind) != 4 for kind in element_types):
        raise ValueError(f"Gmsh 3-D mesh must contain only tetrahedra; got element types {list(element_types)}")
    flat_tags: list[int] = []
    for group in element_tags:
        flat_tags.extend(int(tag) for tag in group)
    if not flat_tags:
        raise ValueError("Gmsh produced no 3-D elements")
    qualities = [float(value) for value in gmsh.model.mesh.getElementQualities(flat_tags, "minSICN")]
    if len(qualities) != len(flat_tags) or any(not math.isfinite(value) for value in qualities):
        raise ValueError("Gmsh returned invalid 3-D element qualities")
    min_quality = min(qualities)
    mean_quality = sum(qualities) / len(qualities)
    passed = min_quality > _MIN_3D_QUALITY

    stem = step_path.stem
    msh_path = outdir / f"{stem}.msh"
    gmsh.write(str(msh_path))
    gmsh_log = gmsh.logger.get()
    result: dict[str, object] = {
        "schema": "aeroforge.mesh-gate.v2",
        "dimension": 3,
        "method": "3d-tetra",
        "provenance": "GMSH_GENERATED",
        "tool": {"name": "Gmsh", "version": GMSH_VERSION},
        "input": {"path": step_path.name, "sha256": _sha256(step_path)},
        "outputs": {
            "msh": {"path": msh_path.name, "sha256": _sha256(msh_path)},
        },
        "tags": {name: len(entities) for name, entities in groups.items()},
        "target_size_m": target_size_m,
        "gmsh_log": gmsh_log,
        "quality": {
            "elements": len(flat_tags),
            "min_quality": min_quality,
            "mean_quality": mean_quality,
            "metric": "minSICN",
            "threshold": _MIN_3D_QUALITY,
        },
        "passed": passed,
        "limitations": [
            "first-order tetrahedra; no boundary-layer inflation",
            "quality gate is a basic screen, not mesh-independence evidence",
        ],
    }
    return result


def mesh_step(
    step_path: Path,
    outdir: Path,
    *,
    target_size_m: float = 0.04,
    min_angle_deg: float = 5.0,
    metadata_path: Path | None = None,
) -> dict[str, object]:
    if not step_path.is_file() or step_path.stat().st_size == 0:
        raise ValueError(f"STEP input missing or empty: {step_path}")
    if not math.isfinite(target_size_m) or not 0.005 <= target_size_m <= 0.25:
        raise ValueError("target mesh size must be in [0.005, 0.25] m")
    if not math.isfinite(min_angle_deg) or not 0.0 < min_angle_deg < 90.0:
        raise ValueError("minimum angle must be in (0, 90) degrees")
    metadata, tags = _load_metadata(step_path, metadata_path)
    try:
        import gmsh
    except (ImportError, OSError) as exc:
        raise RuntimeError(
            "Gmsh is unavailable; install the locked integration dependencies and required OS graphics libraries"
        ) from exc

    outdir.mkdir(parents=True, exist_ok=True)
    gmsh_log: list[str] = []
    # Disable Gmsh's optional signal-based interrupt handling: it raises
    # "signal only works in main thread" when the adapter runs inside a worker
    # thread, while subprocess/main-thread calls behave the same either way.
    gmsh.initialize(interruptible=False)
    try:
        # Keep stdout pure JSON so the caller's summary file parses; console
        # messages are captured from the logger and embedded instead.
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.logger.start()
        gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
        gmsh.option.setNumber("Mesh.Binary", 0)
        gmsh.option.setNumber("Mesh.ElementOrder", 1)
        gmsh.option.setNumber("Mesh.MeshSizeMin", target_size_m * 0.3)
        gmsh.option.setNumber("Mesh.MeshSizeMax", target_size_m)
        if gmsh.__version__ != GMSH_VERSION:
            raise RuntimeError(f"expected pinned Gmsh {GMSH_VERSION}, got {gmsh.__version__}")
        gmsh.model.add(f"aeroforge-{metadata['dimension']}d-cad")
        # Gmsh's OpenCASCADE STEP reader normalizes file units to millimetres,
        # while AeroForge metadata and mesh target sizes are in metres.
        gmsh.option.setNumber("Geometry.OCCScaling", 0.001)
        imported_entities = gmsh.model.occ.importShapes(
            str(step_path), highestDimOnly=True
        )
        if not imported_entities:
            raise ValueError("Gmsh imported no geometry from the STEP file")
        gmsh.model.occ.synchronize()
        if metadata["dimension"] == 2:
            result = _mesh_dimension_2(
                gmsh,
                step_path=step_path,
                metadata=metadata,
                tags=tags,
                outdir=outdir,
                target_size_m=target_size_m,
                min_angle_deg=min_angle_deg,
            )
        else:
            result = _mesh_dimension_3(
                gmsh,
                step_path=step_path,
                metadata=metadata,
                tags=tags,
                outdir=outdir,
                target_size_m=target_size_m,
            )
        gmsh_log = gmsh.logger.get()
    finally:
        gmsh.finalize()

    result["gmsh_log"] = gmsh_log
    if not result.get("passed"):
        raise ValueError("Gmsh mesh failed quality gates")
    (outdir / "mesh-gate.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", type=Path)
    parser.add_argument("--outdir", type=Path, default=Path("build/gmsh-cad"))
    parser.add_argument("--target-size-m", type=float, default=0.04)
    parser.add_argument("--min-angle-deg", type=float, default=5.0)
    parser.add_argument("--metadata", type=Path, default=None)
    args = parser.parse_args()
    print(
        json.dumps(
            mesh_step(
                args.step,
                args.outdir,
                target_size_m=args.target_size_m,
                min_angle_deg=args.min_angle_deg,
                metadata_path=args.metadata,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
