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
    kind: str = ""                # faq, deck_plan, ship, port, cruise_line, about, policy or category
    ship_name: str | None = None  # ship and deck_plan passages
    line_name: str | None = None
    line_url: str | None = None   # the cruise line's home page


@dataclass
class Found:
    chunks: list[Chunk] = field(default_factory=list)
    best_similarity: float | None = None  # of all candidates, kept or not: shows how close the data came
    named: list[dict] = field(default_factory=list)  # official pages to link, for booking and sailing questions only
    # Lines or ships to offer the visitor under the answer: {"kind", "names"}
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
       c.source_key, (c.metadata ->> 'part')::int AS part, (c.metadata ->> 'parts')::int AS parts,
       l.name AS line_name, l.website AS line_url,
       coalesce(1 - (c.embedding <=> %(vector)s::vector), 0) AS similarity, f.score
FROM fused f JOIN chunks c USING (id)
LEFT JOIN cruise_lines l ON l.code = c.line_code
ORDER BY f.score DESC, similarity DESC
"""

# A long FAQ answer is split into parts, and a policy's table can start in one
# part and end in another: one part alone reads as the whole rule (a cancellation
# charge without the cruise length it is for). So a FAQ part brings its siblings,
# all of them up to WHOLE_PARTS, else the ones next to it, joined into one source.
WHOLE_PARTS = 6
PARTS_SQL = """
SELECT title, source_key, (metadata ->> 'part')::int AS part, text FROM chunks
WHERE kind = 'faq' AND title = ANY(%(titles)s)
"""


def split_answer(row: dict) -> bool:
    return row.get("kind") == "faq" and (row.get("parts") or 1) > 1


def one_per_answer(rows: list[dict]) -> list[dict]:
    """The rows in order, each split FAQ answer once (at its best part), with every
    part found for it in `wanted`: the parts to send for it."""
    out: list[dict] = []
    seen: dict[tuple, dict] = {}
    for row in rows:
        if not split_answer(row):
            out.append(row)
            continue
        key = (row["title"], row["source_key"])
        part, parts = row["part"], row["parts"]
        wanted = set(range(1, parts + 1)) if parts <= WHOLE_PARTS else {part - 1, part, part + 1} & set(range(1, parts + 1))
        if key in seen:
            seen[key]["wanted"] |= wanted
        else:
            seen[key] = {**row, "wanted": wanted}
            out.append(seen[key])
    return out


def _body(text: str, title: str) -> list[str]:
    return (text[len(title):] if text.startswith(title) else text).strip("\n").split("\n")


def join_parts(title: str, texts: dict[int, str]) -> str:
    """The parts' text in order under one title. Neighbouring parts repeat a few
    lines (the chunker's overlap): those are kept once. A gap is marked with "...".
    """
    lines: list[str] = []
    last = None
    for part in sorted(texts):
        body = _body(texts[part], title)
        if last is not None and part == last + 1:
            k = max((k for k in range(1, min(len(lines), len(body)) + 1) if lines[-k:] == body[:k]), default=0)
            body = body[k:]
        elif last is not None:
            lines.append("...")
        lines += body
        last = part
    return f"{title}\n\n" + "\n".join(lines)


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
# Questions about decks, cabins, stateroom categories or ports are answered directly,
# with nothing to choose from.
ANSWERED_DIRECTLY = re.compile(
    r"\b(decks?|cabins?|staterooms?|suites?|categor(y|ies)|balcon(y|ies)|(home\s?)?ports?|harbou?rs?|terminals?|(dis)?embarkation)\b",
    re.IGNORECASE)
# Rules that are the same on every ship of a line: a question about a line's
# policy gets no ships to choose from, since picking one would change nothing.
LINE_WIDE = re.compile(
    r"\b(cancel\w*|refunds?|deposits?|(final )?payments?|polic(y|ies)|insurance|passports?|visas?|"
    r"travel documents?|gratuit(y|ies)|tips?|change fees?)\b", re.IGNORECASE)
# A specific sailing: a word for a trip together with a date.
_TRIP = re.compile(r"\b(sail(s|ing|ings)?|cruises?|voyages?|itinerar(y|ies)|depart(s|ing|ure|ures)?|leav(es|ing))\b", re.IGNORECASE)
_MONTH = r"(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sep(t|tember)?|oct(ober)?|nov(ember)?|dec(ember)?)"
_DATE = re.compile(rf"\b({_MONTH}\.? \d{{1,4}}|\d{{1,2}}(st|nd|rd|th)?( of)? {_MONTH}|\d{{1,4}}[/.-]\d{{1,2}}[/.-]\d{{1,4}})\b", re.IGNORECASE)
# The only questions whose answer carries a link to the official website.
BOOKING = re.compile(r"\b(book|booking|bookings|reserve|reservations?|prices?|fares?|availability|available sailings?)\b|how much (is|are|does|do|for)\b.*\bcruises?\b", re.IGNORECASE)
# "Thanks!" after a question about Carnival is not another question about Carnival.
SMALL_TALK = set("thank thanks you so much very a lot ok okay great good nice cool perfect hi hello hey bye goodbye".split())
# Lines CruiseMate does not cover. A question naming one is offered the lines it does.
OTHER_LINES = re.compile(
    r"\b(MSC|Disney Cruises?|Cunard|Virgin Voyages|Costa (Cruises?|Crociere)|P&O|Viking (Cruises?|Ocean|River)|"
    r"Silversea|Seabourn|Regent Seven Seas|Oceania Cruises?|Azamara|Windstar|Explora Journeys|AIDA|TUI Cruises|"
    r"Marella|Fred\.? Olsen|Hurtigruten|Ponant|Star Clippers|Margaritaville at Sea|Crystal Cruises?|Celestyal)\b", re.IGNORECASE)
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

    def choices(self, text: str, on_topic: bool) -> dict | None:
        """What to offer under the answer: the cruise lines for a general question or
        one about a line CruiseMate doesn't cover, a line's ships for a question about
        that line, and nothing for a ship, decks, cabins, ports, a line-wide policy or a
        specific sailing.
        `text` may start with the previous question: it counts only when the latest
        one names nothing. `on_topic`: search found passages, so it is not a "hi"."""
        latest = text.strip().rsplit("\n", 1)[-1]
        if all(w in SMALL_TALK for w in re.findall(r"[a-z']+", latest.lower())):
            return None
        about = latest if self.find(latest) or OTHER_LINES.search(latest) else text
        named = self.find(about)
        if any(n["kind"] == "ship" for n in named):
            return None
        line = next((n["name"] for n in named if n["kind"] == "line"), None)
        other = not line and OTHER_LINES.search(about)
        if not other and (ANSWERED_DIRECTLY.search(latest) or specific_sailing(latest)):
            return None
        if not (line or other or on_topic):
            return None
        if line and LINE_WIDE.search(latest):
            return None
        names = self.ships.get(line, []) if line else self.lines
        return {"kind": "ship" if line else "line", "names": names[:MAX_CHOICES]} if names else None


def lines_named(named: list[dict]) -> list[str]:
    """The cruise lines a question is about: those it names, and those of the ships it names."""
    return list(dict.fromkeys(n["name"] for n in named if n["kind"] == "line"))


def with_lines(text: str, lines: list[str]) -> str:
    """The text to search for. A ship's FAQ answers live under its line ("Royal
    Caribbean FAQ: Beverage Packages"), and a question naming only the ship ("drinks
    on Icon of the Seas") would miss them, so the line's name goes along."""
    missing = [line for line in lines if line.lower() not in text.lower()]
    return f"{text}\n{' '.join(missing)}" if missing else text


def only_lines(rows: list[dict], lines: list[str]) -> list[dict]:
    """A question about one line keeps only that line's passages and those of no
    line: another line's drink package or cancellation rule must not answer it."""
    if len(lines) != 1:
        return rows
    return [r for r in rows if r.get("line_name") in (None, lines[0])]


def specific_sailing(question: str) -> bool:
    return bool(_TRIP.search(question) and _DATE.search(question))


def needs_link(text: str) -> bool:
    """Only a question about booking or a specific sailing links the official website."""
    latest = text.strip().rsplit("\n", 1)[-1]
    return specific_sailing(latest) or bool(BOOKING.search(latest))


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
        if self.names is None:
            async with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(NAMES_SQL)
                self.names = Names(await cur.fetchall())
        # The latest question decides the line; the previous one only when it names none.
        latest = text.strip().rsplit("\n", 1)[-1]
        lines = lines_named(self.names.find(latest)) or lines_named(self.names.find(text))
        query = with_lines(text, lines)

        started = time.monotonic()
        vector, found.embed_tokens = await self.embed(query)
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
                    "text": query, "vector": json.dumps(vector), "candidates": self.candidates, "rrf_k": RRF_K,
                    "use_vector": self.mode in ("vector", "hybrid"), "use_keyword": self.mode in ("keyword", "hybrid"),
                })
            rows = only_lines(await cur.fetchall(), lines)

            if rows:
                found.best_similarity = round(max(r["similarity"] for r in rows), 3)
            # The cutoff always uses meaning, in every mode: keyword matches on
            # common words ("hi", "help") would otherwise reach Claude.
            kept = one_per_answer([r for r in rows if r["similarity"] >= self.min_similarity])[: self.top_k]
            split = [r for r in kept if "wanted" in r]
            if split:
                await cur.execute(PARTS_SQL, {"titles": [r["title"] for r in split]})
                parts = await cur.fetchall()
                for r in split:
                    texts = {p["part"]: p["text"] for p in parts
                             if p["title"] == r["title"] and p["source_key"] == r["source_key"] and p["part"] in r["wanted"]}
                    r["text"] = join_parts(r["title"], texts or {r["part"]: r["text"]})
        found.search_ms = round((time.monotonic() - started) * 1000)
        found.chunks = [Chunk(r["id"], r["title"], r["text"], r["url"], round(r["similarity"], 3),
                              r["kind"], r["ship_name"], r["line_name"], r["line_url"]) for r in kept]
        found.named = self.names.find(text) if needs_link(text) else []
        found.choices = self.names.choices(text, on_topic=bool(found.chunks))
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
