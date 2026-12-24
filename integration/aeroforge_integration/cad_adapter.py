"""Deterministic CadQuery CAD builder with STEP re-import QA and exports.

Supports the approved ``wedge-2d``, ``mounting-bracket-3d``, ``flange-3d``,
``general-3d``, ``step-import-3d``, and ``assembly-3d`` templates. Every
request is schema-validated, built by CadQuery, exported to STEP plus a
secondary format (DXF for planar profiles, STL for solids), re-imported for
geometry QA, and tagged with stable geometric descriptors. A failed QA gate
writes ``geometry-qa.json`` with ``passed: false`` and does not publish a
validated ``faces.json``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from .cad_contract import validate_cad_request
from .cad_qa import verify_step_artifact
from .cad_templates import _require_cadquery, build_cad_shape
from .step_units import STEP_IO_LOCK, step_export_writer

GEOMETRY_SCHEMA = "aeroforge.geometry.v2"
GEOMETRY_QA_SCHEMA = "aeroforge.geometry-qa.v1"
_STEM_BY_TEMPLATE = {
    "wedge-2d": "wedge",
    "mounting-bracket-3d": "part",
    "flange-3d": "flange",
    "general-3d": "model",
    "step-import-3d": "imported",
    "assembly-3d": "assembly",
}
_STEP_EXPORT_LOCK = STEP_IO_LOCK
LEGACY_BOUNDARY_TAGS = {
    "inlet": {"plane_x_m": -1.0},
    "outlet": {"plane_x_m": 3.0},
    "farfield": {"plane_y_m": 1.0},
    "wall": {"segments": ["forebody", "ramp", "cowl-side"]},
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_record(path: Path) -> dict[str, object]:
    return {
        "path": path.name,
        "sha256": _sha256(path),
        "bytes": path.stat().st_size,
    }


def _export_step(cq, shape: Any, path: Path) -> None:
    """Export STEP with metres declared, matching AeroForge's numeric units.

    CadQuery's default STEP header declares millimetres even when the caller's
    numeric coordinates are metres. The shared STEP lock serializes all
    OpenCASCADE unit-static changes with import, QA, drawing, and Gmsh work.
    """
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs

    with step_export_writer("M") as writer:
        transfer_status = writer.Transfer(shape.wrapped, STEPControl_AsIs)
        if transfer_status != IFSelect_RetDone:
            raise ValueError(f"STEP export transfer failed: {transfer_status}")
        write_status = writer.Write(str(path))
        if write_status != IFSelect_RetDone:
            raise ValueError(f"STEP export write failed: {write_status}")


def _export_secondary(cq, shape: Any, path: Path, *, dimension: int) -> None:
    if dimension == 2:
        cq.exporters.export(shape, str(path), exportType="DXF")
    else:
        cq.exporters.export(
            shape,
            str(path),
            exportType="STL",
            tolerance=0.0001,
            angularTolerance=0.2,
        )


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _remove_stale_outputs(outdir: Path, *, stem: str | None) -> None:
    """Remove prior build outputs so a failed rebuild cannot leave them behind."""
    names = ["faces.json", "geometry-qa.json"]
    if stem is not None:
        names.extend([f"{stem}.step", f"{stem}.stl", f"{stem}.dxf"])
    for name in names:
        stale = outdir / name
        if stale.is_symlink() or stale.is_file():
            stale.unlink()


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _finite_vector3(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 3
        and all(_finite_number(item) for item in value)
    )


def _bounds_close(left: Any, right: Any) -> bool:
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    for axis in ("x", "y", "z"):
        a = left.get(axis)
        b = right.get(axis)
        if (
            not isinstance(a, (list, tuple))
            or not isinstance(b, (list, tuple))
            or len(a) != 2
            or len(b) != 2
            or not all(_finite_number(item) for item in [*a, *b])
        ):
            return False
        if any(abs(float(a[index]) - float(b[index])) > 1e-9 for index in (0, 1)):
            return False
    return True


def _validate_assembly_expected(
    validated: dict[str, Any], expected: dict[str, Any]
) -> None:
    if validated["template"] != "assembly-3d":
        return
    assembly = expected.get("assembly")
    component_count = len(validated["parameters"]["components"])
    solid_count = expected.get("solid_count")
    if not isinstance(assembly, dict):
        raise ValueError("assembly QA metadata is missing")
    if assembly.get("component_count") != component_count:
        raise ValueError("assembly component_count does not match the request")
    if expected.get("component_count") != component_count:
        raise ValueError("assembly expected component_count does not match the request")
    if (
        isinstance(solid_count, bool)
        or not isinstance(solid_count, int)
        or solid_count < component_count
        or assembly.get("solid_count") != solid_count
    ):
        raise ValueError("assembly solid_count does not match the built shape")
    if not _bounds_close(assembly.get("bounds_m"), expected.get("expected_bounds_m")):
        raise ValueError("assembly bounds do not match the built shape bounds")
    components = assembly.get("components")
    if not isinstance(components, list) or len(components) != component_count:
        raise ValueError("assembly component metadata is incomplete")
    requested_names = [component["name"] for component in validated["parameters"]["components"]]
    metadata_names = [item.get("name") if isinstance(item, dict) else None for item in components]
    if metadata_names != requested_names:
        raise ValueError("assembly component names do not match the request")
    for item in components:
        if (
            not isinstance(item, dict)
            or isinstance(item.get("solid_count"), bool)
            or not isinstance(item.get("solid_count"), int)
            or item["solid_count"] < 1
            or not isinstance(item.get("bounds_m"), dict)
            or not _finite_vector3(item.get("translation_m"))
            or not _finite_vector3(item.get("rotation_deg"))
        ):
            raise ValueError("assembly component metadata is invalid")
    mates = assembly.get("mates")
    if mates is not None:
        if not isinstance(mates, list):
            raise ValueError("assembly mate metadata is invalid")
        for mate in mates:
            if (
                not isinstance(mate, dict)
                or mate.get("type") not in ("coincident", "distance", "angle")
                or not _finite_vector3(mate.get("resolved_translation_m"))
                or not _finite_vector3(mate.get("resolved_rotation_deg"))
            ):
                raise ValueError("assembly mate metadata is invalid")


def build_cad(request: dict[str, Any], outdir: Path) -> dict[str, object]:
    """Validate, build, export, re-import and QA one CAD artifact set."""
    outdir = Path(outdir)
    # Derive a safe cleanup stem from the raw request before validation. A
    # failed validation or build must not leave stale passed outputs behind.
    raw_template = request.get("template") if isinstance(request, dict) else None
    cleanup_stem = (
        _STEM_BY_TEMPLATE.get(raw_template) if isinstance(raw_template, str) else None
    )
    if outdir.exists():
        _remove_stale_outputs(outdir, stem=cleanup_stem)
    validated = validate_cad_request(request)
    outdir.mkdir(parents=True, exist_ok=True)
    # Fail closed: an earlier build's validated metadata must not survive a
    # kernel or export failure in this build.
    _remove_stale_outputs(outdir, stem=cleanup_stem)
    cq = _require_cadquery()
    shape, expected = build_cad_shape(validated)
    _validate_assembly_expected(validated, expected)

    stem = str(expected["artifact_stem"])
    dimension = int(expected["dimension"])
    step_path = outdir / f"{stem}.step"
    secondary_ext = "dxf" if dimension == 2 else "stl"
    secondary_path = outdir / f"{stem}.{secondary_ext}"

    _export_step(cq, shape, step_path)
    _export_secondary(cq, shape, secondary_path, dimension=dimension)
    for path in (step_path, secondary_path):
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"CAD export missing or empty: {path.name}")

    qa, matched_tags = verify_step_artifact(
        step_path,
        shape,
        expected,
        template=str(validated["template"]),
    )
    qa["checks"]["exports_nonempty"] = all(
        path.is_file() and path.stat().st_size > 0 for path in (step_path, secondary_path)
    )
    qa["passed"] = all(bool(value) for value in qa["checks"].values())
    qa_path = outdir / "geometry-qa.json"
    _write_json(qa_path, qa)
    if not qa["passed"]:
        failed = sorted(key for key, value in qa["checks"].items() if not value)
        raise ValueError(f"STEP QA failed: {', '.join(failed) or 'unknown check'}")

    exports: dict[str, object] = {
        "step": _file_record(step_path),
        secondary_ext: _file_record(secondary_path),
    }
    template = str(validated["template"])
    if template == "step-import-3d":
        provenance = "STEP_IMPORTED"
    elif template == "assembly-3d":
        provenance = "CADQUERY_ASSEMBLY_GENERATED"
    else:
        provenance = "CADQUERY_GENERATED"
    public_parameters = dict(validated["parameters"])
    if template == "step-import-3d":
        step_bytes = expected.get("step_bytes", 0)
        public_parameters["step_base64"] = f"<redacted: {step_bytes} STEP bytes>"
    metadata: dict[str, object] = {
        "schema": GEOMETRY_SCHEMA,
        "template": template,
        "provenance": provenance,
        "tool": {"name": "CadQuery", "version": cq.__version__, "kernel": "OpenCascade"},
        "units": "m",
        "dimension": dimension,
        "parameters": public_parameters,
        "expected_bounds_m": expected["expected_bounds_m"],
        "expected_area_m2": expected["expected_area_m2"],
        "expected_volume_m3": expected["expected_volume_m3"],
        "solid_count": int(expected.get("solid_count", 1)),
        "tags": matched_tags,
        "step": exports["step"],
        "exports": exports,
        "qa": {
            "path": qa_path.name,
            "sha256": _sha256(qa_path),
            "passed": True,
        },
    }
    if template == "wedge-2d":
        metadata["boundary_tags"] = LEGACY_BOUNDARY_TAGS
    if template == "assembly-3d":
        metadata["component_count"] = int(expected.get("component_count", 0))
        assembly = expected.get("assembly")
        if isinstance(assembly, dict):
            metadata["assembly"] = assembly
    feature_history = expected.get("feature_history")
    if isinstance(feature_history, list):
        metadata["feature_history"] = feature_history
    if template == "step-import-3d":
        metadata["step_import"] = {
            "source": "base64_step_upload",
            "name": validated["parameters"]["name"],
            "bytes": int(expected.get("step_bytes", 0)),
            "sha256": expected.get("step_sha256"),
        }
    _write_json(outdir / "faces.json", metadata)
    return metadata


def build_step(outdir: Path, theta_deg: float = 10.0) -> dict[str, object]:
    """Backward-compatible wedge entrypoint used by the integration pipeline."""
    return build_cad(
        {"template": "wedge-2d", "parameters": {"theta_deg": theta_deg}},
        outdir,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outdir", type=Path, default=Path("build/cad-wedge"))
    parser.add_argument("--theta-deg", type=float, default=None)
    parser.add_argument(
        "--request",
        type=Path,
        default=None,
        help="Path to a JSON typed CAD request (schema aeroforge.cad-request.v1)",
    )
    args = parser.parse_args()
    try:
        if args.request is not None:
            if args.theta_deg is not None:
                raise ValueError("use either --request or --theta-deg, not both")
            try:
                raw = json.loads(args.request.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"could not read CAD request JSON: {exc}") from exc
            result = build_cad(raw, args.outdir)
        else:
            theta = 10.0 if args.theta_deg is None else args.theta_deg
            result = build_step(args.outdir, theta)
    except (ValueError, RuntimeError, OSError) as exc:
        raise SystemExit(f"CAD build failed: {exc}") from exc
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
