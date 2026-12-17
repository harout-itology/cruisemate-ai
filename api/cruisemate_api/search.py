"""Finding the chunks that answer a question: Titan turns the text into a vector,
then one SQL query runs a meaning search (pgvector) and a keyword search
(Postgres full text) and merges them with Reciprocal Rank Fusion.

Only chunks whose meaning is close enough to the question are kept, so a
greeting or an off-topic question finds nothing and Claude answers without
sources.
"""

import asyncio
import json
import re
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
    kind: str = ""                # faq, deck_plan, ship or cruise_line
    ship_name: str | None = None  # ship and deck_plan passages
    line_name: str | None = None
    line_url: str | None = None   # the cruise line's home page


@dataclass
class Found:
    chunks: list[Chunk] = field(default_factory=list)
    best_similarity: float | None = None  # of all candidates, kept or not: shows how close the data came
    named: list[dict] = field(default_factory=list)  # links to the ships and lines the text names
    # Lines or ships to offer the visitor for a more accurate answer: {"kind", "names"}
    choices: dict | None = None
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
SELECT c.id, c.title, c.text, c.source_url AS url, c.kind, c.metadata ->> 'ship_name' AS ship_name,
       l.name AS line_name, l.website AS line_url,
       coalesce(1 - (c.embedding <=> %(vector)s::vector), 0) AS similarity, f.score
FROM fused f JOIN chunks c USING (id)
LEFT JOIN cruise_lines l ON l.code = c.line_code
ORDER BY f.score DESC, similarity DESC
"""


# A ship's passages count says how much the guides know about it: the ships
# offered as choices are the best covered.
NAMES_SQL = """
SELECT 'ship' AS kind, s.name, s.website AS url, l.name AS line_name, l.website AS line_url,
       (SELECT count(*) FROM chunks c WHERE c.metadata ->> 'ship_name' = s.name) AS passages
FROM ships s LEFT JOIN cruise_lines l ON l.line_id = s.line_id
WHERE s.website IS NOT NULL
UNION ALL
SELECT 'line', name, website, NULL, NULL, 0 FROM cruise_lines WHERE website IS NOT NULL
ORDER BY kind, passages DESC, name
"""
MAX_CHOICES = 6
# Words that ask about a line without saying what about: "tell me about", "what is".
JUST_ASKING = set("""tell me us about what what's whats who is are was the a an info information on
of do does you know describe give overview more explain please can could i want to like hear
learn cruise cruises line lines company""".split())
# What visitors call a line besides its full name: "Carnival", "Norwegian", "NCL".
LINE_SUFFIX = re.compile(r"\s+(Cruise Line|Cruises|Line)$", re.IGNORECASE)
LINE_NICKNAMES = {"Norwegian Cruise Line": ["NCL"]}
# Ships named like a city or a festival count only when the text also says
# "ship" or names their line: "things to do in Rotterdam" is about the port.
ALSO_PLACES = {"Rotterdam": r"ship|Holland America|HAL", "Mardi Gras": r"ship|Carnival"}


class Names:
    """Finds the ships and cruise lines a question names, by whole words, so the
    answer can link their pages even when search finds nothing to cite."""

    def __init__(self, rows: list[dict]):
        self.patterns = []
        self.lines = [r["name"] for r in rows if r["kind"] == "line"]
        self.ships: dict[str, list[str]] = {}  # line name -> its ships, best covered first
        for r in rows:
            if r["kind"] == "ship" and r.get("line_name"):
                self.ships.setdefault(r["line_name"], []).append(r["name"])
        for row in sorted(rows, key=lambda r: r["kind"] != "ship"):  # ships first
            names = [row["name"]]
            if row["kind"] == "line":
                names += [LINE_SUFFIX.sub("", row["name"]), *LINE_NICKNAMES.get(row["name"], [])]
            words = "|".join(re.escape(n) for n in dict.fromkeys(names))
            also = ALSO_PLACES.get(row["name"]) if row["kind"] == "ship" else None
            self.patterns.append((re.compile(rf"\b(?:{words})\b", re.IGNORECASE),
                                  re.compile(rf"\b(?:{also})", re.IGNORECASE) if also else None,
                                  {"kind": row["kind"], "name": row["name"], "url": row["url"]},
                                  line_link(row.get("line_name"), row.get("line_url"))))

    def find(self, text: str) -> list[dict]:
        """The named ships and lines; a named ship brings its line's website along."""
        out = []
        for pattern, also, link, line in self.patterns:
            if pattern.search(text) and (also is None or also.search(text)):
                out += [link, line] if line else [link]
        return out


    def choices(self, text: str, named: list[dict]) -> dict | None:
        """What to offer for a more accurate answer: a question that names no line
        gets the cruise lines, one about nothing but a line ("Tell me about
        Carnival") gets that line's ships, and any other gets nothing: "Does
        Carnival allow alcohol?" is answered for the whole line."""
        if any(n["kind"] == "ship" for n in named):
            return None
        line = next((n["name"] for n in named if n["kind"] == "line"), None)
        if line and not self.only_a_name(text.splitlines()[-1] if text.strip() else text):
            return None
        names = self.ships.get(line, []) if line else self.lines
        return {"kind": "ship" if line else "line", "names": names[:MAX_CHOICES]} if names else None


    def only_a_name(self, question: str) -> bool:
        """Whether the question asks about nothing but the lines or ships it names."""
        for pattern, _, _, _ in self.patterns:
            question = pattern.sub(" ", question)
        return all(w in JUST_ASKING for w in re.findall(r"[a-z']+", question.lower()))


def line_link(name: str | None, url: str | None) -> dict | None:
    return {"kind": "line", "name": name, "url": url} if name and url else None


class PostgresSearch:
    def __init__(self, pool: AsyncConnectionPool, embed, mode: Mode, candidates: int, top_k: int,
                 min_similarity: float):
        self.pool, self.embed = pool, embed
        self.mode, self.candidates, self.top_k, self.min_similarity = mode, candidates, top_k, min_similarity
        self.names: Names | None = None  # loaded once: ships and lines change only with `make load`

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
            if self.names is None:
                await cur.execute(NAMES_SQL)
                self.names = Names(await cur.fetchall())
        found.search_ms = round((time.monotonic() - started) * 1000)

        if rows:
            found.best_similarity = round(max(r["similarity"] for r in rows), 3)
        # The cutoff always uses meaning, in every mode: keyword matches on
        # common words ("hi", "help") would otherwise reach Claude.
        kept = [r for r in rows if r["similarity"] >= self.min_similarity][: self.top_k]
        found.chunks = [Chunk(r["id"], r["title"], r["text"], r["url"], round(r["similarity"], 3),
                              r["kind"], r["ship_name"], r["line_name"], r["line_url"]) for r in kept]
        found.named = self.names.find(text)
        # Only a cruising question that found passages: not "hi" or an off-topic one.
        if found.chunks:
            found.choices = self.names.choices(text, found.named)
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
