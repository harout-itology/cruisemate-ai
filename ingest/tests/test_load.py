import os

import psycopg
import pytest

from cruisemate_ingest import embed, load, migrate


def chunk(id, text="hello", **extra):
    return {"id": id, "kind": "faq", "text": text, "title": "T", "source_key": "k", "source_url": None,
            "line_code": "CCL", "metadata": {"part": 1}, "tokens": 1, **extra}


def vector(c, value=0.5):
    return {"id": c["id"], "model": embed.MODEL, "dimensions": embed.DIMENSIONS,
            "text_sha": embed.text_sha(c["text"]), "embedding": [value] * embed.DIMENSIONS}


def test_plan_sends_only_new_and_changed_and_deletes_the_rest():
    a, b, c = chunk("a"), chunk("b"), chunk("c")
    stored = {"a": load.fingerprint(a, vector(a)), "b": "old", "gone": "x"}
    plan = load.plan_chunks([a, b, c], {i["id"]: vector(i) for i in (a, b, c)}, stored)
    assert [r[0] for r in plan.rows] == ["b", "c"]
    assert (plan.added, plan.changed, plan.unchanged, plan.deleted) == (1, 1, 1, ["gone"])


def test_fingerprint_follows_text_details_and_embedding():
    a = chunk("a")
    base = load.fingerprint(a, vector(a))
    assert load.fingerprint(chunk("a", text="other"), vector(a)) != base
    assert load.fingerprint(chunk("a", metadata={"part": 2}), vector(a)) != base
    assert load.fingerprint(a, None) != base
    assert load.fingerprint(a, {**vector(a), "model": "another"}) != base


def test_only_vectors_for_the_current_text_are_used(tmp_path):
    path = tmp_path / "embeddings.jsonl"
    a, b = chunk("a"), chunk("b")
    embed.run([a, b], path, lambda t: ([0.1] * embed.DIMENSIONS, 1))
    changed_b = chunk("b", text="new text")
    assert set(load.current_vectors([a, changed_b], path)) == {"a"}


# --- against a real Postgres with pgvector: set TEST_DATABASE_URL to a throwaway database ---

DB = os.getenv("TEST_DATABASE_URL")


@pytest.fixture
def conn():
    if not DB:
        pytest.skip("TEST_DATABASE_URL is not set")
    migrate.ensure_database(DB)
    with psycopg.connect(DB, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        migrate.up(c, migrate.load())
        yield c


def tables(ships=("1", "2")):
    return {
        "cruise_lines": [{"line_id": "8", "code": "CCL", "name": "Carnival", "website": None}],
        "ships": [{"ship_id": s, "name": f"Ship {s}", "code": None, "slug": None, "line_id": "8", "line_code": "CCL",
                   "line_name": "Carnival", "website": None} for s in ships],
        "ports": [{"port_id": "p1", "name": "Miami", "country": "USA"}],
        "cabins": [{"ship_id": s, "cabin": "101", "page": 1, "page_deck": 1, "listed_on": "deck page",
                    "line_code": "CCL", "ship_name": f"Ship {s}", "source_key": "k"} for s in ships],
    }


def test_load_twice_then_change(conn):
    a, b = chunk("a"), chunk("b", text="pets are not allowed")
    vecs = {c["id"]: vector(c) for c in (a, b)}

    first = load.sync(conn, tables(), [a, b], vecs, dry_run=False)
    assert first["chunks"]["added"] == 2 and first["cabins"]["added"] == 2
    row = conn.execute("SELECT vector_dims(embedding), text_search @@ to_tsquery('english', 'pet') FROM chunks WHERE id = 'b'").fetchone()
    assert row == (embed.DIMENSIONS, True)

    again = load.sync(conn, tables(), [a, b], vecs, dry_run=False)
    assert again["chunks"] == {**again["chunks"], "added": 0, "changed": 0, "deleted": 0, "unchanged": 2}
    assert all(again[t]["added"] == again[t]["changed"] == again[t]["deleted"] == 0 for t in ("cruise_lines", "ships", "ports", "cabins"))

    a2 = chunk("a", text="changed")
    third = load.sync(conn, tables(ships=("1",)), [a2], {"a": vector(a2, 0.2)}, dry_run=False)
    assert (third["chunks"]["changed"], third["chunks"]["deleted"]) == (1, 1)
    assert (third["ships"]["deleted"], third["cabins"]["deleted"]) == (1, 1)
    assert conn.execute("SELECT text FROM chunks").fetchall() == [("changed",)]


def test_dry_run_saves_nothing(conn):
    a = chunk("a")
    report = load.sync(conn, tables(), [a], {"a": vector(a)}, dry_run=True)
    assert report["chunks"]["added"] == 1
    assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM ships").fetchone()[0] == 0


def test_chunk_without_embedding_loads_with_empty_vector(conn):
    a = chunk("a")
    load.sync(conn, tables(), [a], {}, dry_run=False)
    assert conn.execute("SELECT embedding IS NULL FROM chunks").fetchone() == (True,)
