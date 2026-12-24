"""Deterministic CAD engine runner for the isolated solver-pod boundary.

The runner consumes a validated ``cad-parametric`` request, generates the CAD
artifacts in the job work directory, meshes them through the tag-driven Gmsh
adapter, and writes a worker-publishable ``manifest.json`` using the shared
artifact contract. It never executes model-written code, never trusts request
paths, and never returns success when STEP re-import QA or mesh quality gates
fail.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .artifact_contract import MANIFEST_SCHEMA, is_valid_artifact_name
from .worker import ExecutionOutcome, JobContext

ENGINE_ID = "cad-parametric"
ENGINE_VERSION = "1"
_STEM_BY_TEMPLATE = {
    "wedge-2d": "wedge",
    "mounting-bracket-3d": "part",
    "flange-3d": "flange",
    "general-3d": "model",
    "step-import-3d": "imported",
    "assembly-3d": "assembly",
}
MESH_TARGET_SIZE_M = {
    "wedge-2d": 0.04,
    "mounting-bracket-3d": 0.02,
    "flange-3d": 0.02,
    "general-3d": 0.01,
    "step-import-3d": 0.01,
    "assembly-3d": 0.01,
}
DRAWING_FILES = (
    ("drawing.svg", "image/svg+xml"),
    ("drawing.dxf", "image/vnd.dxf"),
    ("drawing.pdf", "application/pdf"),
    ("drawing.json", "application/json"),
)
DRAWING_OPTIONAL_FILES = (
    ("drawing.dwg", "application/acad"),
)
MESH_MIN_ANGLE_DEG = 5.0


def _publication_files(
    stem: str,
    workdir: Path,
    *,
    template: str,
) -> list[tuple[str, str]]:
    files: list[tuple[str, str]] = [(f"{stem}.step", "model/step")]
    stl_name = f"{stem}.stl"
    dxf_name = f"{stem}.dxf"
    if (workdir / stl_name).is_file():
        files.append((stl_name, "model/stl"))
    if (workdir / dxf_name).is_file():
        files.append((dxf_name, "image/vnd.dxf"))
    files.extend(DRAWING_FILES)
    if (workdir / "drawing.dwg").is_file():
        files.extend(DRAWING_OPTIONAL_FILES)
    files.extend(
        [
            ("faces.json", "application/json"),
            ("geometry-qa.json", "application/json"),
            (f"{stem}.msh", "application/vnd.gmsh"),
            ("mesh-gate.json", "application/json"),
            (f"{stem}.gcode", "text/x-gcode"),
            ("cam-plan.json", "application/json"),
        ]
    )
    if template == "wedge-2d":
        files.append((f"{stem}.su2", "application/octet-stream"))
    return files


def _remove_stale_outputs(workdir: Path, stem: str) -> None:
    """Remove stale outputs so a failed rerun cannot publish an old manifest."""
    for name in (
        "manifest.json",
        f"{stem}.step",
        f"{stem}.stl",
        f"{stem}.dxf",
        f"{stem}.msh",
        f"{stem}.su2",
        f"{stem}.gcode",
        "faces.json",
        "geometry-qa.json",
        "mesh-gate.json",
        "cam-plan.json",
        *(name for name, _media_type in DRAWING_FILES),
        *(name for name, _media_type in DRAWING_OPTIONAL_FILES),
    ):
        stale = workdir / name
        if stale.exists() or stale.is_symlink():
            stale.unlink()


def _write_manifest(
    workdir: Path,
    *,
    template: str,
    parameters: dict[str, Any],
    mesh: dict[str, Any],
    cam: dict[str, Any],
    drawing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stem = _STEM_BY_TEMPLATE[template]
    descriptors: list[dict[str, Any]] = []
    root = workdir.resolve(strict=True)
    for name, media_type in _publication_files(stem, root, template=template):
        if not is_valid_artifact_name(name):
            raise ValueError(f"invalid CAD artifact name {name!r}")
        path = root / name
        if path.is_symlink():
            raise ValueError(f"CAD artifact {name} must not be a symlink")
        try:
            resolved = path.resolve(strict=True)
        except FileNotFoundError as exc:
            raise ValueError(f"required CAD artifact {name} is missing") from exc
        if resolved.parent != root or not resolved.is_file():
            raise ValueError(f"CAD artifact {name} escapes the work directory")
        data = resolved.read_bytes()
        if not data:
            raise ValueError(f"CAD artifact {name} is empty")
        descriptors.append(
            {
                "name": name,
                "media_type": media_type,
                "required": True,
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "engine": ENGINE_ID,
        "engine_version": ENGINE_VERSION,
        "provenance": "DETERMINISTIC_CAD_GENERATION",
        "template": template,
        "parameters": parameters,
        "mesh": mesh,
        "cam": cam,
        "published_artifacts": descriptors,
    }
    if drawing is not None:
        manifest["drawing"] = drawing
    manifest_path = root / "manifest.json"
    if manifest_path.is_symlink():
        raise ValueError("manifest.json must not be a symlink")
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def run_cad_engine(context: JobContext) -> ExecutionOutcome:
    """Run one deterministic CAD build and prepare artifacts for publication."""
    if context.cancel_event.is_set():
        return ExecutionOutcome("cancelled")
    if context.engine != ENGINE_ID:
        return ExecutionOutcome(
            "failed",
            "cad_engine_mismatch",
            f"cad runner received engine {context.engine!r}",
        )
    workdir = Path(context.workdir)
    try:
        workdir = workdir.resolve(strict=True)
        if not workdir.is_dir():
            raise ValueError("CAD job work directory is not a directory")
        # Never leave stale publishable artifacts behind if this attempt fails
        # validation or execution.
        for known_stem in sorted(set(_STEM_BY_TEMPLATE.values())):
            _remove_stale_outputs(workdir, known_stem)
        # Imported lazily so importing cad_runner does not require the CAD
        # dependencies (CadQuery/OpenCASCADE/Gmsh) during unrelated unit tests.
        from .cad_adapter import build_cad
        from .cad_contract import validate_cad_request
        from .cam_adapter import generate_cam
        from .drawing_adapter import (
            DEFAULT_APPROVED_BY,
            DEFAULT_NOTES,
            DEFAULT_PROJECT,
            generate_drawings,
        )
        from .gmsh_adapter import mesh_step

        request = validate_cad_request(context.request)
        template = request["template"]
        stem = _STEM_BY_TEMPLATE[template]
        metadata = build_cad(request, workdir)
        if not isinstance(metadata, dict):
            raise RuntimeError("CAD adapter returned invalid metadata")
        qa = metadata.get("qa")
        if not isinstance(qa, dict) or qa.get("passed") is not True:
            raise RuntimeError("CAD geometry QA did not pass")
        drawing_summary: dict[str, Any] | None = None
        drawing_options = request.get("drawing")
        drawing_config = drawing_options if isinstance(drawing_options, dict) else {}
        title = drawing_config.get("title", f"AEROFORGE {template.upper()}")
        drawing_number = drawing_config.get("drawing_number", f"AF-{template.upper()}")
        revision = drawing_config.get("revision", "A")
        material = drawing_config.get("material", "NOT SPECIFIED")
        project = drawing_config.get("project", DEFAULT_PROJECT)
        approved_by = drawing_config.get("approved_by", DEFAULT_APPROVED_BY)
        notes = drawing_config.get("notes", DEFAULT_NOTES)
        sheet_size = drawing_config.get("sheet_size", "A3")
        drawing = generate_drawings(
            workdir / f"{stem}.step",
            workdir,
            title=title,
            drawing_number=drawing_number,
            revision=revision,
            material=material,
            project=project,
            approved_by=approved_by,
            notes=notes,
            sheet_size=sheet_size,
        )
        if not isinstance(drawing, dict) or drawing.get("passed") is not True:
            raise RuntimeError("drawing gate did not pass")
        title_block = drawing.get("title_block")
        if not isinstance(title_block, dict) or drawing.get("sheet_size") != sheet_size:
            raise RuntimeError("drawing gate returned invalid sheet metadata")
        expected_title_block = {
            "title": title,
            "drawing_number": drawing_number,
            "revision": revision,
            "material": material,
            "project": project,
            "approved_by": approved_by,
            "notes": notes,
            "sheet_size": sheet_size,
        }
        if any(title_block.get(key) != value for key, value in expected_title_block.items()):
            raise RuntimeError("drawing gate did not preserve the requested title block")
        capabilities = drawing.get("capabilities")
        dwg = capabilities.get("dwg") if isinstance(capabilities, dict) else None
        dwg_supported = bool(dwg.get("supported")) if isinstance(dwg, dict) else False
        if dwg_supported and not (workdir / "drawing.dwg").is_file():
            raise RuntimeError("drawing gate reported DWG support but drawing.dwg is missing")
        drawing_formats = ["pdf", "dxf", "svg", "json"]
        drawing_summary = {
            "passed": True,
            "sheet": "drawing.pdf",
            "sheet_size": sheet_size,
            "title_block": title_block,
            "formats": drawing_formats,
            "dwg_supported": dwg_supported,
        }
        if dwg_supported:
            drawing_formats.append("dwg")
            drawing_summary["dwg"] = "drawing.dwg"
        target_size_m = MESH_TARGET_SIZE_M[template]
        mesh_gate = mesh_step(
            workdir / f"{stem}.step",
            workdir,
            target_size_m=target_size_m,
            min_angle_deg=MESH_MIN_ANGLE_DEG,
            metadata_path=workdir / "faces.json",
        )
        if not isinstance(mesh_gate, dict) or mesh_gate.get("passed") is not True:
            raise RuntimeError("Gmsh mesh gate did not pass")
        cam_plan = generate_cam(request, metadata, workdir)
        if not isinstance(cam_plan, dict) or cam_plan.get("passed") is not True:
            raise RuntimeError("CAM gate did not pass")
        manifest_parameters = metadata.get("parameters")
        if not isinstance(manifest_parameters, dict):
            raise RuntimeError("CAD adapter metadata parameters are missing")
        _write_manifest(
            workdir,
            template=template,
            parameters=manifest_parameters,
            mesh={
                "gate": "mesh-gate.json",
                "target_size_m": target_size_m,
                "min_angle_deg": MESH_MIN_ANGLE_DEG,
                "dimension": mesh_gate.get("dimension"),
                "passed": True,
            },
            cam={
                "plan": "cam-plan.json",
                "gcode": f"{stem}.gcode",
                "passed": True,
                "operations": len(cam_plan.get("operations", [])),
                "tool_count": len(cam_plan.get("tools", [])),
                "estimated_cut_length_mm": cam_plan.get("estimated_cut_length_mm"),
            },
            drawing=drawing_summary,
        )
    except Exception as exc:  # noqa: BLE001 - fail the job closed on any build/QA/mesh error
        return ExecutionOutcome(
            "failed",
            "cad_build_failed",
            f"{type(exc).__name__}: {exc}"[:4096],
        )
    if context.cancel_event.is_set():
        return ExecutionOutcome("cancelled")
    return ExecutionOutcome("succeeded")
