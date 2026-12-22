"""Split the ship pages (<LINE>/Ships/<ship>.md) into chunks: cabins, dining, activities.

The files are saved from the cruise lines' websites, so three things are fixed
before splitting:

- Website leftovers (buttons, slide counters, page menus) are removed.
- Some cabins have a slogan for a heading ("A Room with a View") or lost their
  heading, which would put one cabin's size under another's name. They get the
  cabin's name back.
- Ships of one line repeat the same text. A section that is word for word the same
  on several ships is kept once, with the names of the ships it applies to.
"""

import re
from dataclasses import dataclass, field

from .chunking import MAX_TOKENS, Chunk, count_tokens, pack, stable_id
from .guides import parse

# Buttons and messages of the websites, compared as whole lines.
_LEFTOVERS = {
    "log in & book", "log in & save", "find cruises", "see ship details", "see details", "sign up for special offers",
    "go to faq", "go to faqs", "view deck plans", "find deck plans", "explore deck plans", "view menu", "see menu", "contact us",
    "we've made some updates to improve your experience.", "refresh the page to see the latest changes.",
    "help widget copy tbd", "hal home page", "do you have a question? find answers to the most common questions here.",
    "have a question? find answers to the most common questions here.",
    "find answers to guests’ most frequently asked questions.", "frequently asked questions",
    "be the first to know about exclusive cruise deals, new itineraries, and limited-time offers.",
    "get in the know about exclusive cruise deals, new itineraries, and limited-time offers.",
    "thank you for signing up", "sorry, we encountered an issue processing your request",
    "room type", "pick your room location",
}
_LEFTOVERS_PLAIN = {line.replace("’", "'") for line in _LEFTOVERS}
_SLIDE_COUNTER = re.compile(r"^\d{1,2}\s*\n\s*/\s*\n\s*\d{1,2}[ \t]*$", re.M)  # "01", "/", "10" on three lines
_PAGE_MENU = "open drop down"  # the lines after it, up to the next heading, are the page's menu
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FIELD = re.compile(r"^(Cruise line|Source):\s*(.*)$")

# Princess headings that don't say which cabin they are about.
_CABIN_SLOGANS = {
    "truly luxurious accommodations at sea": "Suite",
    "perfect for large groups": "Family Suite",
    "mini-suite with exclusive vip touches": "Reserve Collection Mini-Suite",
    "add an element of luxury to your stay": "Mini-Suite",
    "front row seat for beautiful scenery": "Balcony",
    "a room with a view": "Oceanview",
    "our most affordable option": "Interior",
    "our best value for solo travelers": "Single Stateroom",
    "for guests with limited mobility": "Wheelchair-Accessible Staterooms",
    "unparalleled service & our largest balcony": "Sky Suite",
    "cherish the view in your grand stateroom": "Grand Suite",
    "enjoy the perfect blend of comfort and exclusive sanctuary collection benefits": "Sanctuary Mini-Suite",
}

# Cabins whose heading is missing in the file: how their text starts -> the heading.
# Celebrity's names were checked against the sizes in each suite's own section; two
# suites match none of them, so they are kept apart without a name.
_UNNAMED = "Another suite (the page does not give its name)"
_LOST_HEADINGS = {
    "CEL": {
        "Unwind on another level in these two-story suites": "Edge Villa",
        "With two bedrooms, two bathrooms, and walk-in closets, you’ll have plenty of room": "Penthouse Suite",
        "Exclusively on Celebrity Reflection, this suite surrounds you": "Reflection Suite",
        "With separate living, dining, and sleeping areas, the name of this suite": "Royal Suite",
        "These airy escapes exclusive to Celebrity Reflection": "Signature Suite",
        "This spacious suite includes a separate lounge area": "Celebrity Suite",
        "We’ve combined our well-being inspired AquaClass experience": "Aqua Sky Suite",
        "Your dream vacation is on the horizon with your own private veranda": _UNNAMED,
        "We’ll keep the new views coming all vacation long": _UNNAMED,
        "As if this stylish suite weren’t enough": "Sky Suite",
    },
    "PCL": {"Enjoy not only your balcony views and luxury amenities": "Sanctuary Balcony"},
}
# Holland America's cabin guide has these as plain lines above "Spa", "Standard"...
_PLAIN_HEADING = {"HAL": re.compile(r"^(Verandah|Ocean View|Interior) Staterooms$")}

_MIN_WORDS = 5
# Overviews of the whole fleet, printed on each ship's page: they also list cabins
# that ship does not have, so their chunks must not say they apply to it.
_FLEET_WIDE = re.compile(r"\bfleet guide$|^your home oceans away from home$", re.I)
_FLEET_NOTE = "This covers the whole fleet: not every ship has it."


@dataclass
class Section:
    path: list[str]
    lines: list[str]


@dataclass
class _Group:
    path: list[str]
    lines: list[str]
    files: list[dict] = field(default_factory=list)


def _without_ship(heading: str, ship_name: str) -> str:
    """"Fine Dining on Volendam" -> "Fine Dining", so the same section has one name on every ship."""
    name = re.escape(ship_name)
    short = re.sub(rf"\s+(?:on\s+board|onboard|aboard|on)\s+{name}\b[®℠™]?", "", heading, flags=re.I)
    short = re.sub(rf"^{name}[®℠™]?\s+(?=\S)", "", short, flags=re.I)
    return short.strip() or heading


def sections(markdown: str, *, line_code: str, ship_name: str) -> tuple[str | None, list[Section]]:
    """The page's address and its cleaned sections."""
    markdown = _SLIDE_COUNTER.sub("", markdown.lstrip("\ufeff").replace("\r\n", "\n"))
    lost = _LOST_HEADINGS.get(line_code, {})
    plain = _PLAIN_HEADING.get(line_code)
    source_url = None
    out: list[str] = []
    level = 1
    heading = ""
    in_menu = False
    for raw in markdown.split("\n"):
        line = raw.strip()
        if m := _HEADING.match(line):
            in_menu = False
            level, heading = len(m.group(1)), m.group(2)
            if level > 1:
                heading = _without_ship(heading, ship_name)
                if line_code == "PCL" and (cabin := _CABIN_SLOGANS.get(heading.lower())):
                    heading = f"{cabin} ({heading})"
            out.append(f"{'#' * level} {heading}")
            continue
        if level == 1 and (m := _FIELD.match(line)):
            if m.group(1) == "Source":
                source_url = m.group(2) or None
            continue
        if line.lower() == _PAGE_MENU:
            in_menu = True
        if in_menu or line.lower().replace("’", "'") in _LEFTOVERS_PLAIN:
            continue
        if plain and plain.match(line):
            level, heading = 3, line
            line = f"### {line}"
        else:
            name = next((n for start, n in lost.items() if line.startswith(start)), None)
            if name and name.lower() not in heading.lower():
                heading = name
                out.append(f"{'#' * level} {name}")
        out.append(line)

    found = parse("\n".join(out))[1]
    headings = {h.lower() for path, _ in found for h in path}
    kept = []
    for path, lines in found:
        # A list of the page's own headings is a row of tabs, not text.
        if all(line.lower() in headings for line in lines):
            continue
        # Labels cut off from their page ("Pinnacle Class") say nothing alone.
        words = " ".join(lines).split()
        if len(words) < _MIN_WORDS and not any(c.isdigit() for w in words for c in w):
            continue
        kept.append(Section(path, lines))
    return source_url, kept



def chunks(files: list[dict], *, line_code: str, line_name: str, line_url: str | None) -> list[Chunk]:
    """All ship pages of one cruise line. Each file is {"key", "markdown", "ship"}, where
    "ship" is its row of the ships table, or None."""
    groups: dict[tuple, _Group] = {}
    for file in files:
        ship = file["ship"] or {}
        name = ship.get("name") or _title(file["markdown"]) or file["key"].rsplit("/", 1)[-1].removesuffix(".md")
        url, found = sections(file["markdown"], line_code=line_code, ship_name=name)
        page = {"key": file["key"], "name": name, "ship_id": ship.get("ship_id"), "url": url or ship.get("website") or line_url}
        for section in found:
            # The whole path counts: "Royal Suite > Services" is not "Sky Suite > Services".
            same = (tuple(h.lower() for h in section.path), tuple(section.lines))
            group = groups.setdefault(same, _Group(section.path, section.lines))
            if page not in group.files:
                group.files.append(page)

    out: list[Chunk] = []
    for (path_key, _), group in groups.items():
        names = [f["name"] for f in group.files]
        fleet_wide = any(_FLEET_WIDE.search(h) for h in group.path)
        one = group.files[0] if len(group.files) == 1 and not fleet_wide else None
        about = f"{one['name']} ({line_name})" if one else f"{line_name} ships"
        title = ": ".join([about, *([" > ".join(group.path)] if group.path else [])])
        note = _FLEET_NOTE if fleet_wide else f"Applies to: {', '.join(names)}"
        heading = title if one else f"{title}\n{note}"
        parts = pack(group.lines, max_tokens=MAX_TOKENS - count_tokens(heading) - 2)
        for i, part in enumerate(parts):
            metadata = {"cruise_line": line_name, "section_path": group.path, "part": i + 1, "parts": len(parts)}
            if fleet_wide:
                metadata["fleet_wide"] = True
            elif one:
                metadata |= {"ship_name": one["name"], "ship_id": one["ship_id"]}
            else:
                metadata |= {"ships": names, "ship_ids": [f["ship_id"] for f in group.files]}
            out.append(
                Chunk(
                    # Named after the text, not its place in the file: a heading can come twice on a page.
                    id=stable_id("ship page", line_code, *path_key, "\n".join(group.lines), i),
                    kind="ship",
                    text=f"{heading}\n\n{part}",
                    source_key=group.files[0]["key"],
                    source_url=one["url"] if one else line_url,
                    title=title,
                    line_code=line_code,
                    metadata=metadata,
                )
            )
    return out


def _title(markdown: str) -> str | None:
    m = re.search(r"^#\s+(.+?)\s*$", markdown, re.M)
    return m.group(1) if m else None
