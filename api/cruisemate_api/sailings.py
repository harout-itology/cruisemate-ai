"""Emma's sailing search: Claude picks the filters, one fixed SQL query finds the sailings.

Claude never writes SQL. It calls the search_sailings tool with values (a line code,
a port, dates, nights, a budget); they are checked here and passed to the query as
parameters. The query reads the sailings table that `make sailings` fills, from
today onward, and returns the 3 best matches and how many matched in all.

The page draws the 3 sailings as cards straight from these rows, so the prices,
dates and itineraries the visitor sees never pass through the model.
"""

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Protocol

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

SHOWN = 3
LINES = {"CCL": "Carnival Cruise Line", "NCL": "Norwegian Cruise Line", "RCC": "Royal Caribbean",
         "CEL": "Celebrity Cruises", "HAL": "Holland America Line", "PCL": "Princess Cruises"}
SORTS = ("cheapest", "soonest", "best_per_night")
REGIONS = ("Caribbean, Bahamas, Mexico, Bermuda, Alaska, Hawaii, Mediterranean, Western Mediterranean, "
           "Eastern Mediterranean, Adriatic, Europe, Northern Europe, Scandinavia, Baltic, United Kingdom, "
           "Iberian Peninsula, Canaries, Transatlantic, US East Coast, US West Coast, Pacific Northwest, "
           "Canadian Maritimes, Central America, Panama Canal, South America, Chilean Fjords & Patagonia, "
           "Antarctica, Asia, Southeast Asia, China, Australia, New Zealand, South Pacific Islands, Fiji")
TEXT_MAX = 60  # longest port, ship or region name accepted

TOOL = {
    "name": "search_sailings",
    "description": (
        "Find upcoming sailings of the six cruise lines: dates, ship, itinerary and the 'from' price "
        "(the cheapest cabin, total for 2 adults, in US dollars). Use it for any question about "
        "sailings, cruises on given dates or to a place, itineraries, departure ports or cruise prices. "
        "It returns the 3 best matches and how many matched. Give only what the visitor asked for, "
        "in English; leave the rest out. Dates are YYYY-MM-DD."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "line": {"type": "string", "enum": list(LINES),
                     "description": "CCL Carnival, NCL Norwegian, RCC Royal Caribbean, CEL Celebrity, "
                                    "HAL Holland America, PCL Princess"},
            "ship": {"type": "string", "description": "Ship name, e.g. Icon of the Seas"},
            "departs_from": {"type": "string", "description": "City the cruise starts from, e.g. Miami"},
            "visits": {"type": "string", "description": "A port the cruise calls at, e.g. Cozumel"},
            "region": {"type": "string", "description": f"One of: {REGIONS}"},
            "from_date": {"type": "string", "description": "Earliest start date"},
            "to_date": {"type": "string", "description": "Latest start date"},
            "min_nights": {"type": "integer", "minimum": 1},
            "max_nights": {"type": "integer", "minimum": 1},
            "max_price": {"type": "number", "description": "Most to pay, US dollars, total for 2 adults"},
            "sort": {"type": "string", "enum": list(SORTS), "description": "Default: soonest"},
        },
        "additionalProperties": False,
    },
}


@dataclass(frozen=True)
class Filters:
    line: str | None = None
    ship: str | None = None
    departs_from: str | None = None
    visits: str | None = None
    region: str | None = None
    from_date: date | None = None
    to_date: date | None = None
    min_nights: int | None = None
    max_nights: int | None = None
    max_price: Decimal | None = None
    sort: str = "soonest"


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:TEXT_MAX] or None


def _date(value) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _nights(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 400 else None


def filters(args) -> Filters:
    """The tool's input, cleaned: anything unknown or malformed is left out, never guessed."""
    args = args if isinstance(args, dict) else {}
    price = args.get("max_price")
    price = Decimal(str(price)) if isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0 else None
    line = args.get("line") if args.get("line") in LINES else None
    sort = args.get("sort") if args.get("sort") in SORTS else "soonest"
    return Filters(line, _text(args.get("ship")), _text(args.get("departs_from")), _text(args.get("visits")),
                   _text(args.get("region")), _date(args.get("from_date")), _date(args.get("to_date")),
                   _nights(args.get("min_nights")), _nights(args.get("max_nights")), price, sort)


def like(value: str | None) -> str | None:
    """A substring pattern for ILIKE, with the visitor's % and _ taken literally."""
    if value is None:
        return None
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


ORDER = {
    "cheapest": "s.price ASC NULLS LAST, s.start_date",
    "soonest": "s.start_date, s.price ASC NULLS LAST",
    "best_per_night": "s.price_per_night ASC NULLS LAST, s.start_date",
}
SQL = """
SELECT s.codetocruiseid, s.name, l.code AS line_code, s.line_name, s.ship_name, sh.code AS ship_code,
       sh.website AS ship_url, l.website AS line_url, s.ship_image_url, s.voyage_code,
       s.start_date, s.end_date, s.nights, s.port_names, s.regions, s.price, s.price_per_night,
       s.updated_at, count(*) OVER () AS found
FROM sailings s
LEFT JOIN ships sh ON sh.ship_id = s.ship_id
LEFT JOIN cruise_lines l ON l.line_id = s.line_id
WHERE s.start_date >= %(today)s
  AND (%(line)s::text IS NULL OR l.code = %(line)s)
  AND (%(ship)s::text IS NULL OR s.ship_name ILIKE %(ship)s)
  AND (%(departs)s::text IS NULL OR s.start_port ILIKE %(departs)s)
  AND (%(visits)s::text IS NULL OR EXISTS (
         SELECT 1 FROM jsonb_array_elements_text(s.port_names) p WHERE p ILIKE %(visits)s))
  AND (%(region)s::text IS NULL OR EXISTS (
         SELECT 1 FROM jsonb_array_elements_text(s.regions) r WHERE r ILIKE %(region)s))
  AND (%(from_date)s::date IS NULL OR s.start_date >= %(from_date)s)
  AND (%(to_date)s::date IS NULL OR s.start_date <= %(to_date)s)
  AND (%(min_nights)s::int IS NULL OR s.nights >= %(min_nights)s)
  AND (%(max_nights)s::int IS NULL OR s.nights <= %(max_nights)s)
  AND (%(max_price)s::numeric IS NULL OR s.price <= %(max_price)s)
ORDER BY {order}
LIMIT %(limit)s
"""


def params(f: Filters, today: date) -> dict:
    return {"today": today, "line": f.line, "ship": like(f.ship), "departs": like(f.departs_from),
            "visits": like(f.visits), "region": like(f.region), "from_date": f.from_date, "to_date": f.to_date,
            "min_nights": f.min_nights, "max_nights": f.max_nights, "max_price": f.max_price, "limit": SHOWN}


def itinerary(ports: list[str]) -> list[dict]:
    """The ports in order; a port listed on several days in a row is one stop with
    its nights there ("overnight")."""
    stops: list[dict] = []
    for port in ports:
        if stops and stops[-1]["port"] == port:
            stops[-1]["days"] += 1
        else:
            stops.append({"port": port, "days": 1})
    return stops


# Cayole's booking page for one sailing. Its Sailing_ID is the line code, the start date,
# the ship code and the nights: RCC20261224NV4 is Royal Caribbean's Navigator of
# the Seas (NV) from 24 December 2026, for 4 nights.
BOOK_URL = "https://www.cayole.com/Cruise-Files/Booking/Num_Passengers.php?Sailing_ID={id}"


def sailing_id(row: dict) -> str | None:
    if not row.get("line_code") or not row.get("ship_code"):
        return None
    return f"{row['line_code']}{row['start_date']:%Y%m%d}{row['ship_code']}{row['nights']}"


def card_links(row: dict) -> list[dict]:
    """Booking on Cayole; without a Sailing_ID, the ship's or line's official page."""
    sid = sailing_id(row)
    if sid:
        return [{"kind": "book", "url": BOOK_URL.format(id=sid)}]
    if row.get("ship_url"):
        return [{"kind": "ship", "url": row["ship_url"]}]
    return [{"kind": "line", "url": row["line_url"]}] if row.get("line_url") else []


def money(value: Decimal | None) -> str | None:
    return f"{value:.2f}" if value is not None else None


def card(row: dict) -> dict:
    """One sailing as the page draws it."""
    return {
        "name": row["name"],
        "line": row["line_name"],
        "ship": row["ship_name"],
        "image": row["ship_image_url"],
        "start": row["start_date"].isoformat(),
        "end": row["end_date"].isoformat(),
        "nights": row["nights"],
        "itinerary": itinerary(row["port_names"]),
        "price": money(row["price"]),
        "per_night": money(row["price_per_night"]),
        "id": sailing_id(row),
        "links": card_links(row),
    }


def route(stops: list[dict]) -> str:
    return " → ".join(s["port"] + (f" ({s['days'] - 1} nights)" if s["days"] > 2 else " (overnight)" if s["days"] == 2 else "")
                      for s in stops)


def for_model(rows: list[dict], f: Filters) -> str:
    """What Claude reads back: the matches in brief, as JSON."""
    found = rows[0]["found"] if rows else 0
    sailings = [{
        "name": r["name"], "line": r["line_name"], "ship": r["ship_name"],
        "start": r["start_date"].isoformat(), "end": r["end_date"].isoformat(), "nights": r["nights"],
        "itinerary": route(itinerary(r["port_names"])), "regions": r["regions"],
        "from_price_usd_for_2_adults": money(r["price"]), "per_night_usd": money(r["price_per_night"]),
    } for r in rows]
    as_of = max((r["updated_at"] for r in rows), default=None)
    return json.dumps({
        "matched": found, "shown": len(rows), "sorted_by": f.sort, "sailings": sailings,
        "prices_as_of": as_of.date().isoformat() if as_of else None,
    }, ensure_ascii=False)


@dataclass
class Result:
    for_model: str
    cards: list[dict] = field(default_factory=list)
    matched: int = 0


class Sailings(Protocol):
    async def search(self, args) -> Result: ...


class PostgresSailings:
    def __init__(self, pool: AsyncConnectionPool):
        self.pool = pool

    async def search(self, args, today: date | None = None) -> Result:
        f = filters(args)
        async with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(SQL.format(order=ORDER[f.sort]), params(f, today or date.today()))
            rows = await cur.fetchall()
        return Result(for_model(rows, f), [card(r) for r in rows], rows[0]["found"] if rows else 0)
