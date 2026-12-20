#!/usr/bin/env python3
"""Verify a local PostgreSQL logical backup by restoring into an isolated scratch database.

This is a development/CI restore smoke test. It does not configure encrypted or
off-site backups, WAL/PITR, retention, provider recovery, RTO/RPO or DR failover.
Use synthetic data only. The archive and scratch database are removed at exit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from backup_integrity import sha256_file, verify_sha256_match
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
LOCAL = ROOT / "local"
COUNT_SQL = r"""
CREATE TEMP TABLE _heapcare_restore_row_counts (
    table_schema text NOT NULL,
    table_name text NOT NULL,
    row_count bigint NOT NULL
);
DO $block$
DECLARE
    item record;
    current_count bigint;
BEGIN
    FOR item IN
        SELECT table_schema, table_name
        FROM information_schema.tables
        WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
          AND table_type = 'BASE TABLE'
        ORDER BY table_schema, table_name
    LOOP
        EXECUTE format(
            'SELECT count(*) FROM %I.%I',
            item.table_schema,
            item.table_name
        ) INTO current_count;
        INSERT INTO _heapcare_restore_row_counts
        VALUES (item.table_schema, item.table_name, current_count);
    END LOOP;
END
$block$;
SELECT COALESCE(
    jsonb_object_agg(table_schema || '.' || table_name, row_count),
    '{}'::jsonb
)
FROM _heapcare_restore_row_counts;
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create a temporary custom-format PostgreSQL backup, restore it to a scratch database and compare table row counts."
    )
    parser.add_argument(
        "--project-name",
        default="compilecare-local",
        help="Docker Compose project name (default: compilecare-local).",
    )
    parser.add_argument(
        "--env-file",
        default="local/.env",
        help="Compose environment file, relative to the repository root unless absolute.",
    )
    return parser.parse_args()


def run(
    command: list[str],
    *,
    stdout: Any = subprocess.PIPE,
    check: bool = True,
) -> subprocess.CompletedProcess:
    result = subprocess.run(
        command,
        stdout=stdout,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and result.returncode != 0:
        error = result.stderr.decode("utf-8", errors="replace")[-3000:]
        raise RuntimeError(
            f"Command failed (exit {result.returncode}): {' '.join(command[:5])}\n{error}"
        )
    return result


def main() -> int:
    args = parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", args.project_name):
        raise ValueError("Compose project name contains unsupported characters.")

    env_file = Path(args.env_file)
    if not env_file.is_absolute():
        env_file = ROOT / env_file
    env_file = env_file.resolve()
    if not env_file.is_file():
        raise FileNotFoundError(
            f"Missing {env_file}. Start the local stack and create local/.env first."
        )

    compose = [
        "docker", "compose",
        "--project-name", args.project_name,
        "--env-file", str(env_file),
        "-f", str(LOCAL / "docker-compose.yml"),
        "-f", str(LOCAL / "docker-compose.observability.yml"),
    ]

    scratch_database = f"heapcare_restore_verify_{uuid.uuid4().hex[:12]}"
    container_archive = f"/tmp/{scratch_database}.dump"
    scratch_created = False
    container_archive_copied = False

    def table_counts(database: str) -> dict[str, int]:
        command = compose + [
            "exec", "-T", "postgres",
            "sh", "-ec",
            'PGPASSWORD="$POSTGRES_PASSWORD" psql -v ON_ERROR_STOP=1 '
            '-U "$POSTGRES_USER" -d "$1" -Atqc "$2"',
            "sh", database, COUNT_SQL,
        ]
        result = run(command)
        output = result.stdout.decode("utf-8", errors="replace")
        lines = [line for line in output.splitlines() if line.strip()]
        if not lines:
            raise RuntimeError(
                f"PostgreSQL returned no table counts for database {database!r}."
            )
        parsed = json.loads(lines[-1])
        if not isinstance(parsed, dict):
            raise RuntimeError("PostgreSQL returned an unexpected table-count payload.")
        return {str(name): int(count) for name, count in parsed.items()}

    try:
        with tempfile.TemporaryDirectory(prefix="heapcare-pg-restore-") as temp_dir:
            archive_path = Path(temp_dir) / "local-postgres.dump"
            print("Creating a private, temporary custom-format logical backup...")
            with archive_path.open("wb") as archive:
                run(
                    compose + [
                        "exec", "-T", "postgres", "sh", "-ec",
                        'PGPASSWORD="$POSTGRES_PASSWORD" pg_dump --no-owner --no-acl '
                        '--format=custom --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"',
                    ],
                    stdout=archive,
                )
            if not archive_path.is_file() or archive_path.stat().st_size == 0:
                raise RuntimeError("PostgreSQL produced an empty logical backup archive.")

            digest = sha256_file(archive_path)
            print(f"Backup archive created (SHA-256: {digest}).")

            print("Copying the archive into the PostgreSQL container for validation...")
            run(compose + ["cp", str(archive_path), f"postgres:{container_archive}"])
            container_archive_copied = True

            print("Verifying the copied archive checksum inside PostgreSQL...")
            remote_digest_result = run(
                compose + [
                    "exec", "-T", "postgres", "sh", "-ec",
                    'sha256sum "$1" | awk \'{print $1}\'',
                    "sh", container_archive,
                ]
            )
            remote_digest = remote_digest_result.stdout.decode(
                "utf-8", errors="replace"
            ).strip()
            try:
                verify_sha256_match(digest, remote_digest)
            except ValueError as error:
                raise RuntimeError(
                    "Post-copy backup archive integrity check failed; restore was not attempted."
                ) from error
            print("PASS: local and PostgreSQL-container SHA-256 checksums match.")

            listed = run(
                compose + ["exec", "-T", "postgres", "pg_restore", "--list", container_archive]
            )
            if not listed.stdout.strip():
                raise RuntimeError("pg_restore returned an empty archive manifest.")

            print("Creating a unique empty scratch database...")
            run(
                compose + [
                    "exec", "-T", "postgres", "sh", "-ec",
                    'PGPASSWORD="$POSTGRES_PASSWORD" createdb --username="$POSTGRES_USER" '
                    '--template=template0 "$1"',
                    "sh", scratch_database,
                ]
            )
            scratch_created = True

            print("Restoring the logical archive into the scratch database...")
            run(
                compose + [
                    "exec", "-T", "postgres", "sh", "-ec",
                    'PGPASSWORD="$POSTGRES_PASSWORD" pg_restore --no-owner --no-acl '
                    '--exit-on-error --username="$POSTGRES_USER" --dbname="$1" "$2"',
                    "sh", scratch_database, container_archive,
                ]
            )

            print("Comparing restored table names and row counts...")
            source = table_counts("compilecare")
            restored = table_counts(scratch_database)
            if not source:
                raise AssertionError("The source database contains no application tables to verify.")
            if source != restored:
                missing = sorted(set(source) - set(restored))
                unexpected = sorted(set(restored) - set(source))
                changed = sorted(
                    name for name in set(source) & set(restored)
                    if source[name] != restored[name]
                )
                raise AssertionError(
                    "Logical restore mismatch: "
                    f"missing_tables={missing}, unexpected_tables={unexpected}, "
                    f"row_count_mismatches={changed}"
                )

            print(
                "PASS: PostgreSQL logical backup/restore verified; "
                f"{len(source)} tables have matching row counts."
            )
            print(
                "Scope: local logical restore smoke test only. It is not an encrypted/off-site "
                "backup, PITR test, provider DR drill or RTO/RPO certification."
            )
        return 0
    finally:
        if scratch_created:
            run(
                compose + [
                    "exec", "-T", "postgres", "sh", "-ec",
                    'PGPASSWORD="$POSTGRES_PASSWORD" dropdb --if-exists '
                    '--username="$POSTGRES_USER" "$1"',
                    "sh", scratch_database,
                ],
                check=False,
            )
        if container_archive_copied:
            run(
                compose + ["exec", "-T", "postgres", "rm", "-f", container_archive],
                check=False,
            )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (AssertionError, FileNotFoundError, RuntimeError, ValueError, json.JSONDecodeError) as error:
        print(f"POSTGRES RESTORE VERIFICATION FAILED: {error}", file=sys.stderr)
        raise SystemExit(1)
