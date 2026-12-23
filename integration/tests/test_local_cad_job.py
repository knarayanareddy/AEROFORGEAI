"""Local harness end-to-end tests for cad-parametric jobs.

These tests execute the real CadQuery/Gmsh pipeline through the local FastAPI
harness and verify manifest publication and hash-checked downloads. They do not
run SU2 and do not claim physics validation.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import signal
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from aeroforge_integration.server import create_app

TOKEN = "test-token-" + "b" * 40
HEADERS = {"Authorization": f"Bearer {TOKEN}"}

WEDGE_REQUEST = {
    "schema": "aeroforge.cad-request.v1",
    "template": "wedge-2d",
    "units": "m",
    "parameters": {"theta_deg": 10.0},
}
WEDGE_BODY = {"engine": "cad-parametric", "request": WEDGE_REQUEST}
BRACKET_REQUEST = {
    "schema": "aeroforge.cad-request.v1",
    "template": "mounting-bracket-3d",
    "units": "m",
    "parameters": {
        "length_m": 0.12,
        "width_m": 0.08,
        "thickness_m": 0.006,
        "hole_diameter_m": 0.008,
        "hole_inset_m": 0.012,
        "corner_radius_m": 0.004,
    },
}
BRACKET_BODY = {"engine": "cad-parametric", "request": BRACKET_REQUEST}
FLANGE_REQUEST = {
    "schema": "aeroforge.cad-request.v1",
    "template": "flange-3d",
    "units": "m",
    "parameters": {
        "outer_diameter_m": 0.12,
        "thickness_m": 0.008,
        "bore_diameter_m": 0.04,
        "bolt_circle_diameter_m": 0.09,
        "bolt_hole_diameter_m": 0.008,
        "bolt_hole_count": 6,
    },
}
FLANGE_BODY = {"engine": "cad-parametric", "request": FLANGE_REQUEST}


def key_for(body: dict[str, object]) -> str:
    return sha256(json.dumps(body, separators=(",", ":")).encode()).hexdigest()


def submit(client: TestClient, body: dict[str, object]):
    return client.post(
        "/v1/jobs",
        headers={**HEADERS, "Idempotency-Key": key_for(body)},
        json=body,
    )


TERMINAL_STATUSES = {"succeeded", "failed", "cancelled"}


def get_job_state(client: TestClient, job_id: str) -> dict[str, object] | None:
    response = client.get(f"/v1/jobs/{job_id}", headers=HEADERS)
    if response.status_code == 200:
        return response.json()
    return None


def stop_job(client: TestClient, job_id: str, timeout: float = 5.0) -> dict[str, object] | None:
    """Cancel a stuck job and wait until its worker thread has stopped."""
    client.post(f"/v1/jobs/{job_id}/cancel", headers=HEADERS)
    deadline = time.monotonic() + timeout
    last: dict[str, object] | None = None
    while time.monotonic() < deadline:
        last = get_job_state(client, job_id)
        if last is not None and last["status"] in TERMINAL_STATUSES:
            return last
        time.sleep(0.1)
    # A child that ignores SIGTERM would keep the non-daemon worker thread alive
    # until the runner timeout expires. Kill its process group as a last resort.
    process = getattr(client.app.state, "processes", {}).get(job_id)
    if process is not None and process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        kill_deadline = time.monotonic() + timeout
        while time.monotonic() < kill_deadline:
            last = get_job_state(client, job_id)
            if last is not None and last["status"] in TERMINAL_STATUSES:
                return last
            time.sleep(0.1)
    return last


def wait_for_terminal(client: TestClient, job_id: str, timeout: float = 90.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout
    last: dict[str, object] | None = None
    while time.monotonic() < deadline:
        last = get_job_state(client, job_id)
        if last is not None and last["status"] in TERMINAL_STATUSES:
            return last
        time.sleep(0.1)
    after_cancel = stop_job(client, job_id)
    raise AssertionError(
        f"CAD job did not finish within {timeout}s; "
        f"last state: {last!r}; after cancel: {after_cancel!r}"
    )


class LocalCadJobTests(unittest.TestCase):
    def _run_cad_job(
        self,
        client: TestClient,
        body: dict[str, object],
        *,
        required_artifacts: set[str],
        expected_template: str,
    ) -> dict[str, bytes]:
        response = submit(client, body)
        self.assertEqual(response.status_code, 202, response.text)
        job_id = response.json()["id"]
        state = wait_for_terminal(client, job_id)
        self.assertEqual(state["status"], "succeeded", state.get("error"))
        self.assertEqual(state["engine"], "cad-parametric")
        self.assertEqual(state["request"]["template"], expected_template)

        event_text = client.get(
            f"/v1/jobs/{job_id}/events?last_event_id=0", headers=HEADERS
        ).text
        self.assertIn("event: artifacts", event_text)
        self.assertIn("event: succeeded", event_text)

        manifest_response = client.get(
            f"/v1/jobs/{job_id}/artifacts/manifest.json", headers=HEADERS
        )
        self.assertEqual(manifest_response.status_code, 200)
        manifest = json.loads(manifest_response.content)
        self.assertEqual(manifest["schema"], "aeroforge.run-bundle.v2")
        self.assertEqual(manifest["engine"], "cad-parametric")
        self.assertEqual(manifest["engine_version"], "1")
        declared = {item["name"]: item for item in manifest["published_artifacts"]}
        self.assertTrue(
            required_artifacts.issubset(declared),
            f"missing artifacts: {sorted(required_artifacts - set(declared))}",
        )

        downloaded: dict[str, bytes] = {}
        for name in ["manifest.json", *declared]:
            artifact_response = client.get(
                f"/v1/jobs/{job_id}/artifacts/{name}", headers=HEADERS
            )
            self.assertEqual(artifact_response.status_code, 200, name)
            data = artifact_response.content
            digest = sha256(data).hexdigest()
            self.assertEqual(artifact_response.headers.get("X-Artifact-SHA256"), digest)
            if name in declared:
                self.assertEqual(digest, declared[name]["sha256"], name)
                self.assertEqual(len(data), declared[name]["bytes"], name)
            downloaded[name] = data

        qa = json.loads(downloaded["geometry-qa.json"])
        self.assertTrue(qa["passed"])
        self.assertEqual(qa["template"], expected_template)
        mesh_gate = json.loads(downloaded["mesh-gate.json"])
        self.assertTrue(mesh_gate["passed"])
        return downloaded

    def test_local_cad_jobs_run_end_to_end_for_both_templates(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(
                os.environ,
                {"SU2_BIN": "/nonexistent/SU2_CFD", "AEROFORGE_SU2_TIMEOUT": "30"},
                clear=False,
            ):
                os.environ.pop("AEROFORGE_PYTHON", None)
                app = create_app(
                    data_dir=Path(tmp), token=TOKEN, runner_enabled=True
                )
                with TestClient(app) as client:
                    wedge = self._run_cad_job(
                        client,
                        WEDGE_BODY,
                        required_artifacts={
                            "wedge.step",
                            "wedge.dxf",
                            "faces.json",
                            "geometry-qa.json",
                            "wedge.msh",
                            "mesh-gate.json",
                            "wedge.gcode",
                            "cam-plan.json",
                        },
                        expected_template="wedge-2d",
                    )
                    self.assertTrue(wedge["wedge.step"].startswith(b"ISO-10303-21"))
                    self.assertTrue(wedge["wedge.msh"].lstrip().startswith(b"$MeshFormat"))
                    self.assertEqual(json.loads(wedge["faces.json"])["schema"], "aeroforge.geometry.v2")
                    self.assertTrue(wedge["wedge.gcode"].startswith(b"%\n(AEROFORGE CAM"))
                    wedge_cam = json.loads(wedge["cam-plan.json"])
                    self.assertEqual(wedge_cam["schema"], "aeroforge.cam-plan.v1")
                    self.assertTrue(wedge_cam["passed"])

                    bracket = self._run_cad_job(
                        client,
                        BRACKET_BODY,
                        required_artifacts={
                            "part.step",
                            "part.stl",
                            "drawing.svg",
                            "drawing.dxf",
                            "drawing.pdf",
                            "drawing.json",
                            "faces.json",
                            "geometry-qa.json",
                            "part.msh",
                            "mesh-gate.json",
                            "part.gcode",
                            "cam-plan.json",
                        },
                        expected_template="mounting-bracket-3d",
                    )
                    self.assertTrue(bracket["part.step"].startswith(b"ISO-10303-21"))
                    self.assertGreater(len(bracket["part.stl"]), 0)
                    self.assertTrue(bracket["part.msh"].lstrip().startswith(b"$MeshFormat"))
                    self.assertIn(b"T2 M6", bracket["part.gcode"])
                    self.assertIn(b"T1 M6", bracket["part.gcode"])
                    bracket_cam = json.loads(bracket["cam-plan.json"])
                    self.assertEqual(bracket_cam["schema"], "aeroforge.cam-plan.v1")
                    self.assertTrue(bracket_cam["passed"])
                    self.assertEqual(len(bracket_cam["operations"][0]["holes"]), 4)
                    self.assertTrue(bracket["drawing.pdf"].startswith(b"%PDF"))
                    bracket_manifest = json.loads(bracket["manifest.json"])
                    self.assertEqual(bracket_manifest["drawing"]["sheet"], "drawing.pdf")

    def test_local_flange_job_runs_end_to_end_with_drawing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(
                os.environ,
                {"SU2_BIN": "/nonexistent/SU2_CFD", "AEROFORGE_SU2_TIMEOUT": "60"},
                clear=False,
            ):
                os.environ.pop("AEROFORGE_PYTHON", None)
                app = create_app(
                    data_dir=Path(tmp), token=TOKEN, runner_enabled=True
                )
                with TestClient(app) as client:
                    flange = self._run_cad_job(
                        client,
                        FLANGE_BODY,
                        required_artifacts={
                            "flange.step",
                            "flange.stl",
                            "drawing.svg",
                            "drawing.dxf",
                            "drawing.pdf",
                            "drawing.json",
                            "faces.json",
                            "geometry-qa.json",
                            "flange.msh",
                            "mesh-gate.json",
                            "flange.gcode",
                            "cam-plan.json",
                        },
                        expected_template="flange-3d",
                    )
                    self.assertTrue(flange["flange.step"].startswith(b"ISO-10303-21"))
                    self.assertGreater(len(flange["flange.stl"]), 0)
                    self.assertTrue(flange["flange.msh"].lstrip().startswith(b"$MeshFormat"))
                    self.assertTrue(flange["flange.gcode"].startswith(b"%\n(AEROFORGE CAM"))
                    self.assertTrue(flange["drawing.pdf"].startswith(b"%PDF"))
                    self.assertIn(b"flange-3d", flange["flange.gcode"])
                    manifest = json.loads(flange["manifest.json"])
                    self.assertEqual(manifest["drawing"]["passed"], True)
                    self.assertEqual(manifest["drawing"]["sheet"], "drawing.pdf")
                    self.assertFalse(manifest["drawing"]["dwg_supported"])
                    flange_cam = json.loads(flange["cam-plan.json"])
                    self.assertEqual(
                        [operation["id"] for operation in flange_cam["operations"]],
                        ["drill_bolt_holes", "pocket_center_bore", "profile_outer"],
                    )

    def test_invalid_cad_request_and_unknown_engine_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(data_dir=Path(tmp), token=TOKEN, runner_enabled=True)
            with TestClient(app) as client:
                bad_request = {
                    "engine": "cad-parametric",
                    "request": {
                        "schema": "aeroforge.cad-request.v1",
                        "template": "wedge-2d",
                        "units": "m",
                        "parameters": {"theta_deg": 30.0},
                    },
                }
                self.assertEqual(submit(client, bad_request).status_code, 422)
                unknown = {
                    "engine": "unknown-engine",
                    "request": {"template": "wedge-2d"},
                }
                self.assertEqual(submit(client, unknown).status_code, 422)

    def test_cad_intent_endpoint_parses_prompts_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(data_dir=Path(tmp), token=TOKEN, runner_enabled=False)
            with TestClient(app) as client:
                unauth = client.post(
                    "/v1/cad/intent",
                    json={"prompt": "make a 2D wedge with a 12 degree ramp"},
                )
                self.assertEqual(unauth.status_code, 401)
                wedge = client.post(
                    "/v1/cad/intent",
                    headers=HEADERS,
                    json={"prompt": "make a 2D wedge with a 12 degree ramp"},
                )
                self.assertEqual(wedge.status_code, 200, wedge.text)
                wedge_body = wedge.json()
                self.assertEqual(wedge_body["schema"], "aeroforge.cad-intent.v1")
                self.assertEqual(wedge_body["request"]["template"], "wedge-2d")
                self.assertEqual(wedge_body["request"]["parameters"], {"theta_deg": 12.0})
                bracket = client.post(
                    "/v1/cad/intent",
                    headers=HEADERS,
                    json={
                        "prompt": "mounting bracket 120 mm long, 80 mm wide, 6 mm thick, "
                        "8 mm holes, 12 mm inset, 4 mm corner radius"
                    },
                )
                self.assertEqual(bracket.status_code, 200, bracket.text)
                params = bracket.json()["request"]["parameters"]
                self.assertAlmostEqual(params["length_m"], 0.12)
                self.assertAlmostEqual(params["width_m"], 0.08)
                self.assertAlmostEqual(params["thickness_m"], 0.006)
                self.assertAlmostEqual(params["hole_diameter_m"], 0.008)
                self.assertAlmostEqual(params["hole_inset_m"], 0.012)
                self.assertAlmostEqual(params["corner_radius_m"], 0.004)
                bad = client.post(
                    "/v1/cad/intent",
                    headers=HEADERS,
                    json={"prompt": "design a gearbox"},
                )
                self.assertEqual(bad.status_code, 422)
                extra = client.post(
                    "/v1/cad/intent",
                    headers=HEADERS,
                    json={"prompt": "make a wedge 10 deg", "script": "print(1)"},
                )
                self.assertEqual(extra.status_code, 422)

    def test_old_database_adds_engine_column_and_defaults_to_wedge(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = Path(tmp) / "jobs.sqlite3"
            with sqlite3.connect(database) as db:
                db.execute(
                    "CREATE TABLE jobs (id TEXT PRIMARY KEY, status TEXT NOT NULL, "
                    "request_json TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, "
                    "error TEXT, workdir TEXT NOT NULL)"
                )
                db.execute(
                    "INSERT INTO jobs VALUES(?,?,?,?,?,?,?)",
                    (
                        "legacy-job",
                        "succeeded",
                        json.dumps({"kind": "wedge"}),
                        1.0,
                        2.0,
                        None,
                        str(Path(tmp) / "legacy-run"),
                    ),
                )
            app = create_app(data_dir=Path(tmp), token=TOKEN, runner_enabled=False)
            job = app.state.store.get("legacy-job")
            self.assertIsNotNone(job)
            self.assertEqual(job["engine"], "su2-wedge")


if __name__ == "__main__":
    unittest.main()
