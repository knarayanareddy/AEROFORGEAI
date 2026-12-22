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
}
MESH_TARGET_SIZE_M = {
    "wedge-2d": 0.04,
    "mounting-bracket-3d": 0.02,
}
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
    files.extend(
        [
            ("faces.json", "application/json"),
            ("geometry-qa.json", "application/json"),
            (f"{stem}.msh", "application/vnd.gmsh"),
            ("mesh-gate.json", "application/json"),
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
        "faces.json",
        "geometry-qa.json",
        "mesh-gate.json",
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
        "published_artifacts": descriptors,
    }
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
        # Never leave a stale publishable manifest behind if this attempt fails
        # validation or execution.
        stale_manifest = workdir / "manifest.json"
        if stale_manifest.exists() or stale_manifest.is_symlink():
            stale_manifest.unlink()
        # Imported lazily so importing cad_runner does not require the CAD
        # dependencies (CadQuery/OpenCASCADE/Gmsh) during unrelated unit tests.
        from .cad_adapter import build_cad
        from .cad_contract import validate_cad_request
        from .gmsh_adapter import mesh_step

        request = validate_cad_request(context.request)
        template = request["template"]
        stem = _STEM_BY_TEMPLATE[template]
        _remove_stale_outputs(workdir, stem)
        metadata = build_cad(request, workdir)
        if not isinstance(metadata, dict):
            raise RuntimeError("CAD adapter returned invalid metadata")
        qa = metadata.get("qa")
        if not isinstance(qa, dict) or qa.get("passed") is not True:
            raise RuntimeError("CAD geometry QA did not pass")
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
        _write_manifest(
            workdir,
            template=template,
            parameters=request["parameters"],
            mesh={
                "gate": "mesh-gate.json",
                "target_size_m": target_size_m,
                "min_angle_deg": MESH_MIN_ANGLE_DEG,
                "dimension": mesh_gate.get("dimension"),
                "passed": True,
            },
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
