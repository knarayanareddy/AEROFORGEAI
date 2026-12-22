"""The unstructured SU2 case must match the CAD/Gmsh mesh, not overwrite it."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
BUILD_SCRIPT = ROOT / "scripts" / "build-su2-wedge.py"


class UnstructuredSu2CaseTests(unittest.TestCase):
    def test_unstructured_mode_writes_only_config_with_convergence_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            mesh_sentinel = out / "wedge.su2"
            mesh_sentinel.write_text("keep this Gmsh mesh\n", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(BUILD_SCRIPT), "--outdir", tmp,
                 "--mach", "5.5", "--theta", "10", "--unstructured"],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            config = (out / "wedge.cfg").read_text(encoding="utf-8")
            self.assertEqual(mesh_sentinel.read_text(encoding="utf-8"), "keep this Gmsh mesh\n")
            self.assertIn("SLOPE_LIMITER_FLOW= VAN_ALBADA_EDGE", config)
            self.assertIn("MUSCL_FLOW= YES", config)
            self.assertIn("CONV_RESIDUAL_MINVAL= -8", config)
            self.assertIn("MARKER_SUPERSONIC_INLET= ( inlet,", config)
            self.assertIn("MARKER_EULER= ( wall )", config)

    def test_default_mode_still_writes_structured_mesh_and_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, str(BUILD_SCRIPT), "--outdir", tmp,
                 "--nx", "20", "--ny", "20"],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue((Path(tmp) / "wedge.su2").is_file())
            config = (Path(tmp) / "wedge.cfg").read_text(encoding="utf-8")
            self.assertIn("SLOPE_LIMITER_FLOW= VENKATAKRISHNAN", config)


if __name__ == "__main__":
    unittest.main()
