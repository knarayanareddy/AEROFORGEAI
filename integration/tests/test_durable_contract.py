import json
from datetime import datetime, timezone
from pathlib import Path
import unittest

from aeroforge_integration.artifact_contract import is_valid_artifact_name
from aeroforge_integration.postgres_store import (
    CONTRACT_EVENTS,
    event_record,
    job_state,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "durable-contract"
CREATED = datetime.fromtimestamp(1766250000, tz=timezone.utc)


class DurableContractTests(unittest.TestCase):
    def test_job_state_matches_shared_fixture(self):
        expected = json.loads((FIXTURES / "job-state.json").read_text(encoding="utf-8"))
        row = {
            "id": expected["id"],
            "status": expected["status"],
            "engine": expected["engine"],
            "request_json": json.dumps(expected["request"]),
            "created_at": CREATED,
            "updated_at": CREATED,
            "error_code": None,
            "error_detail": None,
        }
        self.assertEqual(job_state(row), expected)

    def test_event_record_matches_shared_fixture(self):
        expected = json.loads((FIXTURES / "job-event.json").read_text(encoding="utf-8"))
        row = {
            "sequence": expected["id"],
            "event": expected["event"],
            "payload": json.dumps(expected["data"]),
            "created_at": CREATED,
        }
        self.assertEqual(event_record(row), expected)

    def test_mappers_fail_closed(self):
        with self.assertRaises(ValueError):
            job_state({"id": "x", "status": "exploded", "engine": "su2-wedge", "request_json": "{}", "created_at": CREATED})
        with self.assertRaises(ValueError):
            job_state({"id": "x", "status": "queued", "engine": "su2-wedge", "request_json": "[]", "created_at": CREATED})
        with self.assertRaises(ValueError):
            job_state({"id": "x", "status": "queued", "engine": "Bad Engine", "request_json": "{}", "created_at": CREATED})
        with self.assertRaises(ValueError):
            job_state({"id": "x", "status": "queued", "request_json": "{}", "created_at": CREATED})
        with self.assertRaises(ValueError):
            event_record({"sequence": 1, "event": "cancel_requested", "payload": "{}", "created_at": CREATED})
        with self.assertRaises(ValueError):
            event_record({"sequence": -1, "event": "queued", "payload": "{}", "created_at": CREATED})
        with self.assertRaises(ValueError):
            event_record({"sequence": 1, "event": "queued", "payload": "[]", "created_at": CREATED})

    def test_contract_vocabulary_is_exact_and_artifacts_are_not_allowlisted(self):
        self.assertEqual(CONTRACT_EVENTS, {"queued", "running", "succeeded", "failed", "cancelled", "artifacts"})
        for name in (
            "manifest.json",
            "aeroforge-run.zip",
            "model.step",
            "report.json",
            "optional.log",
        ):
            self.assertTrue(is_valid_artifact_name(name))
        for name in ("../escape", "dir/file", "", ".hidden", "name with space", "x" * 129):
            self.assertFalse(is_valid_artifact_name(name))


if __name__ == "__main__":
    unittest.main()
