"""Load the processed files into Postgres: `uv run cruisemate-load [--dry-run]`.

Reads data/processed/ and makes the database match it:

- tables/*.jsonl  -> cruise_lines, ships, ports, cabins
- chunks.jsonl + embeddings.jsonl -> chunks (text, details and vector)

Rows that are new are added, rows that changed are updated, rows that are gone
from the files are deleted, and the rest are left alone. For chunks, only the
ones whose fingerprint changed are sent, so a re-run moves few vectors.

Everything happens in one transaction: the chatbot sees the old data or the
new data, never half of each. --dry-run does the same work and rolls back.
"""

import argparse
import hashlib
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg
from dotenv import find_dotenv, load_dotenv
from psycopg import sql

from . import embed
from .tunnel import tunnel

REPO = Path(__file__).resolve().parents[2]
LOCK_ID = 7_310_525  # stops two loads from running at once


@dataclass(frozen=True)
class Table:
    name: str
    key: tuple[str, ...]
    columns: tuple[str, ...]


# Parents first: rows are added in this order and deleted in the reverse.
TABLES = (
    Table("cruise_lines", ("line_id",), ("line_id", "code", "name", "website")),
    Table("ships", ("ship_id",), ("ship_id", "name", "slug", "line_id", "line_code", "line_name", "website")),
    Table("ports", ("port_id",), ("port_id", "name", "country")),
    Table(
        "cabins",
        ("ship_id", "cabin", "page"),
        ("ship_id", "cabin", "page", "page_deck", "listed_on", "line_code", "ship_name", "source_key"),
    ),
)

CHUNK_COLUMNS = (
    "id", "kind", "text", "title", "source_key", "source_url", "line_code", "metadata", "tokens", "embedding", "fingerprint",
)


def fingerprint(chunk: dict, vector: dict | None) -> str:
    """Changes when anything stored for the chunk changes, including its embedding."""
    parts = [chunk[c] for c in ("kind", "text", "title", "source_key", "source_url", "line_code", "metadata", "tokens")]
    parts.append([vector["model"], vector["dimensions"], vector["text_sha"]] if vector else None)
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


@dataclass
class ChunkPlan:
    rows: list[tuple]  # new or changed, ready for COPY
    added: int
    changed: int
    deleted: list[str]
    unchanged: int


def plan_chunks(chunks: list[dict], vectors: dict[str, dict], stored: dict[str, str]) -> ChunkPlan:
    """Compare the files with what the database holds (id -> fingerprint)."""
    rows, added, changed = [], 0, 0
    for c in chunks:
        v = vectors.get(c["id"])
        fp = fingerprint(c, v)
        if stored.get(c["id"]) == fp:
            continue
        if c["id"] in stored:
            changed += 1
        else:
            added += 1
        vector = json.dumps(v["embedding"], separators=(",", ":")) if v else None
        meta = json.dumps(c["metadata"], ensure_ascii=False)
        rows.append((c["id"], c["kind"], c["text"], c["title"], c["source_key"], c["source_url"], c["line_code"], meta, c["tokens"], vector, fp))
    ids = {c["id"] for c in chunks}
    deleted = sorted(i for i in stored if i not in ids)
    return ChunkPlan(rows, added, changed, deleted, len(chunks) - added - changed)


def current_vectors(chunks: list[dict], path: Path) -> dict[str, dict]:
    """Embeddings made from each chunk's current text with the current model."""
    cache = embed.read_cache(path)
    return {
        c["id"]: v
        for c in chunks
        if (v := cache.get(c["id"]))
        and v["text_sha"] == embed.text_sha(c["text"])
        and v["model"] == embed.MODEL
        and v["dimensions"] == embed.DIMENSIONS
    }


def _copy(conn: psycopg.Connection, table: str, columns: tuple[str, ...], rows) -> None:
    stmt = sql.SQL("COPY {} ({}) FROM STDIN").format(sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)))
    with conn.cursor().copy(stmt) as copy:
        for row in rows:
            copy.write_row(row)


def _match(t: Table, a: str, b: str) -> sql.Composable:
    return sql.SQL(" AND ").join(
        sql.SQL("{}.{} = {}.{}").format(sql.Identifier(a), sql.Identifier(k), sql.Identifier(b), sql.Identifier(k)) for k in t.key
    )


def sync_tables(conn: psycopg.Connection, data: dict[str, list[dict]]) -> dict[str, dict]:
    report = {}
    for t in TABLES:
        staged = f"{t.name}_in"
        conn.execute(
            sql.SQL("CREATE TEMP TABLE {} (LIKE {}) ON COMMIT DROP").format(sql.Identifier(staged), sql.Identifier(t.name))
        )
        _copy(conn, staged, t.columns, ([r.get(c) for c in t.columns] for r in data[t.name]))
        cols = sql.SQL(", ").join(map(sql.Identifier, t.columns))
        added = conn.execute(
            sql.SQL("SELECT count(*) FROM {s} WHERE NOT EXISTS (SELECT 1 FROM {t} WHERE {m})").format(
                s=sql.Identifier(staged), t=sql.Identifier(t.name), m=_match(t, t.name, staged)
            )
        ).fetchone()[0]
        others = [c for c in t.columns if c not in t.key]
        cur = conn.execute(
            sql.SQL(
                "INSERT INTO {t} ({cols}) SELECT {cols} FROM {s} ON CONFLICT ({key}) DO UPDATE SET {set}"
                " WHERE ({old}) IS DISTINCT FROM ({new})"
            ).format(
                t=sql.Identifier(t.name),
                s=sql.Identifier(staged),
                cols=cols,
                key=sql.SQL(", ").join(map(sql.Identifier, t.key)),
                set=sql.SQL(", ").join(sql.SQL("{c} = EXCLUDED.{c}").format(c=sql.Identifier(c)) for c in others),
                old=sql.SQL(", ").join(sql.SQL("{}.{}").format(sql.Identifier(t.name), sql.Identifier(c)) for c in others),
                new=sql.SQL(", ").join(sql.SQL("EXCLUDED.{}").format(sql.Identifier(c)) for c in others),
            )
        )
        report[t.name] = {"rows": len(data[t.name]), "added": added, "changed": cur.rowcount - added}
    for t in reversed(TABLES):  # children first, so no row is left pointing at a deleted parent
        cur = conn.execute(
            sql.SQL("DELETE FROM {t} WHERE NOT EXISTS (SELECT 1 FROM {s} WHERE {m})").format(
                t=sql.Identifier(t.name), s=sql.Identifier(f"{t.name}_in"), m=_match(t, f"{t.name}_in", t.name)
            )
        )
        report[t.name]["deleted"] = cur.rowcount
    return report


def sync_chunks(conn: psycopg.Connection, chunks: list[dict], vectors: dict[str, dict]) -> dict:
    stored = dict(conn.execute("SELECT id, fingerprint FROM chunks").fetchall())
    plan = plan_chunks(chunks, vectors, stored)
    if plan.rows:
        conn.execute(
            "CREATE TEMP TABLE chunks_in (LIKE chunks INCLUDING DEFAULTS EXCLUDING GENERATED) ON COMMIT DROP"
        )
        _copy(conn, "chunks_in", CHUNK_COLUMNS, plan.rows)
        cols = sql.SQL(", ").join(map(sql.Identifier, CHUNK_COLUMNS))
        conn.execute(
            sql.SQL("INSERT INTO chunks ({cols}) SELECT {cols} FROM chunks_in ON CONFLICT (id) DO UPDATE SET {set}, updated_at = now()").format(
                cols=cols,
                set=sql.SQL(", ").join(sql.SQL("{c} = EXCLUDED.{c}").format(c=sql.Identifier(c)) for c in CHUNK_COLUMNS[1:]),
            )
        )
    if plan.deleted:
        conn.execute("DELETE FROM chunks WHERE id = ANY(%s)", (plan.deleted,))
    return {
        "rows": len(chunks),
        "added": plan.added,
        "changed": plan.changed,
        "deleted": len(plan.deleted),
        "unchanged": plan.unchanged,
        "without_embedding": len(chunks) - len(vectors),
    }


def check_schema(conn: psycopg.Connection) -> None:
    has = conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_name = 'chunks' AND column_name = 'fingerprint'"
    ).fetchone()
    if not has:
        sys.exit("the database is missing tables or columns: run `make migrate` first")


def sync(conn: psycopg.Connection, data: dict[str, list[dict]], chunks: list[dict], vectors: dict[str, dict], *, dry_run: bool) -> dict:
    check_schema(conn)
    with conn.transaction() as tx:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
        report = sync_tables(conn, data)
        report["chunks"] = sync_chunks(conn, chunks, vectors)
        if dry_run:
            raise psycopg.Rollback(tx)  # leaves the block and undoes everything
    return report


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        sys.exit(f"{path} not found: run `make chunk` first")
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True) or REPO / ".env")
    parser = argparse.ArgumentParser(description="Load the chunks, embeddings and tables into Postgres.")
    parser.add_argument("--data-dir", type=Path, default=REPO / "data", help="default: ./data")
    parser.add_argument("--url", default=os.getenv("DATABASE_URL"), help="default: DATABASE_URL in .env")
    parser.add_argument("--dry-run", action="store_true", help="show what would change, then undo it")
    parser.add_argument("--allow-missing", action="store_true", help="load chunks that have no embedding yet (keyword search only)")
    args = parser.parse_args()
    if not args.url:
        parser.error("set DATABASE_URL in .env or pass --url")

    processed = args.data_dir / "processed"
    chunks = read_jsonl(processed / "chunks.jsonl")
    data = {t.name: read_jsonl(processed / "tables" / f"{t.name}.jsonl") for t in TABLES}
    vectors = current_vectors(chunks, processed / "embeddings.jsonl")
    missing = len(chunks) - len(vectors)
    if missing and not args.allow_missing:
        sys.exit(f"{missing} of {len(chunks)} chunks have no embedding for their current text: run `make embed` first")

    with tunnel(args.url):
        try:
            with psycopg.connect(args.url, autocommit=True) as conn:
                report = sync(conn, data, chunks, vectors, dry_run=args.dry_run)
        except psycopg.OperationalError as e:
            if "does not exist" in str(e):
                sys.exit("the database does not exist yet: run `make migrate` to create it")
            sys.exit(f"cannot connect to the database: {e}")
    print(json.dumps(report, indent=2))
    print("dry run: nothing was saved" if args.dry_run else "loaded")


if __name__ == "__main__":
    main()
