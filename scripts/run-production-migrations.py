#!/usr/bin/env python3
"""Apply reviewed AeroForge PostgreSQL migrations and verify their checksums.

Usage:
  AEROFORGE_STORAGE_URL=postgresql://... python scripts/run-production-migrations.py

The script reads the same environment variable as the production API and
worker (``AEROFORGE_STORAGE_URL``). It does not run migrations automatically at
service startup, and it never prints the DSN or credentials.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
for candidate in (ROOT, ROOT / "integration"):
    value = str(candidate)
    if value not in sys.path:
        sys.path.insert(0, value)

from aeroforge_integration.migrations import (  # noqa: E402
    MigrationError,
    apply_migrations,
    discover_migrations,
)

ENV_NAME = "AEROFORGE_STORAGE_URL"


def _redact(message: str, dsn: str) -> str:
    redacted = message.replace(dsn, "<redacted-dsn>") if dsn else message
    try:
        password = urlsplit(dsn).password
    except ValueError:
        password = None
    if password:
        redacted = redacted.replace(password, "<redacted>")
    return redacted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply AeroForge PostgreSQL migrations recorded in schema_migrations.",
    )
    parser.add_argument(
        "--migrations-dir",
        default=str(ROOT / "integration" / "migrations"),
        help="Directory containing ordered *.sql migrations.",
    )
    args = parser.parse_args(argv)

    dsn = os.getenv(ENV_NAME, "").strip()
    if not dsn:
        print(f"migration failed: {ENV_NAME} is required", file=sys.stderr)
        return 2
    if not dsn.startswith(("postgres://", "postgresql://")):
        print(
            f"migration failed: {ENV_NAME} must be a PostgreSQL DSN",
            file=sys.stderr,
        )
        return 2

    try:
        migrations = discover_migrations(Path(args.migrations_dir))
    except MigrationError as exc:
        print(f"migration failed: {exc}", file=sys.stderr)
        return 1

    try:
        import psycopg
    except ImportError:
        print("migration failed: psycopg is required", file=sys.stderr)
        return 2

    try:
        with psycopg.connect(dsn, autocommit=True, connect_timeout=10) as conn:
            plan = apply_migrations(conn, migrations, report=print)
    except MigrationError as exc:
        print(f"migration failed: {_redact(str(exc), dsn)}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI boundary must not print credentials
        print(
            f"migration failed: {type(exc).__name__}: {_redact(str(exc), dsn)}",
            file=sys.stderr,
        )
        return 1

    print(
        f"migrations complete: {len(plan.pending)} applied, "
        f"{len(plan.already_applied)} already up to date"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
