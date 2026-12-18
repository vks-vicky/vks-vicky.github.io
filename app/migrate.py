"""Minimal versioned SQL migration runner.

Usage:  python -m app.migrate            # apply pending migrations
        python -m app.migrate --status   # list applied / pending, change nothing

Each file in migrations/ (NNNN_name.sql) is applied once, in order, in its own
transaction. A transaction-scoped advisory lock stops two deploys migrating at once.
A checksum is stored so an edited, already-applied migration is detected and refused.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from app.config import migrations_database_url
from app.db import connect

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
LOCK_KEY = 728_431_001  # arbitrary constant, used only by this runner


def discover() -> list[tuple[str, str, str]]:
    out = []
    for path in sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql")):
        sql = path.read_text(encoding="utf-8")
        out.append((path.stem, sql, hashlib.sha256(sql.encode()).hexdigest()))
    return out


def latest_version() -> str | None:
    found = discover()
    return found[-1][0] if found else None


def _ensure_table(conn) -> None:
    with conn.transaction():
        conn.execute(
            """CREATE TABLE IF NOT EXISTS schema_migrations (
                   version    text PRIMARY KEY,
                   checksum   text NOT NULL,
                   applied_at timestamptz NOT NULL DEFAULT now())"""
        )


def applied(conn) -> dict[str, str]:
    rows = conn.execute("SELECT version, checksum FROM schema_migrations").fetchall()
    return {v: c for v, c in rows}


def migrate(url: str, verbose: bool = True) -> list[str]:
    done: list[str] = []
    with connect(url) as conn:
        _ensure_table(conn)
        for version, sql, checksum in discover():
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
                row = conn.execute(
                    "SELECT checksum FROM schema_migrations WHERE version = %s", (version,)
                ).fetchone()
                if row:
                    if row[0] != checksum:
                        raise RuntimeError(
                            f"Migration {version} was edited after it was applied. "
                            "Add a new migration instead."
                        )
                    continue
                conn.execute(sql)
                conn.execute(
                    "INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                    (version, checksum),
                )
                done.append(version)
                if verbose:
                    print(f"applied {version}")
    if verbose and not done:
        print("no pending migrations")
    return done


def status(url: str) -> int:
    with connect(url) as conn:
        _ensure_table(conn)
        have = applied(conn)
    pending = 0
    for version, _, checksum in discover():
        if version not in have:
            state, pending = "PENDING", pending + 1
        elif have[version] != checksum:
            state = "CHECKSUM MISMATCH"
        else:
            state = "applied"
        print(f"{version:40s} {state}")
    return pending


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    url = migrations_database_url()
    if args.status:
        sys.exit(0 if status(url) == 0 else 1)
    migrate(url)


if __name__ == "__main__":
    main()
