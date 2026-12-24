from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from aeroforge_integration.migrations import (
    MIGRATION_LOCK_ID,
    MigrationChecksumError,
    MigrationError,
    UnknownMigrationError,
    apply_migrations,
    discover_migrations,
    plan_migrations,
)

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "run-production-migrations.py"


class FakeDatabaseError(RuntimeError):
    pass


class _FakeTransaction:
    def __init__(self, connection: "FakeConnection"):
        self.connection = connection
        self.snapshot: tuple[dict[str, str], list[str]] | None = None

    def __enter__(self):
        self.snapshot = (dict(self.connection.applied), list(self.connection.executed))
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None and self.snapshot is not None:
            self.connection.applied, self.connection.executed = self.snapshot
        return False


class _FakeCursor:
    def __init__(self, connection: "FakeConnection"):
        self.connection = connection
        self.rows: list[dict[str, str]] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql: str, params: tuple[object, ...] = ()):
        normalized = " ".join(sql.split())
        if normalized.startswith("SELECT pg_advisory_lock"):
            self.connection.locked = params == (MIGRATION_LOCK_ID,)
            self.rows = []
            return
        if normalized.startswith("SELECT pg_advisory_unlock"):
            self.connection.locked = False
            self.rows = []
            return
        if normalized.startswith("CREATE TABLE IF NOT EXISTS schema_migrations"):
            self.connection.ledger_created = True
            self.rows = []
            return
        if normalized.startswith("SELECT version, checksum FROM schema_migrations"):
            self.rows = [
                {"version": version, "checksum": checksum}
                for version, checksum in sorted(self.connection.applied.items())
            ]
            return
        if normalized.startswith("INSERT INTO schema_migrations"):
            version, checksum = params
            assert isinstance(version, str) and isinstance(checksum, str)
            self.connection.applied[version] = checksum
            self.rows = []
            return
        if "RAISE_ERROR" in sql:
            raise FakeDatabaseError("forced migration failure")
        self.connection.executed.append(sql.strip())
        self.rows = []

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, applied: dict[str, str] | None = None):
        self.applied = dict(applied or {})
        self.executed: list[str] = []
        self.ledger_created = False
        self.locked = False

    def cursor(self):
        return _FakeCursor(self)

    def transaction(self):
        return _FakeTransaction(self)


class MigrationDiscoveryAndPlanningTests(unittest.TestCase):
    def test_discovery_is_sorted_and_checksummed(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "002_second.sql").write_text("SELECT 2;\n", encoding="utf-8")
            (directory / "001_first.sql").write_text("SELECT 1;\n", encoding="utf-8")
            migrations = discover_migrations(directory)
            self.assertEqual([item.version for item in migrations], ["001_first.sql", "002_second.sql"])
            self.assertEqual(
                migrations[0].checksum,
                hashlib.sha256(b"SELECT 1;\n").hexdigest(),
            )

    def test_discovery_rejects_bad_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with self.assertRaises(MigrationError):
                discover_migrations(directory)
            (directory / "migration.sql").write_text("SELECT 1;\n", encoding="utf-8")
            with self.assertRaises(MigrationError):
                discover_migrations(directory)
            (directory / "migration.sql").unlink()
            (directory / "001_empty.sql").write_text("  \n", encoding="utf-8")
            with self.assertRaises(MigrationError):
                discover_migrations(directory)
            (directory / "001_empty.sql").write_text("BEGIN;\nSELECT 1;\nCOMMIT;\n", encoding="utf-8")
            with self.assertRaises(MigrationError):
                discover_migrations(directory)

    def test_plan_detects_checksum_drift_and_unknown_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "001_first.sql").write_text("SELECT 1;\n", encoding="utf-8")
            migrations = discover_migrations(directory)
            checksum = migrations[0].checksum
            plan = plan_migrations(migrations, {})
            self.assertEqual(plan.pending, migrations)
            plan = plan_migrations(migrations, {"001_first.sql": checksum})
            self.assertEqual(plan.pending, ())
            self.assertEqual(plan.already_applied, ("001_first.sql",))
            with self.assertRaises(MigrationChecksumError):
                plan_migrations(migrations, {"001_first.sql": "0" * 64})
            with self.assertRaises(UnknownMigrationError):
                plan_migrations(migrations, {"000_removed.sql": "0" * 64})


class MigrationApplyTests(unittest.TestCase):
    def test_apply_is_ordered_idempotent_and_rolls_back_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "001_first.sql").write_text("CREATE TABLE first(id int);\n", encoding="utf-8")
            (directory / "002_second.sql").write_text("CREATE TABLE second(id int);\n", encoding="utf-8")
            migrations = discover_migrations(directory)
            connection = FakeConnection()
            messages: list[str] = []
            plan = apply_migrations(connection, migrations, report=messages.append)
            self.assertEqual(len(plan.pending), 2)
            self.assertEqual(connection.executed, ["CREATE TABLE first(id int);", "CREATE TABLE second(id int);"])
            self.assertEqual(
                connection.applied,
                {item.version: item.checksum for item in migrations},
            )
            self.assertTrue(connection.locked is False)
            self.assertTrue(connection.ledger_created)
            self.assertEqual(
                messages,
                ["applying 001_first.sql", "applying 002_second.sql"],
            )

            rerun_messages: list[str] = []
            rerun = apply_migrations(connection, migrations, report=rerun_messages.append)
            self.assertEqual(rerun.pending, ())
            self.assertEqual(len(rerun.already_applied), 2)
            self.assertEqual(len(connection.executed), 2)
            self.assertEqual(rerun_messages, [])

            (directory / "002_second.sql").write_text("CREATE TABLE changed(id int);\n", encoding="utf-8")
            changed = discover_migrations(directory)
            with self.assertRaises(MigrationChecksumError):
                apply_migrations(connection, changed)
            self.assertEqual(len(connection.executed), 2)

            (directory / "002_second.sql").write_text("CREATE TABLE second(id int);\n", encoding="utf-8")
            (directory / "003_third.sql").write_text("RAISE_ERROR\n", encoding="utf-8")
            failing = discover_migrations(directory)
            with self.assertRaises(FakeDatabaseError):
                apply_migrations(connection, failing)
            self.assertNotIn("003_third.sql", connection.applied)
            self.assertFalse(connection.locked)
            self.assertEqual(len(connection.executed), 2)

            (directory / "003_third.sql").write_text("CREATE TABLE third(id int);\n", encoding="utf-8")
            retry = discover_migrations(directory)
            plan = apply_migrations(connection, retry)
            self.assertEqual([item.version for item in plan.pending], ["003_third.sql"])
            self.assertIn("003_third.sql", connection.applied)
            self.assertEqual(connection.executed[-1], "CREATE TABLE third(id int);")


class MigrationCliTests(unittest.TestCase):
    def run_cli(self, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
        merged = {key: value for key, value in os.environ.items() if key != "AEROFORGE_STORAGE_URL"}
        merged.update(env)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            env=merged,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_requires_postgres_dsn_and_never_prints_it(self):
        missing = self.run_cli({})
        self.assertEqual(missing.returncode, 2)
        self.assertIn("AEROFORGE_STORAGE_URL", missing.stderr)

        secret = "sqlite:///super-secret-token"
        invalid = self.run_cli({"AEROFORGE_STORAGE_URL": secret})
        self.assertEqual(invalid.returncode, 2)
        self.assertNotIn("super-secret-token", invalid.stdout + invalid.stderr)

    def test_connection_failure_redacts_credentials(self):
        dsn = "postgresql://user:super-secret-password@127.0.0.1:1/aeroforge"
        result = self.run_cli({"AEROFORGE_STORAGE_URL": dsn})
        self.assertEqual(result.returncode, 1)
        self.assertIn("migration failed", result.stderr)
        self.assertNotIn("super-secret-password", result.stdout + result.stderr)
        self.assertNotIn(dsn, result.stdout + result.stderr)

    def test_invalid_migrations_directory_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.run_cli(
                {"AEROFORGE_STORAGE_URL": "postgresql://user:pass@127.0.0.1:1/aeroforge"},
                "--migrations-dir",
                tmp,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("no .sql migrations were found", result.stderr)


if __name__ == "__main__":
    unittest.main()
