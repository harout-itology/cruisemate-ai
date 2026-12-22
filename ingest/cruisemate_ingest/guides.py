"""Split our own Markdown guides (about us, safety and security, stateroom
categories) into chunks.

Each file starts with a small header between --- lines (source_url and so on),
then has one # title and a ## heading per topic. Each topic becomes a chunk;
one too long for a chunk is split into parts.
"""

import re

from .chunking import MAX_TOKENS, Chunk, count_tokens, normalize, pack, stable_id

# End of the file name -> (chunk kind, name used in titles).
TYPES = {
    "about-us": ("about", "About Us"),
    "safety-security": ("policy", "Safety and Security"),
    "staterooms": ("category", "Stateroom Categories"),
}

_HEADER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_FIELD = re.compile(r"^(\w+):[ \t]*(\S.*)$", re.M)
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def parse(markdown: str) -> tuple[dict[str, str], list[tuple[list[str], list[str]]]]:
    """The header's fields, and each section as (headings above it, its lines).
    The # title is left out of the headings: chunk titles already say it."""
    markdown = markdown.lstrip("\ufeff").replace("\r\n", "\n")
    fields: dict[str, str] = {}
    if m := _HEADER.match(markdown):
        fields = {k: v.strip().strip("\"'") for k, v in _FIELD.findall(m.group(1))}
        markdown = markdown[m.end():]

    sections: list[tuple[list[str], list[str]]] = []
    stack: list[tuple[int, str]] = []
    lines: list[str] = []

    def close() -> None:
        if lines:
            sections.append(([text for level, text in stack if level > 1], list(lines)))
        lines.clear()

    for raw in markdown.split("\n"):
        if m := _HEADING.match(raw):
            close()
            level = len(m.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, m.group(2)))
        elif line := normalize(raw):
            lines.append(line)
    close()
    return fields, sections


def chunks(markdown: str, *, doc_type: str, source_key: str, line_code: str, line_name: str, fallback_url: str | None) -> list[Chunk]:
    kind, label = TYPES[doc_type]
    fields, sections = parse(markdown)
    # The stateroom files repeat the line's name in every heading, sometimes with a
    # short form ("Norwegian Cruise Line (NCL) – Prima class – Suites"). The title
    # already starts with the line's name, so the repeat is dropped from headings.
    line_prefix = re.compile(rf"^{re.escape(line_name)}(?:\s*\([^)]*\))?\s*[–—-]\s*", re.IGNORECASE)
    out: list[Chunk] = []
    for path, lines in sections:
        headings = [line_prefix.sub("", h) or h for h in path]
        title = ": ".join([f"{line_name} {label}", *([" > ".join(headings)] if path else [])])
        # The title is part of every chunk, so it counts against the size limit.
        parts = pack(lines, max_tokens=MAX_TOKENS - count_tokens(title) - 2)
        for i, part in enumerate(parts):
            metadata = {"cruise_line": line_name, "section_path": path, "part": i + 1, "parts": len(parts)}
            if "retrieved" in fields:
                metadata["retrieved"] = fields["retrieved"]
            out.append(
                Chunk(
                    id=stable_id(source_key, " > ".join(path), i),
                    kind=kind,
                    text=f"{title}\n\n{part}",
                    source_key=source_key,
                    source_url=fields.get("source_url") or fallback_url,
                    title=title,
                    line_code=line_code,
                    metadata=metadata,
                )
            )
    return out
