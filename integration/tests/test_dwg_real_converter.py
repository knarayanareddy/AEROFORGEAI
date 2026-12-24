"""Real DXF to DWG tests through installed external converters.

Each test class is skipped when its converter is not available. Set
``AEROFORGE_TEST_OPENCADSTUDIO``, ``AEROFORGE_TEST_ODA``, or
``AEROFORGE_TEST_LIBREDWG`` to an executable or install directory, or put the
tool on ``PATH``. Converter binaries are not bundled in this repository.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import cadquery as cq
import ezdxf

from aeroforge_integration.drawing_adapter import (
    _dxf_roundtrip_signature,
    generate_drawings,
)


def _resolve_tool(env_name: str, names: tuple[str, ...]) -> str | None:
    configured = os.getenv(env_name, "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_dir():
            for name in names:
                tool = candidate / name
                if tool.is_file():
                    return str(tool)
            return str(candidate / names[0])
        return str(candidate)
    for name in names:
        executable = shutil.which(name)
        if executable:
            return executable
    return None


_REAL_OPENCADSTUDIO = _resolve_tool(
    "AEROFORGE_TEST_OPENCADSTUDIO", ("OpenCADStudio", "OpenCADStudio.AppImage", "opencadstudio")
)
_REAL_ODA = _resolve_tool("AEROFORGE_TEST_ODA", ("ODAFileConverter",))
_REAL_LIBREDWG = _resolve_tool("AEROFORGE_TEST_LIBREDWG", ("dxf2dwg", "dwgwrite"))


def _write_hole_plate_step(path: Path) -> Path:
    shape = (
        cq.Workplane("XY")
        .box(80.0, 50.0, 10.0)
        .translate((0.0, 0.0, 5.0))
        .faces(">Z")
        .workplane()
        .hole(12.0)
    )
    cq.exporters.export(shape, str(path))
    return path


def _run_converter(executable: str, source: Path, output: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if Path(executable).name.lower().endswith(".appimage"):
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    return subprocess.run(
        [
            executable,
            "--export",
            str(source),
            str(output),
            "--target-version",
            "2018",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )


@unittest.skipUnless(
    _REAL_OPENCADSTUDIO,
    "set AEROFORGE_TEST_OPENCADSTUDIO or install OpenCADStudio to run the real DWG engine test",
)
class RealOpenCadStudioDwgTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.step_path = _write_hole_plate_step(self.tmp / "hole-plate.step")

    def test_real_engine_writes_dwg_and_semantic_roundtrip_matches(self):
        executable = _REAL_OPENCADSTUDIO
        assert executable is not None
        self.assertTrue(Path(executable).is_file(), f"OpenCADStudio not found: {executable}")
        outdir = self.tmp / "drawing"
        payload = generate_drawings(
            self.step_path,
            outdir,
            title="AEROFORGE REAL DWG TEST",
            drawing_number="AF-DWG-REAL-001",
            revision="A",
            material="AL 6061",
            dwg_converter=executable,
        )

        self.assertTrue(payload["passed"])
        dwg_capability = payload["capabilities"]["dwg"]
        self.assertTrue(dwg_capability["supported"])
        self.assertEqual(dwg_capability["converter"], "opencadstudio")
        self.assertEqual(dwg_capability["dwg_version"], "R2018")
        self.assertTrue(dwg_capability["roundtrip"]["verified"])
        self.assertEqual(
            dwg_capability["roundtrip"]["method"], "opencadstudio_dwg_to_dxf"
        )

        dwg_path = outdir / "drawing.dwg"
        self.assertTrue(dwg_path.is_file())
        data = dwg_path.read_bytes()
        self.assertEqual(data[:6], b"AC1032")
        self.assertGreaterEqual(len(data), 64)
        record = payload["exports"]["dwg"]
        self.assertEqual(record["path"], "drawing.dwg")
        self.assertEqual(record["bytes"], len(data))
        self.assertEqual(record["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(record["converter"], "opencadstudio")
        self.assertEqual(record["dwg_version"], "R2018")
        self.assertTrue(record["roundtrip"]["verified"])
        recorded = json.loads((outdir / "drawing.json").read_text(encoding="utf-8"))
        self.assertEqual(recorded["exports"]["dwg"], record)
        self.assertEqual(
            recorded["capabilities"]["dwg"]["roundtrip"],
            dwg_capability["roundtrip"],
        )

        source_doc = ezdxf.readfile(outdir / "drawing.dxf")
        source_msp = source_doc.modelspace()
        source_dimensions = list(source_msp.query("DIMENSION"))
        source_texts = sorted(entity.dxf.text for entity in source_msp.query("TEXT"))
        # Six linear dimensions plus one grouped circular diameter callout.
        self.assertEqual(len(source_dimensions), len(payload["dimensions"]))
        self.assertEqual(len(source_dimensions), 7)
        self.assertIn("AEROFORGE REAL DWG TEST", source_texts)
        self.assertIn("DIA 12.00", (outdir / "drawing.svg").read_text(encoding="utf-8"))
        self.assertEqual(
            sorted(round(float(entity.get_measurement()), 3) for entity in source_dimensions),
            [10.0, 10.0, 12.0, 50.0, 50.0, 80.0, 80.0],
        )

        readback = self.tmp / "readback.dxf"
        completed = _run_converter(executable, dwg_path, readback)
        self.assertEqual(
            completed.returncode,
            0,
            f"OpenCADStudio DWG readback failed:\n{completed.stderr}\n{completed.stdout}",
        )
        self.assertTrue(readback.is_file())
        self.assertGreater(readback.stat().st_size, 0)

        roundtrip_doc = ezdxf.readfile(readback)
        self.assertEqual(roundtrip_doc.dxfversion, "AC1032")
        roundtrip_msp = roundtrip_doc.modelspace()
        self.assertEqual(
            sorted(entity.dxf.text for entity in roundtrip_msp.query("TEXT")),
            source_texts,
        )
        self.assertEqual(
            len(list(roundtrip_msp.query("DIMENSION"))), len(source_dimensions)
        )
        self.assertEqual(
            sorted(
                (
                    entity.dxf.layer,
                    round(float(entity.get_measurement()), 4),
                )
                for entity in roundtrip_msp.query("DIMENSION")
            ),
            sorted(
                (
                    entity.dxf.layer,
                    round(float(entity.get_measurement()), 4),
                )
                for entity in source_dimensions
            ),
        )
        source_layers = {layer.dxf.name.upper() for layer in source_doc.layers}
        roundtrip_layers = {layer.dxf.name.upper() for layer in roundtrip_doc.layers}
        self.assertTrue(
            {"OUTLINE", "HIDDEN", "DIM", "TITLE", "BORDER"}
            <= source_layers
            <= roundtrip_layers
        )
        self.assertTrue(set(source_doc.layouts.names()) <= set(roundtrip_doc.layouts.names()))
        self.assertIn("Sheet", roundtrip_doc.layouts)
        self.assertEqual(len(roundtrip_doc.audit().errors), 0)
        self.assertEqual(dwg_capability["roundtrip"]["dimensions"], 7)
        self.assertEqual(
            dwg_capability["roundtrip"]["layers"],
            len(source_layers - {"DEFPOINTS", "VIEWPORTS"}),
        )



@unittest.skipUnless(
    _REAL_ODA,
    "set AEROFORGE_TEST_ODA or install ODA File Converter to run the real ODA test",
)
class RealOdaDwgTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.step_path = _write_hole_plate_step(self.tmp / "hole-plate.step")

    def test_real_engine_writes_dwg_and_semantic_roundtrip_matches(self):
        executable = _REAL_ODA
        assert executable is not None
        self.assertTrue(Path(executable).is_file(), f"ODA File Converter not found: {executable}")
        outdir = self.tmp / "drawing"
        payload = generate_drawings(
            self.step_path,
            outdir,
            title="AEROFORGE REAL ODA TEST",
            drawing_number="AF-ODA-REAL-001",
            revision="A",
            material="AL 6061",
            dwg_converter=executable,
        )

        self.assertTrue(payload["passed"])
        dwg_capability = payload["capabilities"]["dwg"]
        self.assertTrue(dwg_capability["supported"])
        self.assertEqual(dwg_capability["converter"], "oda")
        self.assertEqual(dwg_capability["dwg_version"], "R2018")
        self.assertTrue(dwg_capability["roundtrip"]["verified"])
        self.assertEqual(dwg_capability["roundtrip"]["method"], "oda_dwg_to_dxf")
        self.assertEqual(dwg_capability["roundtrip"]["dxf_version"], "AC1032")
        self.assertEqual(dwg_capability["roundtrip"]["dimensions"], 7)

        dwg_path = outdir / "drawing.dwg"
        self.assertTrue(dwg_path.is_file())
        data = dwg_path.read_bytes()
        self.assertEqual(data[:6], b"AC1032")
        self.assertGreaterEqual(len(data), 64)
        record = payload["exports"]["dwg"]
        self.assertEqual(record["path"], "drawing.dwg")
        self.assertEqual(record["bytes"], len(data))
        self.assertEqual(record["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(record["converter"], "oda")
        self.assertEqual(record["dwg_version"], "R2018")
        self.assertTrue(record["roundtrip"]["verified"])
        recorded = json.loads((outdir / "drawing.json").read_text(encoding="utf-8"))
        self.assertEqual(recorded["exports"]["dwg"], record)
        self.assertEqual(
            recorded["capabilities"]["dwg"]["roundtrip"],
            dwg_capability["roundtrip"],
        )

        source_doc = ezdxf.readfile(outdir / "drawing.dxf")
        source_msp = source_doc.modelspace()
        source_dimensions = list(source_msp.query("DIMENSION"))
        self.assertEqual(len(source_dimensions), 7)
        self.assertEqual(
            sorted(round(float(entity.get_measurement()), 3) for entity in source_dimensions),
            [10.0, 10.0, 12.0, 50.0, 50.0, 80.0, 80.0],
        )
        source_texts = sorted(entity.dxf.text for entity in source_msp.query("TEXT"))
        self.assertIn("AEROFORGE REAL ODA TEST", source_texts)
        self.assertEqual(dwg_capability["roundtrip"]["texts"], len(source_texts))
        ignored_layers = {"DEFPOINTS", "VIEWPORTS"}
        source_layers = {
            str(layer.dxf.name).upper() for layer in source_doc.layers
        } - ignored_layers
        self.assertEqual(dwg_capability["roundtrip"]["layers"], len(source_layers))
        self.assertEqual(
            dwg_capability["roundtrip"]["layouts"],
            len(set(source_doc.layouts.names())),
        )


@unittest.skipUnless(
    _REAL_LIBREDWG,
    "set AEROFORGE_TEST_LIBREDWG or install GNU LibreDWG to run the real LibreDWG test",
)
class RealLibreDwgTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.step_path = _write_hole_plate_step(self.tmp / "hole-plate.step")

    def test_real_engine_writes_r2000_dwg_and_readback_preserves_content(self):
        executable = _REAL_LIBREDWG
        assert executable is not None
        self.assertTrue(Path(executable).is_file(), f"LibreDWG not found: {executable}")
        outdir = self.tmp / "drawing"
        payload = generate_drawings(
            self.step_path,
            outdir,
            title="AEROFORGE REAL LIBREDWG TEST",
            drawing_number="AF-LDWG-REAL-001",
            revision="A",
            material="AL 6061",
            dwg_converter=executable,
        )

        self.assertTrue(payload["passed"])
        dwg_capability = payload["capabilities"]["dwg"]
        self.assertTrue(dwg_capability["supported"])
        self.assertEqual(dwg_capability["converter"], "libredwg")
        self.assertEqual(dwg_capability["dwg_version"], "R2000")
        self.assertNotIn("roundtrip", dwg_capability)

        dwg_path = outdir / "drawing.dwg"
        self.assertTrue(dwg_path.is_file())
        data = dwg_path.read_bytes()
        self.assertEqual(data[:6], b"AC1015")
        self.assertGreaterEqual(len(data), 64)
        record = payload["exports"]["dwg"]
        self.assertEqual(record["path"], "drawing.dwg")
        self.assertEqual(record["bytes"], len(data))
        self.assertEqual(record["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(record["converter"], "libredwg")
        self.assertEqual(record["dwg_version"], "R2000")
        self.assertNotIn("roundtrip", record)
        recorded = json.loads((outdir / "drawing.json").read_text(encoding="utf-8"))
        self.assertEqual(recorded["exports"]["dwg"], record)

        # Read back the DWG with the sibling dwg2dxf tool from the same install.
        if Path(executable).name.startswith("dxf2dwg"):
            sibling = Path(executable).with_name("dwg2dxf")
            dwg2dxf = str(sibling) if sibling.is_file() else shutil.which("dwg2dxf")
        else:
            dwg2dxf = shutil.which("dwg2dxf")
        if not dwg2dxf:
            return
        readback = self.tmp / "readback.dxf"
        completed = subprocess.run(
            [dwg2dxf, "-y", "-o", str(readback), str(dwg_path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(
            completed.returncode,
            0,
            f"LibreDWG DWG readback failed:\n{completed.stderr}\n{completed.stdout}",
        )
        self.assertTrue(readback.is_file())
        roundtrip_doc = ezdxf.readfile(readback)
        self.assertEqual(roundtrip_doc.dxfversion, "AC1015")
        self.assertEqual(len(roundtrip_doc.audit().errors), 0)

        source_signature = _dxf_roundtrip_signature(outdir / "drawing.dxf")
        roundtrip_signature = _dxf_roundtrip_signature(readback)
        for field in ("texts", "entity_counts", "layers", "layouts"):
            self.assertEqual(
                source_signature[field],
                roundtrip_signature[field],
                f"LibreDWG readback changed {field}",
            )
        self.assertEqual(
            len(list(roundtrip_doc.modelspace().query("DIMENSION"))),
            sum(source_signature["dimensions"].values()),
        )
        source_doc = ezdxf.readfile(outdir / "drawing.dxf")
        def dimension_block_labels(document):
            labels = []
            for entity in document.modelspace().query("DIMENSION"):
                block = document.blocks.get(entity.dxf.geometry)
                if block is not None:
                    for item in block:
                        if item.dxftype() == "MTEXT":
                            labels.append(item.text)
            return sorted(labels)

        # LibreDWG 0.15 loses the rotation angle of rotated linear dimensions,
        # so get_measurement() returns 0 for vertical dimensions after readback.
        # The displayed dimension blocks and labels remain intact; this test
        # checks those and the entity/text/layer/layout parity instead.
        self.assertEqual(
            dimension_block_labels(source_doc),
            dimension_block_labels(roundtrip_doc),
        )


if __name__ == "__main__":
    unittest.main()
