"""Database migrations, like Laravel's: `cruisemate-migrate [up|status|rollback]`.

Each file in db/migrations/ is plain SQL with an up and a down part:

    -- migrate:up
    CREATE TABLE ...;
    -- migrate:down
    DROP TABLE ...;

Files run in name order. The schema_migrations table records which ran, in
which batch, and a checksum, so `up` runs only the missing ones and `rollback`
undoes the last batch. Each file runs in its own transaction: it applies
completely or not at all.
"""

import argparse
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg
from dotenv import find_dotenv, load_dotenv
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from .tunnel import tunnel

REPO = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO / "db" / "migrations"
LOCK_ID = 7_310_524  # any constant; stops two runs from migrating at once

_SECTION = re.compile(r"^--\s*migrate:(up|down)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class Migration:
    version: str
    up: str
    down: str
    checksum: str


def parse(name: str, text: str) -> Migration:
    """Split a file into its up and down SQL."""
    parts = _SECTION.split(text)
    sections = dict(zip(parts[1::2], (p.strip() for p in parts[2::2])))
    if not sections.get("up"):
        raise ValueError(f"{name}: no '-- migrate:up' section")
    if parts[1::2].count("up") > 1 or parts[1::2].count("down") > 1:
        raise ValueError(f"{name}: each section may appear only once")
    return Migration(
        version=name.removesuffix(".sql"),
        up=sections["up"],
        down=sections.get("down", ""),
        checksum=hashlib.sha256(text.encode()).hexdigest()[:16],
    )


def load(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    return [parse(p.name, p.read_text()) for p in sorted(directory.glob("*.sql"))]


def ensure_database(url: str) -> None:
    """Create the database named in the URL if it does not exist yet."""
    params = conninfo_to_dict(url)
    name = params.get("dbname")
    if not name or name == "postgres":
        return
    with psycopg.connect(make_conninfo(url, dbname="postgres"), autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            return
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        print(f"created database {name}")


def _prepare(conn: psycopg.Connection) -> dict[str, tuple[int, str]]:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS schema_migrations (
               version    text PRIMARY KEY,
               batch      int NOT NULL,
               checksum   text NOT NULL,
               applied_at timestamptz NOT NULL DEFAULT now()
           )"""
    )
    conn.commit()
    rows = conn.execute("SELECT version, batch, checksum FROM schema_migrations").fetchall()
    return {version: (batch, checksum) for version, batch, checksum in rows}


def up(conn: psycopg.Connection, migrations: list[Migration]) -> list[str]:
    applied = _prepare(conn)
    pending = [m for m in migrations if m.version not in applied]
    batch = max((b for b, _ in applied.values()), default=0) + 1
    for m in pending:
        with conn.transaction():
            conn.execute(m.up)
            conn.execute(
                "INSERT INTO schema_migrations (version, batch, checksum) VALUES (%s, %s, %s)",
                (m.version, batch, m.checksum),
            )
        print(f"migrated  {m.version}")
    return [m.version for m in pending]


def rollback(conn: psycopg.Connection, migrations: list[Migration]) -> list[str]:
    applied = _prepare(conn)
    if not applied:
        return []
    last = max(b for b, _ in applied.values())
    by_version = {m.version: m for m in migrations}
    undone = []
    for version in sorted((v for v, (b, _) in applied.items() if b == last), reverse=True):
        m = by_version.get(version)
        if m is None:
            raise SystemExit(f"cannot roll back {version}: its file is missing from {MIGRATIONS_DIR}")
        if not m.down:
            raise SystemExit(f"cannot roll back {version}: it has no '-- migrate:down' section")
        with conn.transaction():
            conn.execute(m.down)
            conn.execute("DELETE FROM schema_migrations WHERE version = %s", (version,))
        print(f"rolled back  {version}")
        undone.append(version)
    return undone


def status(conn: psycopg.Connection, migrations: list[Migration]) -> list[tuple[str, str]]:
    applied = _prepare(conn)
    rows = []
    for m in migrations:
        if m.version not in applied:
            state = "pending"
        elif applied[m.version][1] != m.checksum:
            state = f"ran (batch {applied[m.version][0]}), FILE CHANGED since"
        else:
            state = f"ran (batch {applied[m.version][0]})"
        rows.append((m.version, state))
    known = {m.version for m in migrations}
    rows += [(v, "ran, but its file is missing") for v in sorted(applied) if v not in known]
    return rows


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True) or REPO / ".env")
    parser = argparse.ArgumentParser(description="Run the database migrations in db/migrations.")
    parser.add_argument("command", nargs="?", default="up", choices=["up", "status", "rollback"])
    parser.add_argument("--url", default=os.getenv("DATABASE_URL"), help="default: DATABASE_URL in .env")
    args = parser.parse_args()
    if not args.url:
        parser.error("set DATABASE_URL in .env or pass --url")

    migrations = load()
    with tunnel(args.url):
        _run(args.command, args.url, migrations)


def _run(command: str, url: str, migrations: list[Migration]) -> None:
    try:
        if command == "up":
            ensure_database(url)
        with psycopg.connect(url) as conn:
            conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
            if command == "up":
                done = up(conn, migrations)
                print("nothing to migrate" if not done else f"{len(done)} migration(s) applied")
            elif command == "rollback":
                done = rollback(conn, migrations)
                print("nothing to roll back" if not done else f"{len(done)} migration(s) rolled back")
            else:
                for version, state in status(conn, migrations):
                    print(f"{version:<28} {state}")
    except psycopg.OperationalError as e:
        if "does not exist" in str(e):
            sys.exit("the database does not exist yet: run `make migrate` to create it")
        sys.exit(f"cannot connect to the database: {e}")


if __name__ == "__main__":
    main()
