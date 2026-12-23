"""Tests for deterministic 3-D STEP to 2-D engineering drawing generation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import cadquery as cq
import ezdxf

from aeroforge_integration.drawing_adapter import export_dwg, generate_drawings


_FAKE_CONVERTER = '''
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log = os.environ.get("FAKE_DWG_LOG")
if log:
    Path(log).write_text(json.dumps({"args": args}), encoding="utf-8")
if os.environ.get("FAKE_DWG_WRITE", "1") == "1":
    out = None
    if len(args) >= 7 and args[3] == "DWG" and args[2].upper().startswith("ACAD"):
        out_dir = Path(args[1])
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "drawing.dwg"
    elif "-o" in args:
        out = Path(args[args.index("-o") + 1])
    elif len(args) >= 2:
        out = Path(args[1])
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        header = os.environ.get("FAKE_DWG_HEADER", "AC1032").encode("ascii")
        out.write_bytes(header + b"0" * 120)
sys.exit(int(os.environ.get("FAKE_DWG_EXIT", "0")))
'''


def _write_box_step(path: Path, *, metres: bool = False) -> Path:
    if metres:
        shape = cq.Workplane("XY").box(0.04, 0.024, 0.008).translate((0, 0, 0.004))
    else:
        shape = cq.Workplane("XY").box(40, 24, 8).translate((0, 0, 4))
    cq.exporters.export(shape, str(path))
    return path


class DrawingAdapterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env_patch = mock.patch.dict(os.environ, {}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("AEROFORGE_DWG_CONVERTER", None)
        self.step_path = _write_box_step(self.tmp / "part.step")

    def _write_fake_converter(self, bindir: Path, name: str) -> Path:
        bindir.mkdir(parents=True, exist_ok=True)
        path = bindir / name
        path.write_text(f"#!{sys.executable}\n" + _FAKE_CONVERTER, encoding="utf-8")
        path.chmod(0o755)
        return path

    def _fake_env(self, bindir: Path, log: Path, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
        env["DISPLAY"] = ":99"
        env["FAKE_DWG_LOG"] = str(log)
        env.update(extra)
        return env

    def _generate(self, outdir: Path) -> dict:
        return generate_drawings(
            self.step_path,
            outdir,
            title="AEROFORGE TEST PART",
            drawing_number="AF-2026-001",
            revision="B",
            material="AL 6061",
        )

    def test_generates_real_sheet_and_native_dxf_dimensions(self):
        outdir = self.tmp / "drawing"
        payload = self._generate(outdir)

        self.assertEqual(payload["schema"], "aeroforge.drawing.v1")
        self.assertTrue(payload["passed"])
        title_block = payload["title_block"]
        self.assertEqual(title_block["title"], "AEROFORGE TEST PART")
        self.assertEqual(title_block["drawing_number"], "AF-2026-001")
        self.assertEqual(title_block["revision"], "B")
        self.assertEqual(title_block["material"], "AL 6061")
        self.assertEqual(title_block["units"], "mm")
        self.assertEqual(title_block["sheet"], "1 OF 1")
        self.assertEqual(title_block["projection"], "THIRD ANGLE")
        self.assertRegex(title_block["scale"], r"^\d+(\.\d+)?:\d+(\.\d+)?$")

        self.assertEqual(
            [view["name"] for view in payload["views"]],
            ["front", "top", "right", "isometric"],
        )
        views = {view["name"]: view for view in payload["views"]}
        for view in views.values():
            self.assertGreater(view["primitives"]["outline"] + view["primitives"]["hidden"], 0)
        front = views["front"]["model_bounds_mm"]
        top = views["top"]["model_bounds_mm"]
        right = views["right"]["model_bounds_mm"]
        self.assertAlmostEqual(front["x"][1] - front["x"][0], 40.0, places=3)
        self.assertAlmostEqual(front["y"][1] - front["y"][0], 8.0, places=3)
        self.assertAlmostEqual(top["x"][1] - top["x"][0], 40.0, places=3)
        self.assertAlmostEqual(top["y"][1] - top["y"][0], 24.0, places=3)
        self.assertAlmostEqual(right["x"][1] - right["x"][0], 24.0, places=3)
        self.assertAlmostEqual(right["y"][1] - right["y"][0], 8.0, places=3)

        measurements = {
            (dim["view"], dim["label"]): dim["measurement_mm"]
            for dim in payload["dimensions"]
        }
        self.assertAlmostEqual(measurements[("front", "FRONT WIDTH")], 40.0, places=3)
        self.assertAlmostEqual(measurements[("front", "FRONT HEIGHT")], 8.0, places=3)
        self.assertAlmostEqual(measurements[("top", "TOP WIDTH")], 40.0, places=3)
        self.assertAlmostEqual(measurements[("top", "TOP HEIGHT")], 24.0, places=3)

        self.assertTrue(payload["capabilities"]["orthographic_views"])
        self.assertTrue(payload["capabilities"]["hidden_lines"])
        self.assertTrue(payload["capabilities"]["native_dxf_dimensions"])
        self.assertTrue(payload["capabilities"]["pdf"])
        self.assertFalse(payload["capabilities"]["dwg"]["supported"])
        self.assertIn("DWG", payload["capabilities"]["dwg"]["reason"])
        self.assertFalse((outdir / "drawing.dwg").exists())

        names = ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json")
        for name in names:
            path = outdir / name
            self.assertTrue(path.is_file(), name)
            self.assertGreater(path.stat().st_size, 0, name)
        self.assertEqual(
            payload["exports"],
            {
                "svg": {
                    "path": "drawing.svg",
                    "bytes": (outdir / "drawing.svg").stat().st_size,
                    "sha256": hashlib.sha256((outdir / "drawing.svg").read_bytes()).hexdigest(),
                    "media_type": "image/svg+xml",
                },
                "dxf": {
                    "path": "drawing.dxf",
                    "bytes": (outdir / "drawing.dxf").stat().st_size,
                    "sha256": hashlib.sha256((outdir / "drawing.dxf").read_bytes()).hexdigest(),
                    "media_type": "image/vnd.dxf",
                },
                "pdf": {
                    "path": "drawing.pdf",
                    "bytes": (outdir / "drawing.pdf").stat().st_size,
                    "sha256": hashlib.sha256((outdir / "drawing.pdf").read_bytes()).hexdigest(),
                    "media_type": "application/pdf",
                },
            },
        )
        self.assertEqual(payload, json.loads((outdir / "drawing.json").read_text(encoding="utf-8")))

        svg = (outdir / "drawing.svg").read_text(encoding="utf-8")
        self.assertIn('viewBox="0 0 420 297"', svg)
        self.assertIn("AEROFORGE TEST PART", svg)
        self.assertIn("AF-2026-001", svg)
        self.assertIn("AL 6061", svg)
        self.assertIn("FRONT VIEW", svg)
        self.assertIn("TOP VIEW", svg)
        self.assertIn("RIGHT VIEW", svg)
        self.assertIn("ISOMETRIC VIEW", svg)
        self.assertIn("THIRD ANGLE", svg)
        self.assertIn("40.00", svg)

        pdf = (outdir / "drawing.pdf").read_bytes()
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        self.assertIn(b"AEROFORGE TEST PART", pdf)
        self.assertIn(b"AF-2026-001", pdf)
        self.assertIn(b"FRONT VIEW", pdf)
        self.assertIn(b"TOP VIEW", pdf)
        self.assertIn(b"ISOMETRIC VIEW", pdf)
        self.assertIn(b"40.00", pdf)

        doc = ezdxf.readfile(outdir / "drawing.dxf")
        self.assertEqual(doc.dxfversion, "AC1032")
        layer_names = {layer.dxf.name for layer in doc.layers}
        self.assertTrue({"OUTLINE", "HIDDEN", "DIM", "TITLE", "BORDER"} <= layer_names)
        msp = doc.modelspace()
        dimensions = list(msp.query("DIMENSION"))
        self.assertGreaterEqual(len(dimensions), 4)
        self.assertTrue(all(entity.dxf.layer == "DIM" for entity in dimensions))
        # The sheet view is scaled, so the AERO dimension style carries
        # DIMLFAC = 1/scale. Displayed values must match model millimetres.
        dimstyle = doc.dimstyles.get("AERO")
        dimlfac = float(dimstyle.dxf.get("dimlfac", 1.0))
        scaled_measurements = sorted(
            round(float(entity.get_measurement()) * dimlfac, 3)
            for entity in dimensions
        )
        self.assertEqual(scaled_measurements, [8.0, 24.0, 40.0, 40.0])
        dimension_blocks = [block for block in doc.blocks if block.name.startswith("*D")]
        self.assertGreaterEqual(len(dimension_blocks), 4)
        self.assertTrue(all(len(list(block)) > 0 for block in dimension_blocks))
        texts = [entity.dxf.text for entity in msp.query("TEXT")]
        for expected in (
            "AEROFORGE TEST PART",
            "AF-2026-001",
            "B",
            "AL 6061",
            "FRONT VIEW",
            "TOP VIEW",
            "RIGHT VIEW",
            "ISOMETRIC VIEW",
            "THIRD ANGLE",
            "1 OF 1",
        ):
            self.assertIn(expected, texts)
        outline = list(msp.query('LWPOLYLINE[layer=="OUTLINE"]'))
        border = list(msp.query('LWPOLYLINE[layer=="BORDER"]'))
        self.assertGreaterEqual(len(outline), 4)
        self.assertGreaterEqual(len(border), 3)

    def test_a4_sheet_with_custom_title_block_and_native_dimensions(self):
        outdir = self.tmp / "a4-drawing"
        title = "A" * 80
        payload = generate_drawings(
            self.step_path,
            outdir,
            title=title,
            drawing_number="AF-2026-BRACKET-000001",
            revision="C",
            material="STAINLESS STEEL 316L",
            sheet_size="A4",
        )
        self.assertEqual(payload["sheet_size"], "A4")
        self.assertEqual(payload["sheet_width_mm"], 297.0)
        self.assertEqual(payload["sheet_height_mm"], 210.0)
        title_block = payload["title_block"]
        self.assertEqual(title_block["title"], title)
        self.assertEqual(title_block["drawing_number"], "AF-2026-BRACKET-000001")
        self.assertEqual(title_block["revision"], "C")
        self.assertEqual(title_block["material"], "STAINLESS STEEL 316L")
        self.assertEqual(title_block["sheet_size"], "A4")
        self.assertEqual(title_block["units"], "mm")
        self.assertEqual(title_block["sheet"], "1 OF 1")
        self.assertEqual(title_block["projection"], "THIRD ANGLE")
        self.assertEqual(payload, json.loads((outdir / "drawing.json").read_text(encoding="utf-8")))

        measurements = {
            (dim["view"], dim["label"]): dim["measurement_mm"]
            for dim in payload["dimensions"]
        }
        self.assertAlmostEqual(measurements[("front", "FRONT WIDTH")], 40.0, places=3)
        self.assertAlmostEqual(measurements[("front", "FRONT HEIGHT")], 8.0, places=3)
        self.assertAlmostEqual(measurements[("top", "TOP WIDTH")], 40.0, places=3)
        self.assertAlmostEqual(measurements[("top", "TOP HEIGHT")], 24.0, places=3)

        svg = (outdir / "drawing.svg").read_text(encoding="utf-8")
        self.assertIn('width="297mm" height="210mm" viewBox="0 0 297 210"', svg)
        self.assertIn('width="297" height="210" fill="#ffffff"', svg)
        self.assertIn(title, svg)
        self.assertIn("SHEET SIZE", svg)
        self.assertIn(">A4<", svg)

        pdf = (outdir / "drawing.pdf").read_bytes()
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        self.assertIn(b"/MediaBox [0 0 841.890 595.276]", pdf)
        self.assertIn(title.encode("ascii"), pdf)

        doc = ezdxf.readfile(outdir / "drawing.dxf")
        self.assertEqual(doc.dxfversion, "AC1032")
        self.assertEqual(int(doc.header["$INSUNITS"]), 4)
        msp = doc.modelspace()
        dimensions = list(msp.query("DIMENSION"))
        self.assertEqual(len(dimensions), 4)
        dimstyle = doc.dimstyles.get("AERO")
        dimlfac = float(dimstyle.dxf.get("dimlfac", 1.0))
        self.assertEqual(
            sorted(round(float(entity.get_measurement()) * dimlfac, 3) for entity in dimensions),
            [8.0, 24.0, 40.0, 40.0],
        )
        texts = [entity.dxf.text for entity in msp.query("TEXT")]
        for expected in (title, "AF-2026-BRACKET-000001", "C", "STAINLESS STEEL 316L", "A4", "SHEET SIZE"):
            self.assertIn(expected, texts)
        from ezdxf import bbox as ezdxf_bbox

        bbox = ezdxf_bbox.extents(msp)
        self.assertGreaterEqual(bbox.extmin.x, 0.0)
        self.assertGreaterEqual(bbox.extmin.y, 0.0)
        self.assertLessEqual(bbox.extmax.x, 297.0)
        self.assertLessEqual(bbox.extmax.y, 210.0)
        border_points = [
            point
            for entity in msp.query('LWPOLYLINE[layer=="BORDER"]')
            for point in entity.get_points("xy")
        ]
        self.assertIn((287.0, 200.0), border_points)
        self.assertIn((142.0, 10.0), border_points)

    def test_outputs_are_deterministic(self):
        first = self.tmp / "first"
        second = self.tmp / "second"
        self._generate(first)
        self._generate(second)
        for name in ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json"):
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes(), name)

    def test_metre_valued_step_scales_to_millimetres(self):
        metre_step = _write_box_step(self.tmp / "metre-part.step", metres=True)
        payload = generate_drawings(metre_step, self.tmp / "metre-drawing")
        views = {view["name"]: view for view in payload["views"]}
        front = views["front"]["model_bounds_mm"]
        self.assertAlmostEqual(front["x"][1] - front["x"][0], 40.0, places=3)
        self.assertAlmostEqual(front["y"][1] - front["y"][0], 8.0, places=3)
        measurements = {
            (dim["view"], dim["label"]): dim["measurement_mm"]
            for dim in payload["dimensions"]
        }
        self.assertAlmostEqual(measurements[("front", "FRONT WIDTH")], 40.0, places=3)

    def test_invalid_inputs_and_title_fields_fail_closed(self):
        outdir = self.tmp / "bad"
        with self.assertRaisesRegex(ValueError, "does not exist"):
            generate_drawings(self.tmp / "missing.step", outdir)
        empty = self.tmp / "empty.step"
        empty.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "empty"):
            generate_drawings(empty, outdir)
        not_step = self.tmp / "not.step"
        not_step.write_text("hello world", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ISO-10303-21"):
            generate_drawings(not_step, outdir)
        corrupt = self.tmp / "corrupt.step"
        corrupt.write_bytes(b"ISO-10303-21;\nNOT A REAL STEP BODY\nEND-ISO-10303-21;\n")
        with self.assertRaises(ValueError):
            generate_drawings(corrupt, outdir)

        invalid_fields = (
            {"title": ""},
            {"title": "x" * 81},
            {"title": "BAD\nTITLE"},
            {"title": " PADDED "},
            {"title": 5},
            {"drawing_number": "../escape"},
            {"drawing_number": "AF..001"},
            {"drawing_number": ""},
            {"drawing_number": "A" * 33},
            {"revision": "A B"},
            {"revision": "TOOLONGREV"},
            {"revision": "A" * 9},
            {"material": "AL\n6061"},
            {"material": "M" * 41},
            {"sheet_size": "A5"},
            {"sheet_size": " A4"},
            {"sheet_size": 3},
        )
        for change in invalid_fields:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    generate_drawings(self.step_path, outdir, **change)
        self.assertFalse((outdir / "drawing.json").exists())

    def test_invalid_rendered_output_fails_closed_and_removes_outputs(self):
        outdir = self.tmp / "invalid-render"
        with mock.patch(
            "aeroforge_integration.drawing_adapter._render_pdf",
            return_value=b"not a pdf",
        ):
            with self.assertRaisesRegex(ValueError, "PDF has an invalid header"):
                generate_drawings(self.step_path, outdir)
        for name in ("drawing.svg", "drawing.dxf", "drawing.pdf", "drawing.json"):
            self.assertFalse((outdir / name).exists(), name)

    def test_export_dwg_fails_closed_without_converter(self):
        outdir = self.tmp / "dwg"
        self._generate(outdir)
        env = {key: value for key, value in os.environ.items() if key != "AEROFORGE_DWG_CONVERTER"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "DWG export requires an external converter"):
                export_dwg(outdir / "drawing.dxf", outdir)
        self.assertFalse((outdir / "drawing.dwg").exists())
        with self.assertRaisesRegex(ValueError, "missing or empty"):
            export_dwg(outdir / "missing.dxf", outdir)
        with self.assertRaisesRegex(ValueError, "reported failure"):
            export_dwg(outdir / "drawing.dxf", outdir, converter=lambda _src, _dst: False)
        self.assertFalse((outdir / "drawing.dwg").exists())

    def test_oda_backend_generates_and_wires_dwg_from_drawing(self):
        bindir = self.tmp / "oda-bin"
        self._write_fake_converter(bindir, "ODAFileConverter")
        log = self.tmp / "oda-args.json"
        outdir = self.tmp / "oda-drawing"
        env = self._fake_env(bindir, log, AEROFORGE_DWG_CONVERTER="oda")
        with mock.patch.dict(os.environ, env, clear=True):
            payload = self._generate(outdir)

        self.assertTrue(payload["capabilities"]["dwg"]["supported"])
        self.assertEqual(payload["capabilities"]["dwg"]["converter"], "oda")
        self.assertEqual(payload["capabilities"]["dwg"]["dwg_version"], "R2018")
        dwg = outdir / "drawing.dwg"
        self.assertTrue(dwg.is_file())
        data = dwg.read_bytes()
        self.assertEqual(data[:6], b"AC1032")
        record = payload["exports"]["dwg"]
        self.assertEqual(record["path"], "drawing.dwg")
        self.assertEqual(record["bytes"], len(data))
        self.assertEqual(record["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(record["converter"], "oda")
        self.assertEqual(record["dwg_version"], "R2018")
        self.assertEqual(record["media_type"], "application/acad")
        recorded = json.loads((outdir / "drawing.json").read_text(encoding="utf-8"))
        self.assertEqual(recorded["exports"]["dwg"], record)
        args = json.loads(log.read_text(encoding="utf-8"))["args"]
        self.assertEqual(len(args), 7)
        self.assertEqual(args[2:], ["ACAD2018", "DWG", "0", "1", "*.dxf"])
        self.assertNotEqual(args[0], args[1])

    def test_oda_nonzero_exit_with_valid_output_is_accepted(self):
        bindir = self.tmp / "oda-crash-bin"
        self._write_fake_converter(bindir, "ODAFileConverter")
        log = self.tmp / "oda-crash-args.json"
        env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="oda",
            FAKE_DWG_EXIT="139",
        )
        outdir = self.tmp / "oda-crash-drawing"
        with mock.patch.dict(os.environ, env, clear=True):
            payload = self._generate(outdir)
            record = export_dwg(outdir / "drawing.dxf", outdir, converter="oda")
        self.assertTrue(payload["capabilities"]["dwg"]["supported"])
        self.assertEqual(record["converter"], "oda")
        self.assertEqual((outdir / "drawing.dwg").read_bytes()[:6], b"AC1032")

    def test_libredwg_backend_uses_r2000_command_and_validates_output(self):
        bindir = self.tmp / "libredwg-bin"
        self._write_fake_converter(bindir, "dxf2dwg")
        log = self.tmp / "libredwg-args.json"
        outdir = self.tmp / "libredwg-drawing"
        self._generate(outdir)
        env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="libredwg",
            FAKE_DWG_HEADER="AC1015",
        )
        with mock.patch.dict(os.environ, env, clear=True):
            record = export_dwg(outdir / "drawing.dxf", outdir, converter="libredwg")
        self.assertEqual(record["converter"], "libredwg")
        self.assertEqual(record["dwg_version"], "R2000")
        self.assertEqual((outdir / "drawing.dwg").read_bytes()[:6], b"AC1015")
        args = json.loads(log.read_text(encoding="utf-8"))["args"]
        self.assertEqual(args[:3], ["--as", "r2000", "-o"])
        self.assertEqual(Path(args[3]).name, "drawing.dwg")
        self.assertEqual(Path(args[-1]).name, "drawing.dxf")

    def test_generic_command_contract_still_works(self):
        bindir = self.tmp / "custom-bin"
        script = self._write_fake_converter(bindir, "custom-dwg")
        log = self.tmp / "custom-args.json"
        outdir = self.tmp / "custom-drawing"
        self._generate(outdir)
        env = self._fake_env(bindir, log, AEROFORGE_DWG_CONVERTER="")
        with mock.patch.dict(os.environ, env, clear=True):
            record = export_dwg(outdir / "drawing.dxf", outdir, converter=str(script))
        self.assertEqual(record["converter"], "custom")
        self.assertEqual(record["dwg_version"], "DWG")
        self.assertEqual((outdir / "drawing.dwg").read_bytes()[:6], b"AC1032")
        args = json.loads(log.read_text(encoding="utf-8"))["args"]
        self.assertEqual(
            args,
            [str(outdir / "drawing.dxf"), str(outdir / "drawing.dwg")],
        )

    def test_dwg_converter_failures_fail_closed_and_remove_stale_output(self):
        bindir = self.tmp / "fail-bin"
        self._write_fake_converter(bindir, "ODAFileConverter")
        log = self.tmp / "fail-args.json"
        outdir = self.tmp / "fail-drawing"
        self._generate(outdir)
        dxf = outdir / "drawing.dxf"
        stale = outdir / "drawing.dwg"

        scenarios = (
            ({"FAKE_DWG_WRITE": "0"}, "produced no DWG output"),
            ({"FAKE_DWG_HEADER": "NOTDWG"}, "invalid DWG header"),
            ({"FAKE_DWG_HEADER": "AC1015"}, "expected AC1032"),
        )
        for extra, message in scenarios:
            with self.subTest(extra=extra):
                stale.write_bytes(b"stale")
                env = self._fake_env(bindir, log, AEROFORGE_DWG_CONVERTER="oda", **extra)
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaisesRegex(ValueError, message):
                        export_dwg(dxf, outdir, converter="oda")
                self.assertFalse(stale.exists())

        fresh = self.tmp / "fail-generate"
        env = self._fake_env(
            bindir,
            log,
            AEROFORGE_DWG_CONVERTER="oda",
            FAKE_DWG_WRITE="0",
        )
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "produced no DWG output"):
                self._generate(fresh)
        self.assertFalse((fresh / "drawing.dwg").exists())
        self.assertFalse((fresh / "drawing.json").exists())

    def test_configured_backend_missing_fails_closed(self):
        outdir = self.tmp / "missing-backend"
        self._generate(outdir)
        empty_bin = self.tmp / "empty-bin"
        empty_bin.mkdir()
        env = {
            "PATH": str(empty_bin),
            "AEROFORGE_DWG_CONVERTER": "oda",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ValueError, "ODA File Converter was not found"):
                export_dwg(outdir / "drawing.dxf", outdir, converter="oda")
            fresh = self.tmp / "missing-backend-generate"
            with self.assertRaisesRegex(ValueError, "ODA File Converter was not found"):
                self._generate(fresh)
        self.assertFalse((fresh / "drawing.dwg").exists())


if __name__ == "__main__":
    unittest.main()
