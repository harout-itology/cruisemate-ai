"""Token counting and splitting text blocks into chunks of bounded size."""

import hashlib
import re
from dataclasses import dataclass, field
from functools import lru_cache

import tiktoken

# cl100k is close enough to the common embedding tokenizers for sizing chunks.
# The embedding model is not chosen yet; re-check sizes once it is.
ENCODING = "cl100k_base"

MAX_TOKENS = 500
OVERLAP_TOKENS = 60

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


@lru_cache(maxsize=1)
def _encoder() -> tiktoken.Encoding:
    return tiktoken.get_encoding(ENCODING)


def count_tokens(text: str) -> int:
    return len(_encoder().encode(text, disallowed_special=()))


def normalize(text: str) -> str:
    """Collapse runs of spaces and blank lines, keep single line breaks."""
    text = text.replace("\xa0", " ").replace("​", "")
    lines = (re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def stable_id(*parts: object) -> str:
    """Same inputs give the same id on every run, so re-ingesting can upsert."""
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:20]


def _hard_split(text: str, max_tokens: int) -> list[str]:
    enc = _encoder()
    ids = enc.encode(text, disallowed_special=())
    return [enc.decode(ids[i : i + max_tokens]) for i in range(0, len(ids), max_tokens)]


def _fit(block: str, max_tokens: int) -> list[str]:
    """Break one block that is too long: by sentence first, then by token count."""
    if count_tokens(block) <= max_tokens:
        return [block]
    pieces: list[str] = []
    for sentence in _SENTENCE_END.split(block):
        if count_tokens(sentence) <= max_tokens:
            pieces.append(sentence)
        else:
            pieces.extend(_hard_split(sentence, max_tokens))
    return pieces


def pack(blocks: list[str], max_tokens: int = MAX_TOKENS, overlap: int = OVERLAP_TOKENS) -> list[str]:
    """Group blocks (paragraphs, list items, rows) into chunks of at most max_tokens.

    Blocks are never cut unless one alone is too long. Each new chunk repeats the
    trailing blocks of the previous one, up to `overlap` tokens, so a sentence that
    depends on the one before it keeps its context.
    """
    pieces = [p for b in blocks if b.strip() for p in _fit(b.strip(), max_tokens)]
    chunks: list[list[str]] = []
    current: list[str] = []
    size = 0
    for piece in pieces:
        n = count_tokens(piece) + 1  # + the line break that joins it
        if current and size + n > max_tokens:
            chunks.append(current)
            carried: list[str] = []
            carried_size = 0
            for prev in reversed(current):
                m = count_tokens(prev) + 1
                if carried_size + m > overlap or carried_size + m + n > max_tokens:
                    break
                carried.insert(0, prev)
                carried_size += m
            current, size = carried, carried_size
        current.append(piece)
        size += n
    if current:
        chunks.append(current)
    return ["\n".join(c) for c in chunks]


@dataclass
class Chunk:
    """One retrievable unit. `text` is what gets embedded and shown to the model."""

    id: str
    kind: str  # faq | deck_plan | ship | port | cruise_line | about | policy | category
    text: str
    source_key: str  # S3 key of the file it came from
    source_url: str | None
    title: str
    line_code: str | None = None
    metadata: dict = field(default_factory=dict)
    tokens: int = 0

    def __post_init__(self) -> None:
        self.tokens = count_tokens(self.text)
