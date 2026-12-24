"""Focused hardening tests for STEP units, CAD intent, and the local API."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from aeroforge_integration.server import MAX_REQUEST_BYTES, create_app
from aeroforge_integration.step_units import parse_step_length_unit_factor

TOKEN = "hardening-token-" + "c" * 32
HEADERS = {"Authorization": f"Bearer {TOKEN}"}


def _step_with(declarations: str) -> bytes:
    return (
        "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
        f"{declarations}\n"
        "ENDSEC;\nEND-ISO-10303-21;\n"
    ).encode("ascii")


VALID_CONTEXT = (
    "#9 = ( GEOMETRIC_REPRESENTATION_CONTEXT(3) "
    "GLOBAL_UNIT_ASSIGNED_CONTEXT((#5)) REPRESENTATION_CONTEXT('','') );"
)


class StepUnitHardeningTests(unittest.TestCase):
    def test_entity_like_text_in_strings_or_comments_cannot_shadow_the_length_unit(self):
        declarations = (
            "#1 = DESCRIPTION('#5 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );');\n"
            "/* #5 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) ); */\n"
            "#5 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n"
            + VALID_CONTEXT
        )
        self.assertEqual(parse_step_length_unit_factor(_step_with(declarations)), 1.0)

    def test_conversion_unit_with_comments_and_escaped_quotes_is_supported(self):
        declarations = (
            "#5 = ( LENGTH_UNIT() NAMED_UNIT('A;''B') "
            "CONVERSION_BASED_UNIT('INCH',#10) );\n"
            + VALID_CONTEXT
        )
        self.assertEqual(parse_step_length_unit_factor(_step_with(declarations)), 25.4)

    def test_duplicate_entities_and_unterminated_tokens_fail_closed(self):
        duplicate = (
            "#5 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n"
            "#5 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );\n"
            + VALID_CONTEXT
        )
        with self.assertRaisesRegex(ValueError, "more than once"):
            parse_step_length_unit_factor(_step_with(duplicate))
        with self.assertRaisesRegex(ValueError, "unterminated string or comment"):
            parse_step_length_unit_factor(_step_with("#1 = DESCRIPTION('oops);\n" + VALID_CONTEXT))
        with self.assertRaisesRegex(ValueError, "unterminated string or comment"):
            parse_step_length_unit_factor(_step_with("/* comment\n" + VALID_CONTEXT))


class LocalServerHardeningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.app = create_app(data_dir=self.tmp, token=TOKEN, runner_enabled=False)
        self.store = self.app.state.store

    def test_oversized_http_body_is_rejected_before_parsing(self):
        with TestClient(self.app) as client:
            response = client.post(
                "/v1/cad/intent",
                headers=HEADERS,
                content=b"{" + b" " * MAX_REQUEST_BYTES + b"}",
            )
        self.assertEqual(response.status_code, 413)

    def test_artifact_route_handles_a_deleted_or_missing_work_directory(self):
        self.store.create(
            "missing-work",
            {"kind": "wedge"},
            self.tmp / "runs" / "missing-work",
            engine="su2-wedge",
        )
        self.store.transition("missing-work", "running")
        self.store.transition("missing-work", "succeeded")
        with TestClient(self.app) as client:
            response = client.get(
                "/v1/jobs/missing-work/artifacts/wedge.step",
                headers=HEADERS,
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "artifact manifest is invalid")

    def test_oversized_last_event_id_header_does_not_break_event_stream(self):
        self.store.create(
            "finished-work",
            {"kind": "wedge"},
            self.tmp / "runs" / "finished-work",
            engine="su2-wedge",
        )
        self.store.transition("finished-work", "running")
        self.store.transition("finished-work", "succeeded")
        with TestClient(self.app) as client:
            response = client.get(
                "/v1/jobs/finished-work/events",
                headers={
                    **HEADERS,
                    "Last-Event-ID": "9" * 5000,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("event: succeeded", response.text)


if __name__ == "__main__":
    unittest.main()
