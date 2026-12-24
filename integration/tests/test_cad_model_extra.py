"""Focused regression tests for CAD model/QA/Gmsh metadata hardening."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
try:
    import cadquery as cq
    import gmsh as _gmsh  # noqa: F401
except (ImportError, OSError) as exc:  # pragma: no cover - runtime dependent
    cq = None
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None

from aeroforge_integration.cad_adapter import _export_step
from aeroforge_integration.cad_templates import describe_shape_entities
from aeroforge_integration.gmsh_adapter import GEOMETRY_SCHEMA, _load_metadata, mesh_step


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_metadata(step_path: Path, shape, *, solid_count: int) -> Path:
    metadata = {
        "schema": GEOMETRY_SCHEMA,
        "template": "general-3d",
        "dimension": 3,
        "units": "m",
        "solid_count": solid_count,
        "step": {
            "path": step_path.name,
            "sha256": _sha256(step_path),
            "bytes": step_path.stat().st_size,
        },
        "qa": {"path": "geometry-qa.json", "passed": True},
        "tags": {"body": describe_shape_entities(shape, "face")},
    }
    path = step_path.parent / "faces.json"
    path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return path


@unittest.skipIf(cq is None, f"CadQuery/Gmsh unavailable: {_IMPORT_ERROR}")
class CadModelExtraTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_gmsh_rejects_metadata_solid_count_that_does_not_match_step(self):
        shape = cq.Workplane("XY").box(0.04, 0.03, 0.02).val()
        root = self.tmp / "mismatch"
        root.mkdir()
        step_path = root / "model.step"
        _export_step(cq, shape, step_path)
        metadata_path = _write_metadata(step_path, shape, solid_count=2)
        metadata, tags = _load_metadata(step_path, metadata_path)
        self.assertEqual(metadata["solid_count"], 2)
        self.assertIn("body", tags)
        with self.assertRaisesRegex(ValueError, "declares 2 solids"):
            mesh_step(
                step_path,
                root,
                target_size_m=0.02,
                metadata_path=metadata_path,
            )

    def test_gmsh_rejects_invalid_3d_solid_count_in_metadata(self):
        shape = cq.Workplane("XY").box(0.04, 0.03, 0.02).val()
        root = self.tmp / "bad-count"
        root.mkdir()
        step_path = root / "model.step"
        _export_step(cq, shape, step_path)
        metadata_path = _write_metadata(step_path, shape, solid_count=0)
        with self.assertRaisesRegex(ValueError, "at least 1"):
            _load_metadata(step_path, metadata_path)


if __name__ == "__main__":
    unittest.main()
