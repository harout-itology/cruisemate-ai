"""Read the three CSVs into clean tables, and make short chunks for lines and ships.

Cruise-Lines.csv and Cruise-Ships.csv also hold commission rates and Traveltek
API addresses. Those are business data: they are dropped here and never reach a
chunk, a table file or anything the chatbot can retrieve.
"""

import csv
import io
import re

from .chunking import Chunk, stable_id

# Columns kept. Everything else (commission, api, paxquerystring, type) is dropped.
LINE_COLUMNS = {"linename": "name", "lineid": "line_id", "cruisecode": "code", "website": "website"}
SHIP_COLUMNS = {
    "shipname": "name", "shipid": "ship_id", "shipcode": "code", "lineid": "line_id", "linename": "line_name", "website": "website",
}


def _rows(data: bytes) -> list[dict]:
    text = data.decode("utf-8-sig")
    return [{k.strip(): (v or "").strip() for k, v in row.items() if k} for row in csv.DictReader(io.StringIO(text))]


def _pick(row: dict, columns: dict) -> dict:
    return {new: row.get(old, "") for old, new in columns.items()}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def lines(data: bytes) -> list[dict]:
    return [_pick(r, LINE_COLUMNS) for r in _rows(data)]


def ships(data: bytes, line_rows: list[dict]) -> list[dict]:
    """shipcode is the 2 letters after the line code (HE in RCCHE, Hero of the Seas),
    unique within a line. It may be empty until we know it."""
    code_by_id = {l["line_id"]: l["code"] for l in line_rows}
    out, seen = [], {}
    for r in _rows(data):
        ship = _pick(r, SHIP_COLUMNS)
        ship["code"] = ship["code"] or None
        if ship["code"]:
            if not re.fullmatch(r"[A-Z]{2}", ship["code"]):
                raise ValueError(f"{ship['name']}: shipcode must be 2 capital letters, got {ship['code']!r}")
            other = seen.setdefault((ship["line_id"], ship["code"]), ship["name"])
            if other != ship["name"]:
                raise ValueError(f"shipcode {ship['code']} is on both {other} and {ship['name']}")
        ship["line_code"] = code_by_id.get(ship["line_id"])
        ship["slug"] = slug(ship["name"])
        out.append(ship)
    return out


def ports(data: bytes) -> list[dict]:
    out = []
    for r in _rows(data):
        name = re.sub(r"\s+", " ", r.get("portname", "")).strip()
        if not name:
            continue
        country = name.rsplit(",", 1)[1].strip() if "," in name else None
        out.append({"port_id": r.get("portid"), "name": name, "country": country})
    return out


def chunks(line_rows: list[dict], ship_rows: list[dict], deck_pages: dict[str, int], *, lines_key: str, ships_key: str) -> list[Chunk]:
    """One chunk per cruise line (with its fleet) and one per ship."""
    out: list[Chunk] = []
    for line in line_rows:
        fleet = sorted(s["name"] for s in ship_rows if s["line_id"] == line["line_id"])
        text = (
            f"{line['name']} (code {line['code']}) is a cruise line. Website: {line['website']}\n"
            f"It has {len(fleet)} ships: {', '.join(fleet)}."
        )
        out.append(
            Chunk(
                id=stable_id(lines_key, line["code"]),
                kind="cruise_line",
                text=text,
                source_key=lines_key,
                source_url=line["website"] or None,
                title=line["name"],
                line_code=line["code"],
                metadata={"cruise_line": line["name"], "line_id": line["line_id"], "ships": fleet},
            )
        )
    for ship in ship_rows:
        pages = deck_pages.get(ship["slug"], 0)
        plans = f"Deck plans are available ({pages} pages)." if pages else "No deck plan is on file."
        text = f"{ship['name']} is a ship of {ship['line_name']}. Ship page: {ship['website']}\n{plans}"
        out.append(
            Chunk(
                id=stable_id(ships_key, ship["ship_id"]),
                kind="ship",
                text=text,
                source_key=ships_key,
                source_url=ship["website"] or None,
                title=ship["name"],
                line_code=ship["line_code"],
                metadata={"cruise_line": ship["line_name"], "ship_name": ship["name"], "ship_id": ship["ship_id"], "line_id": ship["line_id"]},
            )
        )
    return out
