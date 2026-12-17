"""The hybrid search SQL against a real Postgres with pgvector. Needs a throwaway
database (it wipes the chunks table): set TEST_DATABASE_URL (see README)."""

import math
import os
from pathlib import Path

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from cruisemate_api.search import EMBED_DIMENSIONS, PostgresSearch

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set TEST_DATABASE_URL to a throwaway Postgres")
MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"


def up(name: str) -> str:
    return (MIGRATIONS / name).read_text().split("-- migrate:up")[1].split("-- migrate:down")[0]


def vector(*weights: float) -> list[float]:
    """A unit vector pointing mostly along the first few axes."""
    v = [0.0] * EMBED_DIMENSIONS
    for i, w in enumerate(weights):
        v[i] = w
    norm = math.sqrt(sum(x * x for x in v))
    return [x / norm for x in v]


# Axis 0: "Icon of the Seas decks", axis 1: "wifi", axis 2: unrelated.
CHUNKS = [
    ("deck", "Icon of the Seas deck plan, Deck 10", "Deck 10 has the pool and the Overlook.", vector(1, 0.1)),
    ("wifi", "Royal Caribbean FAQ: Wifi", "Wifi packages can be bought on board.", vector(0.1, 1)),
    ("bags", "Holland America FAQ: Luggage", "Luggage tags arrive with your documents.", vector(0, 0.2, 1)),
]


@pytest.fixture
async def pool():
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS chunks")
        for name in ("0001_extensions.sql", "0003_chunks.sql", "0004_chunk_fingerprint.sql"):
            conn.execute(up(name))
        for id_, title, text, v in CHUNKS:
            conn.execute("INSERT INTO chunks (id, kind, text, title, source_key, tokens, embedding) "
                         "VALUES (%s, 'faq', %s, %s, 'test', 10, %s::vector)", (id_, text, title, str(v)))
    p = AsyncConnectionPool(URL, min_size=1, max_size=2, open=False)
    await p.open()
    yield p
    await p.close()


def search(pool, question_vector, mode="hybrid", min_similarity=0.4, top_k=5):
    async def embed(_text):
        return question_vector, 7
    return PostgresSearch(pool, embed, mode, candidates=20, top_k=top_k, min_similarity=min_similarity)


async def test_hybrid_ranks_the_closest_chunk_first_and_drops_distant_ones(pool):
    found = await search(pool, vector(1, 0.05)).find("What is on deck 10 of Icon of the Seas?")
    assert [c.id for c in found.chunks] == ["deck"]  # wifi (0.15) and bags (0.0) are too far in meaning
    assert found.chunks[0].similarity > 0.9 and found.best_similarity > 0.9
    assert all(c.id != "bags" for c in found.chunks)  # too far in meaning, even though it is a candidate
    assert found.embed_tokens == 7 and found.embed_cost > 0


async def test_a_greeting_finds_nothing_but_reports_how_close_it_came(pool):
    found = await search(pool, vector(0, 0, 0, 1)).find("hi")
    assert found.chunks == [] and found.best_similarity is not None and found.best_similarity < 0.4


async def test_keywords_lift_an_exact_name_match(pool):
    # The meaning points between deck and wifi; the words name the wifi FAQ.
    found = await search(pool, vector(1, 1)).find("wifi packages on board")
    assert found.chunks[0].id == "wifi"


async def test_keyword_mode_still_applies_the_meaning_cutoff(pool):
    found = await search(pool, vector(0, 0, 0, 1), mode="keyword").find("luggage tags")
    assert found.chunks == []  # "luggage" matches, but a question this far in meaning sends nothing


async def test_vector_mode_ignores_words(pool):
    found = await search(pool, vector(1, 0.05), mode="vector").find("wifi wifi wifi")
    assert found.chunks[0].id == "deck"


async def test_top_k_limits_the_chunks_sent(pool):
    found = await search(pool, vector(1, 1, 1), min_similarity=0.0, top_k=2).find("deck wifi luggage")
    assert len(found.chunks) == 2


async def test_a_question_with_no_searchable_words_still_searches_by_meaning(pool):
    found = await search(pool, vector(1, 0.05)).find("?!")
    assert found.chunks[0].id == "deck"
