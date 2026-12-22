"""Split a saved cruise-line FAQ page into question sections, then into chunks.

The six pages use different markup, so this reads structure, not site-specific
classes: headings (h1-h6), <summary>, accordion titles and bold questions start
a section; the text after them is its answer. Each section keeps the trail of
headings above it ("Eating & Drinks > What are my dining options?").
"""

import re
from collections import Counter
from dataclasses import dataclass

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from .chunking import MAX_TOKENS, Chunk, count_tokens, normalize, pack, stable_id

# Removed before reading. Buttons are kept: some accordions put the question in one.
_DROP_TAGS = [
    "script", "style", "noscript", "svg", "img", "picture", "video", "audio",
    "iframe", "template", "nav", "footer", "form", "select", "input", "textarea",
]
_DROP_ATTR = re.compile(r"cookie|onetrust|consent|skip-?link|breadcrumb|newsletter|badge", re.I)

_BLOCK = {
    "address", "article", "aside", "blockquote", "body", "dd", "details", "div",
    "dl", "dt", "fieldset", "figcaption", "figure", "h1", "h2", "h3", "h4", "h5",
    "h6", "header", "hr", "li", "main", "ol", "p", "pre", "section", "summary",
    "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}
_HEADING_LEVEL = {f"h{i}": i for i in range(1, 7)}
QUESTION_LEVEL = 7  # below h6: a question sits under every real heading

# Lines that are page furniture, not content.
_NOISE = re.compile(
    r"^(watch video|back to top|read more|learn more|see more|show more|view all|"
    r"expand all|collapse all|close|menu|print|share|yes|no|was this helpful\??|\d+ faqs)$",
    re.I,
)
_LIST_NUMBER = re.compile(r"^\(?\d{1,3}[.)]\s+")


@dataclass
class Section:
    path: list[str]
    blocks: list[str]


def _is_block(tag: Tag) -> bool:
    return tag.name in _BLOCK


def _has_block_child(tag: Tag) -> bool:
    return any(isinstance(d, Tag) and _is_block(d) for d in tag.descendants)


def _in(string: NavigableString, names: set[str], stop: Tag) -> bool:
    for parent in string.parents:
        if parent is stop:
            return False
        if parent.name in names:
            return True
    return False


def _strings(tag: Tag) -> list[NavigableString]:
    return [s for s in tag.find_all(string=True) if not isinstance(s, Comment) and s.strip()]


_BR = "\u2028"  # stands in for <br> while other line breaks are collapsed


def _flat(text: str) -> str:
    """Read text the way a browser shows it: line breaks in the HTML source are
    spaces, and only <br> starts a new line."""
    return normalize("\n".join(" ".join(part.split()) for part in text.split(_BR)))


def _text(tag: Tag) -> str:
    return _flat(tag.get_text(" "))


def _bold_lead(tag: Tag) -> str:
    """The bold text a block starts with, if any."""
    lead = []
    for s in _strings(tag):
        if not _in(s, {"b", "strong"}, tag):
            break
        lead.append(str(s))
    return _flat(" ".join(lead))


def _clean_heading(text: str) -> str:
    text = _LIST_NUMBER.sub("", text.strip())
    return re.sub(r"^(question|q)\s*[:.]\s*", "", text, flags=re.I).strip()


def _is_accordion_title(tag: Tag) -> bool:
    classes = " ".join(tag.get("class", []))
    return bool(re.search(r"accordion__(item-)?(title|button|header)\b", classes))


def _span(cell: Tag, attr: str) -> int:
    try:
        return max(1, min(int(cell.get(attr, 1)), 100))
    except (TypeError, ValueError):
        return 1


class _Reader:
    """Walks the page in document order and records headings and text blocks."""

    def __init__(self) -> None:
        self.events: list[tuple[int, str]] = []  # (heading level, text) or (0, body text)
        self._inline: list[str] = []
        # Cells that span rows, per table: column -> (text, rows still to fill).
        self._spans: dict[int, dict[int, tuple[str, int]]] = {}

    def row(self, tr: Tag) -> str:
        """A table row's cells joined with " | ". A cell spanning several rows
        (rowspan) is repeated in each of them, so every row keeps its whole
        condition: "1–4 nights | 74–61 days | 50%", not "74–61 days | 50%"."""
        spans = self._spans.setdefault(id(tr.find_parent("table")), {})
        cells = iter(tr.find_all(["td", "th"], recursive=False) or tr.find_all(["td", "th"]))
        texts: list[str] = []
        col = 0
        while True:
            if col in spans:
                text, left = spans.pop(col)
                if left > 1:
                    spans[col] = (text, left - 1)
                texts.append(text)
                col += 1
                continue
            cell = next(cells, None)
            if cell is None:
                break
            text = _text(cell)
            texts.append(text)
            if (rows := _span(cell, "rowspan")) > 1:
                for c in range(col, col + _span(cell, "colspan")):
                    spans[c] = (text if c == col else "", rows - 1)
            col += _span(cell, "colspan")
        return " | ".join(t for t in texts if t)

    def heading(self, level: int, text: str) -> None:
        text = _clean_heading(text)
        if text and not _NOISE.match(text):
            self.events.append((level, text))

    def body(self, text: str) -> None:
        """Takes text already read with _text or _flat."""
        text = normalize(text)
        if text and not _NOISE.match(text):
            self.events.append((0, text))

    def flush(self) -> None:
        if self._inline:
            self.body(_flat(" ".join(self._inline)))
            self._inline = []

    def leaf(self, tag: Tag) -> None:
        """A block with no blocks inside: one paragraph, list item or table row."""
        strings = _strings(tag)
        if not strings:
            return
        # Only links (a table of contents, a "View form" button): not content.
        if all(_in(s, {"a"}, tag) for s in strings):
            return
        text = _text(tag)
        lead = _bold_lead(tag)
        if lead and lead == text and len(text) <= 250 and text.endswith("?"):
            self.heading(QUESTION_LEVEL, text)
            return
        if lead and lead != text and lead.endswith("?") and len(lead) <= 250:
            self.heading(QUESTION_LEVEL, lead)
            text = normalize(text[len(lead):]) if text.startswith(lead) else text
        if tag.name == "li":
            text = "- " + text
        self.body(text)

    def visit(self, node: Tag) -> None:
        for child in node.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                if child.strip():
                    self._inline.append(str(child))
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name
            if name in _HEADING_LEVEL or name == "summary" or _is_accordion_title(child):
                self.flush()
                level = _HEADING_LEVEL.get(name, QUESTION_LEVEL)
                self.heading(level, _text(child))
            elif name == "tr":
                self.flush()
                self.body(self.row(child))
            elif _is_block(child):
                self.flush()
                if _has_block_child(child):
                    self.visit(child)
                    self.flush()
                else:
                    self.leaf(child)
            elif _has_block_child(child):
                # An inline wrapper (a link around a card) holding blocks.
                self.flush()
                self.visit(child)
                self.flush()
            else:
                text = child.get_text(" ")
                if text.strip():
                    self._inline.append(text)


def _clean_soup(soup: BeautifulSoup) -> None:
    for tag in soup(_DROP_TAGS):
        tag.decompose()
    for br in soup("br"):
        br.replace_with(_BR)
    for tag in soup.find_all(True):
        if tag.decomposed or tag.attrs is None:
            continue
        marker = " ".join([tag.get("id") or "", *tag.get("class", []), tag.get("role") or ""])
        if tag.name not in ("html", "body", "main") and _DROP_ATTR.search(marker):
            tag.decompose()


def page_url(soup: BeautifulSoup) -> str | None:
    link = soup.find("link", rel="canonical")
    if link and link.get("href", "").startswith("http"):
        return link["href"]
    og = soup.find("meta", property="og:url")
    if og and og.get("content", "").startswith("http"):
        return og["content"]
    return None


def sections(html: str) -> tuple[list[Section], str | None]:
    """Read the page into sections. Returns them and the page's own URL, if it states one."""
    # html.parser keeps nesting as written; lxml moves a <p> out of an <h3>
    # (NCL puts every question there) and leaves the heading empty.
    soup = BeautifulSoup(html, "html.parser")
    url = page_url(soup)
    _clean_soup(soup)
    root = soup.find("main") or soup.body or soup
    reader = _Reader()
    reader.visit(root)
    reader.flush()

    out: list[Section] = []
    stack: list[tuple[int, str]] = []
    blocks: list[str] = []

    def close() -> None:
        if blocks and stack:
            out.append(Section([t for _, t in stack], list(blocks)))
        blocks.clear()

    for level, text in reader.events:
        if level:
            close()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, text))
        else:
            blocks.append(text)
    close()
    return out, url


def chunks(html: str, *, source_key: str, line_code: str, line_name: str, fallback_url: str | None) -> list[Chunk]:
    found, url = sections(html)
    url = url or fallback_url
    out: list[Chunk] = []
    seen: set[str] = set()
    occurrences: Counter[str] = Counter()  # the same heading trail can hold different answers
    for section in found:
        # Saved pages repeat blocks ("Trending questions" lists the same answers again).
        body_key = section.path[-1].lower() + "\n" + "\n".join(section.blocks)
        if body_key in seen:
            continue
        seen.add(body_key)
        path = section.path
        occurrences[" > ".join(path)] += 1
        title = f"{line_name} FAQ: " + " > ".join(path)
        # The title is part of every chunk, so it counts against the size limit.
        parts = pack(section.blocks, max_tokens=MAX_TOKENS - count_tokens(title) - 2)
        for i, part in enumerate(parts):
            text = f"{title}\n\n{part}"
            if len(part) < 25:  # a heading with a stray word under it
                continue
            out.append(
                Chunk(
                    id=stable_id(source_key, " > ".join(path), occurrences[" > ".join(path)], i),
                    kind="faq",
                    text=text,
                    source_key=source_key,
                    source_url=url,
                    title=title,
                    line_code=line_code,
                    metadata={
                        "cruise_line": line_name,
                        "section_path": path,
                        "question": path[-1],
                        "part": i + 1,
                        "parts": len(parts),
                    },
                )
            )
    return out
