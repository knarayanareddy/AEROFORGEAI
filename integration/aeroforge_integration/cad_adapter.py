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
from pathlib import Path
from typing import Any

from .cad_contract import validate_cad_request
from .cad_qa import verify_step_artifact
from .cad_templates import _require_cadquery, build_cad_shape

GEOMETRY_SCHEMA = "aeroforge.geometry.v2"
GEOMETRY_QA_SCHEMA = "aeroforge.geometry-qa.v1"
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
    cq.exporters.export(shape, str(path), exportType="STEP")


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


def build_cad(request: dict[str, Any], outdir: Path) -> dict[str, object]:
    """Validate, build, export, re-import and QA one CAD artifact set."""
    validated = validate_cad_request(request)
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    # Fail closed: an earlier build's validated metadata must not survive a
    # kernel or export failure in this build.
    for stale in (outdir / "faces.json", outdir / "geometry-qa.json"):
        if stale.is_symlink() or stale.is_file():
            stale.unlink()
    cq = _require_cadquery()
    shape, expected = build_cad_shape(validated)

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
