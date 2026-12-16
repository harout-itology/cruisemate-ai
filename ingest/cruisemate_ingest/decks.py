"""Turn a ship's deck-plan PDF into one chunk per page (usually one deck).

What the text layer holds depends on the cruise line: stateroom numbers, deck
names, venue labels, ship facts and stateroom legends. Some PDFs (all of NCL's)
draw everything as vector graphics, so there is no text to take.

Each page becomes a chunk: a heading (ship, line, deck), its text reflowed into
paragraphs, and a one-line stateroom summary. The staterooms themselves go to a
table (one row per cabin), because "which deck is cabin 8234 on?" needs an exact
lookup, and number lists embed poorly.
"""

import io
import logging
import re
from collections import Counter

from pypdf import PdfReader

from .chunking import MAX_TOKENS, Chunk, count_tokens, normalize, pack, stable_id

log = logging.getLogger(__name__)

# "Adventure of the Seas — Deck 3 Page 2 of 14": a footer added when the PDF was made.
_FOOTER = re.compile(r"^.{0,80}?\s[—–-]\s*Deck\s+\S+\s+Page\s+\d+\s+of\s+\d+$", re.I)
_PAGE_OF = re.compile(r"\bPage\s+\d+\s+of\s+\d+\b", re.I)
_DECK = re.compile(r"\bDECK\s*(\d{1,2})\b", re.I)
# A stateroom number: 3 to 5 digits, maybe a category prefix (L101, VB6002, I-8033).
_CABIN = re.compile(r"(?<![\w.,$/-])([A-Z]{0,2})-?(\d{3,5})(?![\w.%/-])")
_STUCK = re.compile(r"(?<=\d)(?=[A-Z]{1,2}-?\d)")  # "L109L110" -> "L109 L110"
# Two neighbouring cabins printed with no space: "52015202" -> "5201 5202",
# "1262612630" -> "12626 12630". Split only when both halves start like the
# same deck, so phone numbers and other long numbers stay whole.
_STUCK_DIGITS = re.compile(r"(?<![\d.,/-])(\d)(\d{3})(\1\d{3})(?![\d.,/%-])|(?<![\d.,/-])(\d\d)(\d{3})(\4\d{3})(?![\d.,/%-])")


def _split_stuck_digits(line: str) -> str:
    def split(m: re.Match) -> str:
        if m.group(1):
            return f"{m.group(1)}{m.group(2)} {m.group(3)}"
        return f"{m.group(4)}{m.group(5)} {m.group(6)}"

    return _STUCK_DIGITS.sub(split, line)
_CABIN_SEPARATORS = re.compile(r"[\s,&;]+")
# Map symbols: elevators (E), restrooms (M, W, MW), category codes, bullets.
_SYMBOLS = re.compile(r"^(?:[A-Z]{1,2}|[^\w\s]+|\d{1,2})(?:\s+(?:[A-Z]{1,2}|[^\w\s]+|\d{1,2}))*$")
_SENTENCE_END = re.compile(r"[.!?:;)]$")
_MIN_BODY = 20  # characters; less than this is only a page title


def _cabin_line(line: str) -> list[str] | None:
    """The stateroom numbers on a line made only of them, or None for any other line."""
    line = _split_stuck_digits(_STUCK.sub(" ", line))
    found = [prefix + digits for prefix, digits in _CABIN.findall(line)]
    if not found:
        return None
    rest = _CABIN_SEPARATORS.sub("", _CABIN.sub("", line))
    return found if len(rest) <= 2 else None


def _paragraphs(lines: list[str]) -> list[str]:
    """Rejoin lines the PDF wrapped. Short labels (venue names) are kept together on one line."""
    out: list[str] = []
    labels: list[str] = []
    for line in lines:
        short = len(line) <= 30 and not _SENTENCE_END.search(line)
        if short:
            labels.append(line)
            continue
        if labels:
            out.append(" · ".join(labels))
            labels = []
        # A long line that stops mid-sentence was wrapped: the next line continues it.
        if out and len(out[-1]) >= 35 and not _SENTENCE_END.search(out[-1]) and " · " not in out[-1]:
            out[-1] = f"{out[-1]} {line}"
        else:
            out.append(line)
    if labels:
        out.append(" · ".join(labels))
    return out


def _decks(lines: list[str]) -> list[int]:
    found: list[int] = []
    for line in lines:
        for m in _DECK.finditer(line):
            n = int(m.group(1))
            if n not in found:
                found.append(n)
    return found


def _sort_cabins(cabins: set[str]) -> list[str]:
    return sorted(cabins, key=lambda c: (int(re.sub(r"\D", "", c)), c))


def _read_pages(reader: PdfReader, source_key: str) -> list[list[str]]:
    pages = []
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception as exc:  # one damaged page must not stop the whole PDF
            log.warning("%s: could not read a page: %s", source_key, exc)
            text = ""
        pages.append(normalize(text).split("\n") if text.strip() else [])
    return pages


def _summary(label: str, cabins: list[str]) -> str:
    if len(cabins) == 1:
        return f"{label}: 1 ({cabins[0]})."
    return f"{label}: {len(cabins)}, numbered {cabins[0]} to {cabins[-1]}."


def chunks(pdf: bytes, *, source_key: str, line_code: str, line_name: str, ship: dict | None) -> tuple[list[Chunk], list[dict], dict]:
    """Returns the chunks, one row per stateroom, and counts of pages read and pages with no usable text."""
    reader = PdfReader(io.BytesIO(pdf))
    title = reader.metadata.get("/Title") if reader.metadata else None
    ship = ship or {}
    ship_name = ship.get("name") or _ship_from_title(title) or source_key.rsplit("/", 1)[-1]

    pages = []
    for lines in _read_pages(reader, source_key):
        cabins: set[str] = set()
        text: list[str] = []
        for line in lines:
            if _FOOTER.match(line):
                continue
            line = _PAGE_OF.sub("", line).strip()
            if (found := _cabin_line(line)) is not None:
                cabins.update(found)
            elif line and not _SYMBOLS.match(line):
                text.append(line)
        pages.append((_decks(lines), _paragraphs(text), cabins))

    # Legends, notes and stateroom indexes printed on most pages belong to the
    # ship, not to one deck: keep them once, on the first page they appear.
    many = lambda n: len(pages) >= 3 and n >= len(pages) / 2  # noqa: E731
    counts = Counter(p for _, paragraphs, _ in pages for p in set(paragraphs))
    repeated = {p for p, n in counts.items() if many(n) and len(p) > 20}
    cabin_counts = Counter(c for _, _, cabins in pages for c in cabins)
    ship_wide = {c for c, n in cabin_counts.items() if many(n)}

    out: list[Chunk] = []
    cabin_rows: list[dict] = []
    skipped = 0
    shown: set[str] = set()
    for number, (decks, paragraphs, cabins) in enumerate(pages, start=1):
        body = []
        for p in paragraphs:
            if p in repeated:
                if p in shown:
                    continue
                shown.add(p)
            body.append(p)
        own = _sort_cabins(cabins - ship_wide)
        deck = decks[0] if len(decks) == 1 else None
        if own:
            body.append(_summary("Staterooms on this deck", own))
        # page_deck is the deck the page is labelled with, not proof the cabin is on
        # it: HAL deck pages also list cabins of other decks.
        cabin_rows += [{"cabin": c, "page_deck": deck, "page": number, "listed_on": "deck page"} for c in own]
        if ship_wide and cabins & ship_wide and "index" not in shown:
            shown.add("index")
            index = _sort_cabins(ship_wide)
            body.append(_summary("Staterooms in the ship's index", index))
            cabin_rows += [{"cabin": c, "page_deck": None, "page": number, "listed_on": "ship index"} for c in index]
        if sum(len(b) for b in body) < _MIN_BODY:
            skipped += 1
            continue

        where = f"Deck {decks[0]}" if len(decks) == 1 else f"page {number} of {len(pages)}"
        heading = f"{ship_name} ({line_name}) deck plan, {where}"
        parts = pack(body, max_tokens=MAX_TOKENS - count_tokens(heading) - 2)
        for i, part in enumerate(parts):
            out.append(
                Chunk(
                    id=stable_id(source_key, number, i),
                    kind="deck_plan",
                    text=f"{heading}\n\n{part}",
                    source_key=source_key,
                    source_url=ship.get("website") or None,
                    title=heading,
                    line_code=line_code,
                    metadata={
                        "cruise_line": line_name,
                        "ship_name": ship_name,
                        "ship_id": ship.get("ship_id"),
                        "page": number,
                        "pages": len(pages),
                        "decks": decks,
                        "staterooms": len(own),
                        "part": i + 1,
                        "parts": len(parts),
                    },
                )
            )
    shared = {"ship_name": ship_name, "ship_id": ship.get("ship_id"), "line_code": line_code, "source_key": source_key}
    cabin_rows = [{**shared, **row} for row in cabin_rows]
    return out, cabin_rows, {"pages": len(pages), "pages_without_text": skipped, "staterooms": len(cabin_rows)}


def _ship_from_title(title: str | None) -> str | None:
    if not title:
        return None
    name = re.split(r"\s+(?:Standard and Accessible\s+)?Deck Plans", title, maxsplit=1, flags=re.I)[0]
    return name.strip(" |") or None
