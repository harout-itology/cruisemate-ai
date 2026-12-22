"""Split the port files (<LINE>/ports-<line>.json) into chunks: a port guide and its shore excursions.

Each file is {"line", "base", "ports": [...]} saved from one cruise line's website,
and each line names its fields differently (see _FIELDS). The values were picked
out of the pages automatically, so they are cleaned first:

- Names from web addresses ("le-havre-paris") and page titles ("Cruises to
  Adelaide, Australia") become port names. A name from a web address takes the
  spelling another line's file or Cruise-Ports.csv gives it ("acajutla-el-salvador"
  -> "Acajutla, El Salvador"), else its words ("le-havre-paris" -> "Le Havre Paris").
- The same port listed twice (a "cruise to" and a "shore excursions" page, or a
  "cruise from" and a "cruise to" page) becomes one port.
- The lists of names found in a page's text ("Royal BC Museum. Admire") are cut back
  to the name, and go under "Places named on the page" so they are not read as a
  list of sights.
- "tender": false only means the page did not mention a tender, so it is never
  turned into "ships dock here".

Each port of each line gets a chunk, even when the page gave only its name,
so "Does Carnival go to Haugesund?" finds it. Its shore excursions share that chunk
when they fit, and get chunks of their own when they do not.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import unquote

from .chunking import MAX_TOKENS, Chunk, count_tokens, normalize, pack, stable_id

# The short keys of each line's file -> what they hold.
_FIELDS = {
    "CCL": {"x": "excursions"},
    "PCL": {"x": "excursions"},
    "CEL": {"cur": "currency", "tip": "tipping", "modes": "transport", "dist": "distance", "tender": "tender",
            "dockp": "near_dock", "sights": "sights", "todo": "things_to_do",
            "intro": "named", "sp": "named", "culture": "named", "food": "named", "shop": "named"},
    "HAL": {"x": "excursions", "tags": "known_for", "tender": "tender", "p": "named"},
    "NCL": {"port": "port", "dock": "dock", "lang": "languages", "tz": "time_zone", "cur": "currency",
            "food": "food", "tags": "known_for", "p": "named"},
    "RCC": {"l": "languages", "c": "currency", "h": "highlights", "x": "excursions", "xn": "excursions_total", "p": "named"},
}

# Page titles of Celebrity's port pages around the port's name.
_TITLE_START = re.compile(
    r"^(?:tabs view |introducing |best )?(?:(?:alaska|canadian rockies) )?"
    r"(?:cruises?|cruisetours?)(?: to & from| to| from| through| past| across)?(?: the)?\s+", re.I)
_TITLE_END = re.compile(r"\s+(?:cruises?|(?:cruise )?port guide(?: for your port day)?)$", re.I)
_NOT_A_PORT = {"test", "cruise departure ports"}
_DEPARTS = re.compile(r"^cruises? (?:to & )?from\b", re.I)

_LANGUAGES = set("""
afrikaans albanian arabic bahasa bislama bulgarian cantonese catalan creole croatian czech danish dutch english
estonian faroese fijian filipino finnish french gaelic georgian german greek greenlandic hawaiian hebrew hindi
hungarian icelandic indonesian irish italian japanese khmer korean latvian lithuanian malagasy malay maltese
mandarin maori māori montenegrin norwegian papiamento polish portuguese romanian russian samoan serbian sinhala
slovenian spanish swahili swedish tagalog tahitian tamil thai tongan turkish ukrainian vietnamese welsh xhosa zulu
""".split())
_DOCK = [  # NCL's "dock" values, checked in this order
    (re.compile(r"dock.*anchor|anchor.*dock", re.I), "Ships dock or anchor offshore, depending on the call."),
    (re.compile(r"anchor|tender", re.I), "Ships anchor offshore; guests go ashore by tender boat."),
    (re.compile(r"^(?:dock|berth)$", re.I), "Ships dock at the pier."),
]
_TENDER = "Ships anchor offshore; guests go ashore by tender boat."
_REGION = re.compile(r"/(?:cruise-to|cruise-destinations)/([a-z-]+?)-cruises/")
_MAX_CUT = 110  # NCL's currency text was cut at this length
# Words of the sentence a name was picked out of: "Explore Kenai Fjords" -> "Kenai Fjords".
_LEADING = re.compile(r"^(?:explore|visit|stroll|meet|shopping|during|near|off|on|at|in|one of|try|find|discover|enjoy|head to|take|see|the)\s+", re.I)


@dataclass
class Port:
    name: str
    urls: list[str] = field(default_factory=list)
    facts: dict = field(default_factory=dict)  # field -> str | list[str] | bool
    excursions: list[str] = field(default_factory=list)
    departs: bool = False


def _fold(name: str) -> str:
    """"Ålesund, Norway" and "Alesund, Norway" are the same port."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", plain.lower()).strip()


def _from_slug(slug: str) -> str:
    return " ".join(w.capitalize() for w in slug.split("-") if w)


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _unique(items) -> list[str]:
    seen, out = set(), []
    for item in items:
        key = _fold(item)
        if item and key and key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _name(raw: dict, line_code: str, names: dict[str, str]) -> str | None:
    if line_code == "CEL":
        title = normalize(raw.get("t") or "")
        name = _TITLE_END.sub("", _TITLE_START.sub("", title)).strip(" ,")
        if not name:
            name = _from_slug(raw["u"].rstrip("/").rsplit("/", 1)[-1])
        if name.isupper():
            name = name.title()
    else:
        name = normalize(raw.get("n") or "")
        if line_code in ("CCL", "PCL"):  # names from web addresses
            name = _from_slug(name)
            name = names.get(_fold(name), name)
    return None if name.lower() in _NOT_A_PORT else name or None


def _clean_named(items: list[str], port_name: str) -> list[str]:
    """Names picked out of the page's text: "Royal BC Museum. Admire" -> "Royal BC Museum"."""
    own = set(_fold(port_name).split())
    out = []
    for item in items:
        item = re.split(r"\.\s|\s+See Itineraries\b", item)[0]
        item = re.sub(r"\s+Skip$", "", item)
        item = re.sub(r"[’']s$", "", item).strip(" .,")
        while (shorter := _LEADING.sub("", item)) != item and len(shorter) >= 4:
            item = shorter
        # Drop the port's own name and country, and lone short words.
        if len(item) < 4 or set(_fold(item).split()) <= own:
            continue
        out.append(item)
    return _unique(out)


def _currency(text: str) -> str:
    """NCL's currency text was cut mid-word: keep its last whole sentence or word."""
    text = normalize(text)
    if len(text) < _MAX_CUT or text[-1] in ".!?)":
        return text
    if (end := text.rfind(". ")) > 0:
        return text[: end + 1]
    return text.rsplit(" ", 1)[0] + "…"


def _excursion(item) -> str:
    if isinstance(item, dict):  # Royal Caribbean: {"t": title, "d": duration, "a": activity level}
        details = ", ".join(x for x in (item.get("d"), f"{item['a'].lower()} activity" if item.get("a") else None) if x)
        return f"{item['t']} ({details})" if details else item["t"]
    return _sentence(normalize(unquote(item)))  # Carnival and Princess give lower-case web addresses


def _merge(port: Port, raw: dict, fields: dict, base: str) -> None:
    url = base + raw["u"]
    if url not in port.urls:
        # The page with the most details first: it becomes the chunk's link.
        details = any(v not in (None, "", [], False) for k, v in raw.items() if k not in ("u", "n", "t"))
        port.urls.insert(0, url) if details else port.urls.append(url)
    if "/cruise-from/" in raw["u"] or _DEPARTS.search(raw.get("t") or ""):
        port.departs = True
    if m := _REGION.search(raw["u"]):
        if m.group(1) not in ("grand-voyages", "europe"):
            port.facts.setdefault("region", _from_slug(m.group(1)).replace(" New ", " & New ", 1))
    for key, name in fields.items():
        value = raw.get(key)
        if value in (None, "", [], False):
            continue
        if name == "excursions":
            port.excursions = _unique([*port.excursions, *(_excursion(v) for v in value)])
        elif isinstance(value, list):
            port.facts[name] = _unique([*port.facts.get(name, []), *(normalize(v) for v in value)])
        elif name == "port":  # Norwegian: "Port of Cozumel - Mexico", sometimes just "Your"
            value = re.sub(r"\s*\bYour$", "", normalize(value)).rstrip(".")
            if len(value) >= 4:
                port.facts.setdefault(name, value)
        else:
            port.facts.setdefault(name, value if isinstance(value, bool) else normalize(value))


def ports(data: dict, *, line_code: str, names: dict[str, str] | None = None) -> list[Port]:
    """The file's ports, one per name, in the file's order. `names`: well-written port
    names by their folded form, for the lines whose names come from web addresses."""
    fields = _FIELDS.get(line_code, {})
    base = (data.get("base") or "").rstrip("/")
    found: dict[str, Port] = {}
    for raw in data.get("ports", []):
        name = _name(raw, line_code, names or {})
        if name:
            _merge(found.setdefault(_fold(name), Port(name)), raw, fields, base)

    # Norwegian lists shore excursions apart, by a port name that is not always
    # written as on the port's page: "Rome (Civitavecchia), Italy" is the page's
    # "Civitavecchia (Rome), Italy", "Victoria, British Columbia" its "Victoria,
    # British Columbia - Canada".
    for exc in data.get("exc", []):
        key = _fold(exc["n"])
        if key not in found:
            words = set(key.split())
            same = [k for k in found if set(k.split()) == words] or [k for k in found if words < set(k.split())]
            key = same[0] if len(same) == 1 else key
        port = found.setdefault(key, Port(normalize(exc["n"])))
        if not port.urls:
            port.urls.append(base + exc["u"])
        port.excursions = _unique([*port.excursions, *(_excursion(v) for v in exc.get("x", []))])
    return list(found.values())


def _guide_lines(port: Port, line_name: str) -> list[str]:
    f = port.facts
    lines = []
    if port.departs:
        lines.append(f"{line_name} cruises depart from here.")
    if f.get("port") and _fold(f["port"]).removeprefix("port of ") != _fold(port.name):
        lines.append(f"Port: {f['port'].rstrip('.')}")
    if f.get("region"):
        lines.append(f"Cruise region: {f['region']}")
    if dock := next((text for pattern, text in _DOCK if pattern.search(f.get("dock", ""))), None):
        lines.append(dock)
    elif f.get("tender"):
        lines.append(_TENDER)
    if f.get("near_dock"):
        lines.append(f"Near the dock: {', '.join(f['near_dock'])}")
    if f.get("distance"):
        lines.append(f"Distance into town: {'; '.join(f['distance'])}")
    if f.get("transport"):
        lines.append(f"Getting around: {', '.join(f['transport'])}")
    languages = [l for l in f.get("languages", []) if _fold(l) in _LANGUAGES] if isinstance(f.get("languages"), list) \
        else [f["languages"]] if f.get("languages") else []
    if languages := _unique(languages):
        lines.append(f"Language: {', '.join(languages)}")
    if f.get("currency"):
        cur = f["currency"]
        lines.append(f"Currency: {', '.join(cur) if isinstance(cur, list) else _currency(cur)}")
    if f.get("tipping"):
        lines.append(f"Tipping: {', '.join(f['tipping'])}")
    if f.get("time_zone"):
        lines.append(f"Time zone: {f['time_zone']}")
    if f.get("known_for"):
        lines.append(f"Known for: {', '.join(f['known_for'])}")
    if f.get("food"):
        lines.append(f"Local food: {', '.join(x.rstrip('?') for x in f['food'])}")
    if f.get("sights"):
        lines.append(f"Top sights: {'; '.join(f['sights'])}")
    if f.get("things_to_do"):
        lines.append(f"Things to do: {'; '.join(f['things_to_do'])}")
    if f.get("highlights"):
        lines.append(f"Highlights: {'; '.join(f['highlights'])}")
    if named := _clean_named(f.get("named", []), port.name):
        lines.append(f"Places named on the page: {', '.join(named)}")
    if port.excursions:
        total = f.get("excursions_total")  # Royal Caribbean shows the first 9
        more = f" ({total} in all)" if total and total.isdigit() and int(total) > len(port.excursions) else ""
        lines.append(f"Shore excursions: {len(port.excursions)} listed{more}.")
    if not lines:
        lines.append(f"{line_name} lists {port.name} among its ports; the page gives no other details.")
    return lines


def known_names(files: dict[str, dict], more: list[str]) -> dict[str, str]:
    """Well-written port names by their folded form: those of the lines whose files
    write them properly (line code -> file), then `more` (Cruise-Ports.csv)."""
    out: dict[str, str] = {}
    towns: dict[str, set[str]] = {}  # "haugesund" -> {"Haugesund, Norway"}, by folded names
    for code, data in files.items():
        if code not in ("CCL", "PCL"):
            for port in ports(data, line_code=code):
                out.setdefault(_fold(port.name), port.name)
                towns.setdefault(_fold(port.name.split(",")[0]), set()).add(_fold(port.name))
    for name in more:
        out.setdefault(_fold(name), name)
    # A bare town takes the full name only when all ports of that town are in one
    # country: "Adelaide" -> "Adelaide, Australia", but "Victoria" (Canada or
    # Seychelles) stays as it is. Cruise-Ports.csv lists every port in the world, so
    # it is used for whole names only.
    for town, full in towns.items():
        if len({_country(f) for f in full}) == 1:
            out.setdefault(town, out[min(full, key=len)])
    return out


def _country(folded: str) -> str:
    """The last word of a folded name: "victoria british columbia canada" -> "canada"."""
    return folded.rsplit(" ", 1)[-1]


def chunks(data: dict, *, source_key: str, line_code: str, line_name: str, names: dict[str, str] | None = None) -> list[Chunk]:
    """A port's guide and its shore excursions make one chunk when they fit, else
    the guide and the excursions are chunked apart."""
    out: list[Chunk] = []
    for port in ports(data, line_code=line_code, names=names):
        url = port.urls[0] if port.urls else None
        base = {"cruise_line": line_name, "port_name": port.name, "urls": port.urls}
        if port.facts.get("known_for"):
            base["known_for"] = port.facts["known_for"]
        guide = _guide_lines(port, line_name)
        trips = [f"- {x}" for x in port.excursions]
        whole = f"{port.name} ({line_name} port)\n\n" + "\n".join([*guide, *trips])
        if count_tokens(whole) <= MAX_TOKENS:
            sections = [("Port guide", [*guide, *trips])]
        else:
            sections = [("Port guide", guide), ("Shore excursions", trips)]
        for section, lines in sections:
            title = f"{port.name} ({line_name} port)" + (f": {section}" if len(sections) > 1 else "")
            parts = pack(lines, max_tokens=MAX_TOKENS - count_tokens(title) - 2)
            for i, part in enumerate(parts):
                out.append(
                    Chunk(
                        id=stable_id("port", line_code, _fold(port.name), section, i),
                        kind="port",
                        text=f"{title}\n\n{part}",
                        source_key=source_key,
                        source_url=url,
                        title=title,
                        line_code=line_code,
                        metadata={**base, "section_path": [section], "part": i + 1, "parts": len(parts)},
                    )
                )
    return out
