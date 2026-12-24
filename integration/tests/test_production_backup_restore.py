"""Tests for the PostgreSQL backup/restore verification drill script.

The tests use deterministic command shims in a temporary PATH so they run
without a PostgreSQL server. They verify connection settings are passed through
libpq environment variables, DSNs/passwords never appear in arguments or output,
unsafe targets are refused, temporary files are cleaned, and verification fails
closed on bad ledgers or schemas.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "verify-production-backup-restore.sh"
MIGRATIONS = ROOT / "integration" / "migrations"

SOURCE_PASSWORD = "S3cr@t-SRC"
TARGET_PASSWORD = "TGT-secret-p4ss"
SOURCE_DSN = (
    "postgresql://src_user:S3cr%40t-SRC@source.db.test:5432/aeroforge_source"
    "?sslmode=require&connect_timeout=5"
)
TARGET_DSN = (
    "postgresql://tgt_user:TGT-secret-p4ss@target.db.test:5433/aeroforge_scratch"
    "?sslmode=require"
)
SECRETS = (
    SOURCE_DSN,
    TARGET_DSN,
    SOURCE_PASSWORD,
    TARGET_PASSWORD,
    "S3cr%40t-SRC",
)

EXPECTED_COLUMNS = sorted(
    {
        "schema_migrations.version",
        "schema_migrations.checksum",
        "schema_migrations.applied_at",
        "tenants.id",
        "tenants.external_subject",
        "tenants.name",
        "tenants.created_at",
        "users.id",
        "users.tenant_id",
        "users.subject",
        "users.email",
        "users.roles",
        "users.created_at",
        "projects.id",
        "projects.tenant_id",
        "projects.name",
        "projects.created_by",
        "projects.created_at",
        "project_members.tenant_id",
        "project_members.project_id",
        "project_members.user_id",
        "project_members.role",
        "jobs.id",
        "jobs.tenant_id",
        "jobs.project_id",
        "jobs.submitted_by",
        "jobs.engine",
        "jobs.request_json",
        "jobs.status",
        "jobs.cancel_requested",
        "jobs.attempt",
        "jobs.worker_id",
        "jobs.error_code",
        "jobs.error_detail",
        "jobs.created_at",
        "jobs.started_at",
        "jobs.finished_at",
        "jobs.heartbeat_at",
        "jobs.updated_at",
        "jobs.max_attempts",
        "job_events.job_id",
        "job_events.sequence",
        "job_events.event",
        "job_events.payload",
        "job_events.created_at",
        "idempotency_keys.tenant_id",
        "idempotency_keys.key_sha256",
        "idempotency_keys.request_sha256",
        "idempotency_keys.job_id",
        "idempotency_keys.response_json",
        "idempotency_keys.created_at",
        "artifacts.id",
        "artifacts.tenant_id",
        "artifacts.project_id",
        "artifacts.job_id",
        "artifacts.object_key",
        "artifacts.sha256",
        "artifacts.bytes",
        "artifacts.media_type",
        "artifacts.manifest_json",
        "artifacts.created_at",
        "artifacts.expires_at",
        "artifacts.name",
        "audit_events.tenant_id",
        "audit_events.sequence",
        "audit_events.actor_subject",
        "audit_events.action",
        "audit_events.outcome",
        "audit_events.subject",
        "audit_events.detail",
        "audit_events.created_at",
    }
)

DEFAULT_COUNTS = {
    "artifacts": 4,
    "audit_events": 12,
    "idempotency_keys": 2,
    "job_events": 7,
    "jobs": 3,
    "project_members": 2,
    "projects": 1,
    "tenants": 1,
    "users": 2,
}

SHIM_SOURCE = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import stat
import sys

PROGRAM = Path(sys.argv[0]).name
ARGS = sys.argv[1:]
CONFIG = json.loads(Path(os.environ["SHIM_CONFIG"]).read_text(encoding="utf-8"))
STATE_FILE = Path(os.environ["SHIM_STATE_FILE"])
SECRETS = tuple(CONFIG.get("secrets", ()))
LEAK_TEXT = CONFIG.get("leak_text", "leaked-secret")

def record(extra):
    entry = {
        "program": PROGRAM,
        "argv": ARGS,
        "secrets_in_argv": [secret for secret in SECRETS if any(secret in arg for arg in ARGS)],
        "env": {
            key: os.environ.get(key)
            for key in ("PGHOST", "PGPORT", "PGUSER", "PGDATABASE", "PGSSLMODE", "PGCONNECT_TIMEOUT")
        },
        "password_present": bool(os.environ.get("PGPASSWORD")),
        "password_matches_source": os.environ.get("PGPASSWORD") == CONFIG.get("expected_source_password"),
        "password_matches_target": os.environ.get("PGPASSWORD") == CONFIG.get("expected_target_password"),
    }
    entry.update(extra)
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with STATE_FILE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")

def leak_failure(label):
    sys.stderr.write(f"{label}: {LEAK_TEXT}\n")
    raise SystemExit(1)

if PROGRAM == "pg_dump":
    if CONFIG.get("dump_fail"):
        leak_failure("fake pg_dump failure")
    backup_path = None
    for index, arg in enumerate(ARGS):
        if arg.startswith("--file="):
            backup_path = Path(arg.split("=", 1)[1])
        elif arg == "--file" and index + 1 < len(ARGS):
            backup_path = Path(ARGS[index + 1])
    if backup_path is None:
        leak_failure("fake pg_dump missing output path")
    current_umask = os.umask(0)
    os.umask(current_umask)
    if CONFIG.get("dump_empty"):
        backup_path.write_bytes(b"")
    else:
        backup_path.write_bytes(b"FAKE-CUSTOM-FORMAT-DUMP")
    record(
        {
            "umask": format(current_umask, "03o"),
            "backup_path": str(backup_path),
            "backup_mode": format(stat.S_IMODE(backup_path.stat().st_mode), "03o"),
            "backup_parent_mode": format(stat.S_IMODE(backup_path.parent.stat().st_mode), "03o"),
        }
    )
    raise SystemExit(0)

if PROGRAM == "pg_restore":
    backup_path = Path(ARGS[-1])
    exists = backup_path.is_file()
    mode = format(stat.S_IMODE(backup_path.stat().st_mode), "03o") if exists else None
    record({"backup_exists": exists, "backup_mode": mode})
    if CONFIG.get("restore_fail"):
        leak_failure("fake pg_restore failure")
    if not exists:
        leak_failure("fake pg_restore missing backup")
    sys.stdout.write("-- fake restore sql\n")
    raise SystemExit(0)

if PROGRAM == "psql":
    query_mode = "-A" in ARGS
    if not query_mode:
        _ = sys.stdin.read()
        record({"mode": "restore"})
        if CONFIG.get("psql_restore_fail"):
            leak_failure("fake psql restore failure")
        raise SystemExit(0)
    sql = sys.stdin.read()
    if "information_schema.tables" in sql:
        record({"mode": "query", "query": "target_tables"})
        sys.stdout.write(str(CONFIG.get("target_table_count", 0)) + "\n")
        raise SystemExit(0)
    if "information_schema.columns" in sql:
        record({"mode": "query", "query": "columns"})
        sys.stdout.write("\n".join(CONFIG.get("columns", [])) + "\n")
        raise SystemExit(0)
    if "schema_migrations" in sql:
        record({"mode": "query", "query": "migrations"})
        sys.stdout.write("\n".join(CONFIG.get("migrations", [])) + "\n")
        raise SystemExit(0)
    if "UNION ALL" in sql:
        record({"mode": "query", "query": "counts"})
        counts = CONFIG.get("counts", {})
        sys.stdout.write("\n".join(f"{name}|{value}" for name, value in sorted(counts.items())) + "\n")
        raise SystemExit(0)
    leak_failure("fake psql unexpected query")

leak_failure("fake shim unknown program")
'''


def local_migration_rows() -> list[str]:
    rows = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.is_file():
            rows.append(f"{path.name}|{sha256(path.read_bytes()).hexdigest()}")
    return rows


@dataclass
class RunResult:
    completed: subprocess.CompletedProcess[str]
    calls: list[dict[str, object]]
    tmpdir: Path


class BackupRestoreScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fake_bin = self.root / "bin"
        self.fake_bin.mkdir()
        shim = self.fake_bin / "shim.py"
        shim.write_text(SHIM_SOURCE, encoding="utf-8")
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        for program in ("pg_dump", "pg_restore", "psql"):
            (self.fake_bin / program).symlink_to(shim)
        self.counter = 0

    def base_config(self) -> dict[str, object]:
        return {
            "target_table_count": 0,
            "migrations": local_migration_rows(),
            "columns": EXPECTED_COLUMNS,
            "counts": DEFAULT_COUNTS,
            "expected_source_password": SOURCE_PASSWORD,
            "expected_target_password": TARGET_PASSWORD,
            "secrets": list(SECRETS),
            "leak_text": "debug " + " ".join(SECRETS),
        }

    def run_script(
        self,
        *args: str,
        config: dict[str, object] | None = None,
        env_overrides: dict[str, str | None] | None = None,
    ) -> RunResult:
        self.counter += 1
        tmpdir = self.root / f"tmp-{self.counter}"
        tmpdir.mkdir()
        state_file = self.root / f"state-{self.counter}.jsonl"
        config_file = self.root / f"config-{self.counter}.json"
        merged = self.base_config()
        if config:
            merged.update(config)
        config_file.write_text(json.dumps(merged), encoding="utf-8")

        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("PG", "AEROFORGE_BACKUP_", "SHIM_"))
        }
        env.update(
            {
                "PATH": f"{self.fake_bin}:{os.environ.get('PATH', '')}",
                "TMPDIR": str(tmpdir),
                "SHIM_STATE_FILE": str(state_file),
                "SHIM_CONFIG": str(config_file),
                "AEROFORGE_BACKUP_SOURCE_DSN": SOURCE_DSN,
                "AEROFORGE_BACKUP_TARGET_DSN": TARGET_DSN,
            }
        )
        for key, value in (env_overrides or {}).items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value

        completed = subprocess.run(
            ["bash", str(SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        calls = []
        if state_file.is_file():
            calls = [
                json.loads(line)
                for line in state_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        return RunResult(completed, calls, tmpdir)

    def assert_no_secrets(self, completed: subprocess.CompletedProcess[str]) -> None:
        combined = completed.stdout + "\n" + completed.stderr
        for secret in SECRETS:
            self.assertNotIn(secret, combined)
        self.assertNotIn("postgresql://", combined)

    def assert_tmp_cleaned(self, result: RunResult) -> None:
        self.assertEqual(list(result.tmpdir.iterdir()), [], "script left temporary files behind")

    def test_script_is_valid_bash(self) -> None:
        completed = subprocess.run(
            ["bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_success_uses_safe_env_credentials_and_cleans_up(self) -> None:
        result = self.run_script()
        self.assertEqual(result.completed.returncode, 0, result.completed.stderr)
        self.assertIn("verify-production-backup-restore: PASS", result.completed.stdout)
        self.assertIn("migrations: 4 matched local migration files", result.completed.stdout)
        self.assertIn("structure: 10 key tables and 71 expected columns verified", result.completed.stdout)
        self.assertIn("tenants=1", result.completed.stdout)
        self.assert_no_secrets(result.completed)
        self.assert_tmp_cleaned(result)

        dumps = [call for call in result.calls if call["program"] == "pg_dump"]
        restores = [call for call in result.calls if call["program"] == "pg_restore"]
        psql_queries = [
            call for call in result.calls
            if call["program"] == "psql" and call.get("mode") == "query"
        ]
        psql_restores = [
            call for call in result.calls
            if call["program"] == "psql" and call.get("mode") == "restore"
        ]
        self.assertEqual(len(dumps), 1)
        self.assertEqual(len(restores), 1)
        self.assertEqual(len(psql_restores), 1)
        self.assertEqual(
            sorted(call["query"] for call in psql_queries),
            ["columns", "counts", "migrations", "target_tables"],
        )

        dump = dumps[0]
        self.assertEqual(dump["secrets_in_argv"], [])
        self.assertEqual(
            dump["env"],
            {
                "PGHOST": "source.db.test",
                "PGPORT": "5432",
                "PGUSER": "src_user",
                "PGDATABASE": "aeroforge_source",
                "PGSSLMODE": "require",
                "PGCONNECT_TIMEOUT": "5",
            },
        )
        self.assertTrue(dump["password_present"])
        self.assertTrue(dump["password_matches_source"])
        self.assertEqual(dump["umask"], "077")
        self.assertEqual(dump["backup_mode"], "600")
        self.assertEqual(dump["backup_parent_mode"], "700")
        self.assertFalse(Path(str(dump["backup_path"])).exists())

        restore = restores[0]
        self.assertEqual(restore["secrets_in_argv"], [])
        self.assertTrue(restore["backup_exists"])
        self.assertEqual(restore["backup_mode"], "600")
        self.assertIn("--clean", restore["argv"])
        self.assertIn("--if-exists", restore["argv"])

        psql_restore = psql_restores[0]
        self.assertEqual(psql_restore["secrets_in_argv"], [])
        self.assertEqual(
            psql_restore["env"],
            {
                "PGHOST": "target.db.test",
                "PGPORT": "5433",
                "PGUSER": "tgt_user",
                "PGDATABASE": "aeroforge_scratch",
                "PGSSLMODE": "require",
                "PGCONNECT_TIMEOUT": None,
            },
        )
        self.assertTrue(psql_restore["password_matches_target"])
        for query_call in psql_queries:
            self.assertEqual(query_call["secrets_in_argv"], [])
            self.assertEqual(query_call["env"]["PGHOST"], "target.db.test")
            self.assertTrue(query_call["password_matches_target"])

    def test_dsn_as_cli_argument_is_rejected_without_echoing_it(self) -> None:
        result = self.run_script(SOURCE_DSN)
        self.assertEqual(result.completed.returncode, 2)
        self.assertIn("pass connection strings only through", result.completed.stderr)
        self.assert_no_secrets(result.completed)
        self.assertEqual(result.calls, [])
        self.assert_tmp_cleaned(result)

    def test_missing_dsn_env_fails_closed(self) -> None:
        result = self.run_script(env_overrides={"AEROFORGE_BACKUP_SOURCE_DSN": None})
        self.assertEqual(result.completed.returncode, 2)
        self.assertIn("AEROFORGE_BACKUP_SOURCE_DSN", result.completed.stderr)
        self.assert_no_secrets(result.completed)
        self.assertEqual(result.calls, [])

    def test_identical_or_equivalent_source_and_target_are_refused(self) -> None:
        cases = (
            ("identical", SOURCE_DSN),
            (
                "same database, different user and query order",
                "postgresql://other_user:Other-Pass@SOURCE.DB.TEST:5432/aeroforge_source"
                "?connect_timeout=5&sslmode=require",
            ),
        )
        for label, target in cases:
            with self.subTest(label=label):
                result = self.run_script(
                    env_overrides={"AEROFORGE_BACKUP_TARGET_DSN": target}
                )
                self.assertEqual(result.completed.returncode, 2)
                self.assertIn("same database", result.completed.stderr)
                self.assertNotIn("Other-Pass", result.completed.stderr)
                self.assertEqual(result.calls, [])
                self.assert_tmp_cleaned(result)

    def test_non_empty_target_is_refused_without_listing_secrets(self) -> None:
        result = self.run_script(config={"target_table_count": 3})
        self.assertEqual(result.completed.returncode, 2)
        self.assertIn("target database is not empty", result.completed.stderr)
        self.assertIn("3 existing base table", result.completed.stderr)
        self.assert_no_secrets(result.completed)
        self.assertEqual(
            [call["program"] for call in result.calls],
            ["psql"],
        )
        self.assertEqual(result.calls[0]["query"], "target_tables")
        self.assert_tmp_cleaned(result)

    def test_allow_overwrite_permits_non_empty_target(self) -> None:
        result = self.run_script("--allow-overwrite", config={"target_table_count": 3})
        self.assertEqual(result.completed.returncode, 0, result.completed.stderr)
        self.assertIn("verify-production-backup-restore: PASS", result.completed.stdout)
        restore = next(call for call in result.calls if call["program"] == "pg_restore")
        self.assertIn("--clean", restore["argv"])
        self.assertIn("--if-exists", restore["argv"])
        self.assert_no_secrets(result.completed)
        self.assert_tmp_cleaned(result)

    def test_failed_restore_redacts_output_and_cleans_up(self) -> None:
        for flag in ("restore_fail", "psql_restore_fail"):
            with self.subTest(flag=flag):
                result = self.run_script(config={flag: True})
                self.assertEqual(result.completed.returncode, 1)
                self.assertIn("FAIL", result.completed.stderr)
                self.assertIn("<redacted>", result.completed.stderr)
                self.assert_no_secrets(result.completed)
                dumps = [call for call in result.calls if call["program"] == "pg_dump"]
                self.assertEqual(len(dumps), 1)
                self.assertFalse(Path(str(dumps[0]["backup_path"])).exists())
                self.assert_tmp_cleaned(result)

    def test_dump_failure_redacts_output_and_cleans_up(self) -> None:
        result = self.run_script(config={"dump_fail": True})
        self.assertEqual(result.completed.returncode, 1)
        self.assertIn("pg_dump failed", result.completed.stderr)
        self.assertIn("<redacted>", result.completed.stderr)
        self.assert_no_secrets(result.completed)
        self.assert_tmp_cleaned(result)

    def test_empty_dump_fails_closed_and_cleans_up(self) -> None:
        result = self.run_script(config={"dump_empty": True})
        self.assertEqual(result.completed.returncode, 1)
        self.assertIn("non-empty backup file", result.completed.stderr)
        self.assert_no_secrets(result.completed)
        dumps = [call for call in result.calls if call["program"] == "pg_dump"]
        self.assertEqual(len(dumps), 1)
        self.assertFalse(Path(str(dumps[0]["backup_path"])).exists())
        self.assert_tmp_cleaned(result)

    def test_migration_ledger_mismatch_fails_closed(self) -> None:
        migrations = local_migration_rows()
        cases = (
            ("missing", migrations[:-1]),
            ("extra", [*migrations, "999_future.sql|" + "0" * 64]),
            ("checksum", [*migrations[:-1], migrations[-1].split("|", 1)[0] + "|" + "f" * 64]),
            ("malformed", ["not-a-ledger-row"]),
        )
        for label, rows in cases:
            with self.subTest(label=label):
                result = self.run_script(config={"migrations": rows})
                self.assertEqual(result.completed.returncode, 1)
                self.assertIn("migration ledger verification failed", result.completed.stderr)
                self.assert_no_secrets(result.completed)
                self.assert_tmp_cleaned(result)

    def test_missing_schema_column_fails_closed(self) -> None:
        result = self.run_script(
            config={"columns": [col for col in EXPECTED_COLUMNS if col != "artifacts.name"]}
        )
        self.assertEqual(result.completed.returncode, 1)
        self.assertIn("schema structure verification failed", result.completed.stderr)
        self.assertIn("artifacts.name", result.completed.stderr)
        self.assert_no_secrets(result.completed)
        self.assert_tmp_cleaned(result)

    def test_malformed_row_counts_fail_closed(self) -> None:
        counts = dict(DEFAULT_COUNTS)
        counts["jobs"] = "not-a-number"
        result = self.run_script(config={"counts": counts})
        self.assertEqual(result.completed.returncode, 1)
        self.assertIn("row-count verification failed", result.completed.stderr)
        self.assert_no_secrets(result.completed)
        self.assert_tmp_cleaned(result)

    def test_dry_run_validates_target_without_dump_or_restore(self) -> None:
        result = self.run_script("--dry-run")
        self.assertEqual(result.completed.returncode, 0, result.completed.stderr)
        self.assertIn("DRY RUN PASS", result.completed.stdout)
        self.assertIn("no backup or restore was run", result.completed.stdout)
        self.assertEqual(
            [(call["program"], call.get("query")) for call in result.calls],
            [("psql", "target_tables")],
        )
        self.assert_no_secrets(result.completed)
        self.assert_tmp_cleaned(result)

    def test_dry_run_still_refuses_non_empty_target(self) -> None:
        result = self.run_script("--dry-run", config={"target_table_count": 1})
        self.assertEqual(result.completed.returncode, 2)
        self.assertIn("target database is not empty", result.completed.stderr)
        self.assertEqual([call["program"] for call in result.calls], ["psql"])
        self.assert_tmp_cleaned(result)

    def test_invalid_dsn_fails_without_echoing_it(self) -> None:
        invalid = "postgresql://user:TopSecretPass@host:5432/db?unsupported=1"
        result = self.run_script(
            env_overrides={"AEROFORGE_BACKUP_SOURCE_DSN": invalid}
        )
        self.assertEqual(result.completed.returncode, 2)
        self.assertIn("invalid source DSN", result.completed.stderr)
        self.assertNotIn("TopSecretPass", result.completed.stdout + result.completed.stderr)
        self.assertNotIn(invalid, result.completed.stdout + result.completed.stderr)
        self.assertEqual(result.calls, [])
        self.assert_tmp_cleaned(result)

    def test_help_has_no_required_arguments(self) -> None:
        result = self.run_script("--help")
        self.assertEqual(result.completed.returncode, 0, result.completed.stderr)
        self.assertIn("Usage:", result.completed.stdout)
        self.assertIn("AEROFORGE_BACKUP_SOURCE_DSN", result.completed.stdout)
        self.assertEqual(result.calls, [])


if __name__ == "__main__":
    unittest.main()
