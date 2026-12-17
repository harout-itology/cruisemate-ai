"""Finding the chunks that answer a question: Titan turns the text into a vector,
then one SQL query runs a meaning search (pgvector) and a keyword search
(Postgres full text) and merges them with Reciprocal Rank Fusion.

Only chunks whose meaning is close enough to the question are kept, so a
greeting or an off-topic question finds nothing and Claude answers without
sources.
"""

import asyncio
import json
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, Protocol

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

# Must match the ingestion (ingest/cruisemate_ingest/embed.py), or the
# question's vector can't be compared with the chunks' vectors.
EMBED_MODEL = "amazon.titan-embed-text-v2:0"
EMBED_DIMENSIONS = 1024
EMBED_PRICE_PER_MILLION_TOKENS = Decimal("0.02")  # Titan Text Embeddings V2, on demand
RRF_K = 60  # the usual constant: score = sum of 1 / (60 + rank)

Mode = Literal["vector", "keyword", "hybrid"]


@dataclass(frozen=True)
class Chunk:
    id: str
    title: str
    text: str
    url: str | None
    similarity: float  # cosine similarity of meaning, 0 to 1


@dataclass
class Found:
    chunks: list[Chunk] = field(default_factory=list)
    best_similarity: float | None = None  # of all candidates, kept or not: shows how close the data came
    embed_tokens: int = 0
    embed_ms: int = 0
    search_ms: int = 0

    @property
    def embed_cost(self) -> Decimal:
        return self.embed_tokens * EMBED_PRICE_PER_MILLION_TOKENS / 1_000_000


class Search(Protocol):
    async def find(self, text: str) -> Found: ...


def search_text(question: str, previous_question: str | None) -> str:
    """What to search for. A follow-up such as "how many decks does it have?"
    names nothing, so the previous question goes along to say what "it" is."""
    return f"{previous_question}\n{question}" if previous_question else question


# The keyword side ORs the question's words (Postgres's own English stems),
# so a long question still matches chunks that share only some of its words;
# chunks sharing more words rank higher.
SQL = """
WITH query AS (
    SELECT to_tsquery('simple', coalesce(string_agg(quote_literal(word), ' | '), '')) AS words
    FROM unnest(tsvector_to_array(to_tsvector('english', %(text)s))) AS word
),
by_meaning AS (
    SELECT id, row_number() OVER () AS rank FROM (
        SELECT id FROM chunks
        WHERE %(use_vector)s
        ORDER BY embedding <=> %(vector)s::vector
        LIMIT %(candidates)s
    ) best
),
by_words AS (
    SELECT id, row_number() OVER () AS rank FROM (
        SELECT id FROM chunks
        WHERE %(use_keyword)s AND text_search @@ (SELECT words FROM query)
        ORDER BY ts_rank_cd(text_search, (SELECT words FROM query)) DESC
        LIMIT %(candidates)s
    ) best
),
fused AS (
    SELECT id, sum(1.0 / (%(rrf_k)s + rank)) AS score
    FROM (SELECT * FROM by_meaning UNION ALL SELECT * FROM by_words) ranked
    GROUP BY id
)
SELECT c.id, c.title, c.text, c.source_url AS url,
       coalesce(1 - (c.embedding <=> %(vector)s::vector), 0) AS similarity, f.score
FROM fused f JOIN chunks c USING (id)
ORDER BY f.score DESC, similarity DESC
"""


class PostgresSearch:
    def __init__(self, pool: AsyncConnectionPool, embed, mode: Mode, candidates: int, top_k: int,
                 min_similarity: float):
        self.pool, self.embed = pool, embed
        self.mode, self.candidates, self.top_k, self.min_similarity = mode, candidates, top_k, min_similarity

    async def find(self, text: str) -> Found:
        found = Found()
        started = time.monotonic()
        vector, found.embed_tokens = await self.embed(text)
        found.embed_ms = round((time.monotonic() - started) * 1000)

        started = time.monotonic()
        async with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            # With a few thousand rows Postgres guesses a full scan is cheaper than
            # the HNSW index; measured, the index is about 30x faster with the same
            # top 20. SET LOCAL lasts for this transaction only, and the pipeline
            # sends both statements in one round trip.
            async with conn.pipeline():
                await cur.execute("SET LOCAL enable_seqscan = off")
                await cur.execute(SQL, {
                    "text": text, "vector": json.dumps(vector), "candidates": self.candidates, "rrf_k": RRF_K,
                    "use_vector": self.mode in ("vector", "hybrid"), "use_keyword": self.mode in ("keyword", "hybrid"),
                })
            rows = await cur.fetchall()
        found.search_ms = round((time.monotonic() - started) * 1000)

        if rows:
            found.best_similarity = round(max(r["similarity"] for r in rows), 3)
        # The cutoff always uses meaning, in every mode: keyword matches on
        # common words ("hi", "help") would otherwise reach Claude.
        kept = [r for r in rows if r["similarity"] >= self.min_similarity][: self.top_k]
        found.chunks = [Chunk(r["id"], r["title"], r["text"], r["url"], round(r["similarity"], 3)) for r in kept]
        return found


def titan(region: str):
    """An async embed function: text -> (vector, tokens billed)."""
    import boto3
    from botocore.config import Config

    client = boto3.client("bedrock-runtime", region_name=region,
                          config=Config(retries={"max_attempts": 3, "mode": "standard"}, read_timeout=10))

    def call(text: str) -> tuple[list[float], int]:
        body = json.dumps({"inputText": text, "dimensions": EMBED_DIMENSIONS, "normalize": True})
        response = json.loads(client.invoke_model(modelId=EMBED_MODEL, body=body)["body"].read())
        return response["embedding"], response["inputTextTokenCount"]

    async def embed(text: str) -> tuple[list[float], int]:
        return await asyncio.to_thread(call, text)  # boto3 blocks; keep the event loop free

    return embed
