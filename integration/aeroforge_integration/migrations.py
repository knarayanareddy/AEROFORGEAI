"""Reviewed PostgreSQL migration runner for the production deployment.

The runtime image does not run migrations implicitly at API or worker startup.
Operators run ``scripts/run-production-migrations.py`` as a one-shot migration
Job before enabling the API and worker. Each migration runs in its own
transaction and is recorded with its SHA-256 checksum so an edited historical
migration fails closed instead of silently drifting from the deployed schema.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Any, Callable

MIGRATION_FILE_PATTERN = re.compile(r"^[0-9]{3,}_[A-Za-z0-9][A-Za-z0-9._-]*\.sql$")
TRANSACTION_CONTROL_PATTERN = re.compile(r"(?im)^\s*(?:begin|commit)\s*;")
# Fixed signed 64-bit key for the session-level advisory lock. Every runner
# waits for this lock so two migration Jobs cannot apply migrations at once.
MIGRATION_LOCK_ID = 0x4145524F464F5247
LEDGER_TABLE = "schema_migrations"


class MigrationError(RuntimeError):
    """Base error for migration discovery, planning, or execution failures."""


class MigrationChecksumError(MigrationError):
    """An already applied migration file has changed since it was applied."""


class UnknownMigrationError(MigrationError):
    """The database records an applied migration that is absent locally."""


@dataclass(frozen=True)
class Migration:
    version: str
    path: Path
    sql: str
    checksum: str


@dataclass(frozen=True)
class MigrationPlan:
    pending: tuple[Migration, ...]
    already_applied: tuple[str, ...]


def discover_migrations(directory: Path) -> tuple[Migration, ...]:
    """Read and checksum all numeric-prefixed SQL migrations in sorted order."""
    directory = Path(directory)
    if not directory.is_dir():
        raise MigrationError("migrations directory does not exist")
    candidates = sorted(
        (path for path in directory.iterdir() if path.is_file() and path.suffix == ".sql"),
        key=lambda path: path.name,
    )
    if not candidates:
        raise MigrationError("no .sql migrations were found")
    migrations: list[Migration] = []
    for path in candidates:
        if not MIGRATION_FILE_PATTERN.fullmatch(path.name):
            raise MigrationError(
                f"migration filename must start with an ordered numeric prefix: {path.name}"
            )
        raw = path.read_bytes()
        if not raw.strip():
            raise MigrationError(f"migration file is empty: {path.name}")
        try:
            sql = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MigrationError(f"migration file is not UTF-8: {path.name}") from exc
        if TRANSACTION_CONTROL_PATTERN.search(sql):
            raise MigrationError(
                f"migration must not contain BEGIN/COMMIT transaction control: {path.name}"
            )
        migrations.append(
            Migration(
                version=path.name,
                path=path,
                sql=sql,
                checksum=hashlib.sha256(raw).hexdigest(),
            )
        )
    return tuple(migrations)


def plan_migrations(
    migrations: tuple[Migration, ...],
    applied: dict[str, str],
) -> MigrationPlan:
    """Compare local migrations with the ledger, failing closed on drift."""
    known = {migration.version: migration for migration in migrations}
    unknown = sorted(version for version in applied if version not in known)
    if unknown:
        raise UnknownMigrationError(
            "database has applied migrations that are missing from the migrations directory: "
            + ", ".join(unknown)
        )
    already: list[str] = []
    pending: list[Migration] = []
    for migration in migrations:
        recorded = applied.get(migration.version)
        if recorded is None:
            pending.append(migration)
            continue
        if recorded != migration.checksum:
            raise MigrationChecksumError(
                f"applied migration checksum changed: {migration.version}"
            )
        already.append(migration.version)
    return MigrationPlan(pending=tuple(pending), already_applied=tuple(already))


def ensure_ledger(conn: Any) -> None:
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {LEDGER_TABLE} (
                  version text PRIMARY KEY,
                  checksum text NOT NULL,
                  applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )


def applied_checksums(conn: Any) -> dict[str, str]:
    with conn.cursor() as cur:
        cur.execute(f"SELECT version, checksum FROM {LEDGER_TABLE} ORDER BY version")
        rows = cur.fetchall() or []
    result: dict[str, str] = {}
    for row in rows:
        if isinstance(row, dict):
            version, checksum = row["version"], row["checksum"]
        else:
            version, checksum = row[0], row[1]
        if not isinstance(version, str) or not isinstance(checksum, str):
            raise MigrationError("schema_migrations contains a malformed row")
        result[version] = checksum
    return result


def apply_migrations(
    conn: Any,
    migrations: tuple[Migration, ...],
    *,
    report: Callable[[str], None] | None = None,
) -> MigrationPlan:
    """Apply pending migrations in order and return the original plan.

    The caller supplies a connection. The production CLI uses autocommit mode so
    the session advisory lock is not tied to one migration transaction.
    """
    notify = report or (lambda _message: None)
    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_ID,))
    try:
        ensure_ledger(conn)
        plan = plan_migrations(migrations, applied_checksums(conn))
        for migration in plan.pending:
            notify(f"applying {migration.version}")
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(migration.sql)
                    cur.execute(
                        f"INSERT INTO {LEDGER_TABLE}(version, checksum) VALUES (%s, %s)",
                        (migration.version, migration.checksum),
                    )
        return plan
    finally:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_ID,))
        except Exception:  # noqa: BLE001 - closing the connection also releases the lock
            pass
