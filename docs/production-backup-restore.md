# Production backup and restore drill

Date: 2026-12-24

`scripts/verify-production-backup-restore.sh` proves that the AeroForge
PostgreSQL data can be dumped and restored into a disposable scratch database,
and that the restored schema and key rows are readable. It is a verification
drill, not a replacement for the operator's normal backup schedule.

## Safety rules

- Pass connection strings only through environment variables:
  - `AEROFORGE_BACKUP_SOURCE_DSN`: the database to back up.
  - `AEROFORGE_BACKUP_TARGET_DSN`: an empty, disposable scratch database.
- Never pass a DSN or password as a command-line argument. The script rejects
  extra arguments without echoing them.
- The source and target must resolve to different databases. The script compares
  host, host address, port, and database name after parsing both URIs. The same
  database with a different user name or query order is still refused.
- The target must have zero base tables unless `--allow-overwrite` is supplied.
  The target is always a scratch database. Do not point the target at
  production.
- The temporary work directory is created with `umask 077` and mode `700`. The
  custom-format dump is owner-only. The script removes the temporary directory
  on success, failure, interrupt, or termination.
- The script never prints DSNs or passwords. Child tools receive libpq settings
  through environment variables, not connection-string arguments. Tool error
  output is redacted before it is printed.
- The script does not replace backups, WAL archiving, point-in-time recovery,
  encryption, off-site retention, or access controls. Use the platform backup
  controls for those.

## Usage

Requirements: `bash`, `python3`, `pg_dump`, `pg_restore`, and `psql` from a
PostgreSQL client release that can read the server. The local checkout must
match the source release so its `integration/migrations/*.sql` checksums match
the restored `schema_migrations` ledger.

```sh
export AEROFORGE_BACKUP_SOURCE_DSN='postgresql://backup_reader:...@db.example:5432/aeroforge?sslmode=require'
export AEROFORGE_BACKUP_TARGET_DSN='postgresql://restore_operator:...@scratch.example:5432/aeroforge_restore?sslmode=require'

# Check configuration and target emptiness only. No backup or restore runs.
scripts/verify-production-backup-restore.sh --dry-run

# Run the full dump, restore, and verification drill.
scripts/verify-production-backup-restore.sh

# For a known disposable scratch database that already has objects.
scripts/verify-production-backup-restore.sh --allow-overwrite
```

Optional `AEROFORGE_BACKUP_MIGRATIONS_DIR` overrides the local migration
directory (default: `integration/migrations`).

Supported DSN forms are `postgres://` and `postgresql://` URIs with a host (or
`hostaddr`) and database name. Common libpq query options are accepted, including
`sslmode`, `sslrootcert`, `sslcert`, `sslkey`, `connect_timeout`,
`application_name`, `options`, `channel_binding`, `gssencmode`, and
`target_session_attrs`. Unsupported or duplicate query keys fail closed.

Exit status:

| Code | Meaning |
| --- | --- |
| `0` | Backup, restore, and verification passed, or dry-run plan passed. |
| `1` | `pg_dump`, restore, or a restored-data verification check failed. |
| `2` | Missing/invalid input, same source and target, or non-empty target without `--allow-overwrite`. |

## What the script checks

1. `pg_dump --format=custom --no-owner --no-privileges --no-password` writes the
   source database into the private temporary directory.
2. The backup exists, is non-empty, and has no group/other permissions.
3. `pg_restore --clean --if-exists --no-owner --no-privileges --file=-`
   streams SQL into `psql` with `ON_ERROR_STOP=1`. Any restore error fails the
   drill.
4. The restored `schema_migrations` rows have the same versions and SHA-256
   checksums as the local `integration/migrations/*.sql` files. Missing, extra,
   duplicate, malformed, or changed rows fail closed.
5. Required columns exist for `schema_migrations`, `tenants`, `users`,
   `projects`, `project_members`, `jobs`, `job_events`, `idempotency_keys`,
   `artifacts`, and `audit_events`. This covers the columns added by migrations
   `002`, `003`, and `004`.
6. Row-count queries run on all nine key tables and must return one non-negative
   integer for each expected table. The summary prints each table count so the
   operator can compare it with the source in the same maintenance window.

The script prints a short PASS summary, backup size, and row counts. It does not
print the backup path, DSNs, or passwords.

## What the automated tests prove

`integration/tests/test_production_backup_restore.py` uses deterministic
`pg_dump`, `pg_restore`, and `psql` shims in a temporary `PATH`. The tests show:

- the success path uses source settings for `pg_dump` and target settings for
  restore and verification, with passwords in environment variables only;
- DSNs, encoded passwords, and decoded passwords do not appear in child
  arguments or script output, including when a tool emits them in error text;
- DSNs passed as arguments, missing environment variables, identical or
  equivalent source/target databases, and non-empty targets without
  `--allow-overwrite` are refused before backup;
- `--allow-overwrite` restores with `--clean --if-exists`;
- dump failure, empty dumps, restore failure, bad migration ledgers, missing
  columns, and malformed row counts fail closed;
- temporary directories and dumps are removed on success, failure, and dry-run;
- `--dry-run` validates the target without running a backup or restore;
- the script passes `bash -n`.

Run the focused tests:

```sh
source /tmp/af-verify-env.sh 2>/dev/null || true
PYTHONPATH=integration python -m unittest integration/tests/test_production_backup_restore.py -v
bash -n scripts/verify-production-backup-restore.sh
```

## What still needs a real production-like drill

The automated tests use shims because this sandbox has no production database,
cluster access, or managed backup service. Before release, an operator must run
the script against a production-like PostgreSQL server (or a restored staging
copy with real data volumes) and record:

- the run date, commit, source/target environment names, and operator;
- the PASS output with migration count and row counts;
- a comparison of restored row counts with source counts taken in the same
  maintenance window or read-only snapshot;
- confirmation that the restore used the production schema migration version,
  scratch database isolation, and approved least-privilege roles;
- a failed-restore test showing the target is disposable and temporary
  artifacts are cleaned;
- evidence that platform backups, WAL/PITR, encryption, retention, and off-site
  copies work independently of this script.

Do not mark the release checklist's backup/restore item complete from shim tests
alone.
