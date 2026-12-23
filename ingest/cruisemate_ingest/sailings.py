"""Sync cruise sailings from the Traveltek (TTK) search API: `make sailings`.

Run by hand, never on a schedule. One run:

1. Gets one access token (valid 2 hours) with TTK_AUTH: the value after "Basic "
   in Traveltek's Authorization header (username:password in base64).
2. Asks for the sailings of 12 months, one call per month, one after another:
   today to the end of this month, then the next 11 whole months.
   Any API problem (HTTP error, timeout, not JSON, an error from Traveltek)
   stops the run before anything is saved.
3. Checks every sailing. One that breaks a rule is skipped and logged.
4. Drops duplicates, every copy, because we cannot tell which one is right:
   - a codetocruiseid seen more than once in the run;
   - one sailing (same line id, ship id, start date and nights) under more than
     one codetocruiseid.
   Each copy is logged, and the table loses those IDs and sailings too.
5. In one transaction, one query per sailing: adds new sailings and updates
   known ones. The table keeps the same rule: a saved ID that now has another
   line, ship, start date or nights, or a sailing saved under another ID, is
   deleted and logged. updated_at moves only when a value changed.

The summary is printed, and every skipped or deleted sailing is written to
data/logs/sailings-<time>.log. When the API fails, the error goes there too.
--dry-run does everything and saves nothing.
"""

import argparse
import calendar
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, fields
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

import psycopg
from dotenv import find_dotenv, load_dotenv
from psycopg.types.json import Jsonb

REPO = Path(__file__).resolve().parents[2]
LOG_DIR = REPO / "data" / "logs"
LOCK_ID = 7_310_526  # stops two syncs from running at once

TOKEN_URL = "https://fusionapi.traveltek.net/2.1/json/token.pl"
SEARCH_URL = "https://fusionapi.traveltek.net/2.2/json/cruiseresults.pl"
LINE_IDS = "8,17,22,3,15,20"  # Carnival, Norwegian, Royal Caribbean, Celebrity, Holland America, Princess
MONTHS = 12
TIMEOUT = 60  # seconds per call

CENT = Decimal("0.01")
MAX_PRICE = Decimal("99999999.99")  # what numeric(10, 2) holds
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ApiError(Exception):
    """Traveltek did not give a usable answer: the run stops and saves nothing."""


@dataclass(frozen=True)
class Sailing:
    codetocruiseid: str
    name: str
    line_id: str
    line_name: str
    ship_id: str
    ship_name: str
    ship_image_url: str
    voyage_code: str | None
    start_date: date
    end_date: date
    nights: int
    port_names: list[str]
    port_ids: list[str]
    start_port: str
    end_port: str
    regions: list[str]
    price: Decimal | None
    price_per_night: Decimal | None

    @property
    def identity(self) -> tuple:
        """Two copies of one codetocruiseid are the same sailing only if these match."""
        return (self.line_id, self.ship_id, self.start_date, self.nights)

    def params(self) -> dict:
        values = {f.name: getattr(self, f.name) for f in fields(self)}
        for name in ("port_names", "port_ids", "regions"):
            values[name] = Jsonb(values[name])
        return values


COLUMNS = tuple(f.name for f in fields(Sailing))


@dataclass(frozen=True)
class Problem:
    month: str
    codetocruiseid: str
    reason: str


# --- the API ---


def _call(request: urllib.request.Request, secret: str | None = None) -> dict:
    """Send one request and return the JSON answer, or raise ApiError."""

    def clean(text: str) -> str:
        return text.replace(secret, "***") if secret else text

    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace").strip()
        raise ApiError(clean(f"HTTP {e.code} {e.reason}" + (f": {detail}" if detail else ""))) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ApiError(clean(f"no answer within {TIMEOUT}s or no connection: {getattr(e, 'reason', e)}")) from None
    try:
        answer = json.loads(body)
    except ValueError:
        raise ApiError("the answer is not JSON") from None
    if not isinstance(answer, dict):
        raise ApiError("the answer is not a JSON object")
    return answer


def basic_auth(value: str) -> str:
    """The TTK_AUTH value, with or without "Basic " in front. Traveltek checks it."""
    value = re.sub(r"^Basic(\s+|$)", "", value.strip())
    if not value or any(c.isspace() for c in value):
        raise ApiError("TTK_AUTH is empty or has spaces: use the value after \"Basic \" in the Authorization header")
    return value


def get_token(basic: str) -> str:
    request = urllib.request.Request(
        TOKEN_URL,
        data=urllib.parse.urlencode({"grant_type": "client_credentials", "scope": "portal"}).encode(),
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    answer = _call(request)
    token = answer.get("access_token")
    if not isinstance(token, str) or not token:
        raise ApiError(f"no access_token in the token answer (got: {', '.join(sorted(answer)) or 'nothing'})")
    return token


def search(token: str, sid: str, start: date, end: date) -> tuple[list, list]:
    """One month of sailings: (results, warnings)."""
    query = urllib.parse.urlencode({
        "sid": sid,
        "requestid": token,
        "startdate": start.isoformat(),
        "enddate": end.isoformat(),
        "adults": 2,
        "children": 0,
        "currency": "USD",
        "lineid": LINE_IDS,
    })
    request = urllib.request.Request(f"{SEARCH_URL}?{query}", headers={"Accept": "application/json"})
    answer = _call(request, secret=token)
    if answer.get("errors"):
        raise ApiError("Traveltek error: " + json.dumps(answer["errors"], ensure_ascii=False).replace(token, "***"))
    results = answer.get("results")
    if not isinstance(results, list):
        raise ApiError("no results list in the answer")
    return results, answer.get("warnings") or []


def months(today: date, count: int = MONTHS) -> list[tuple[date, date]]:
    """Today to the end of this month, then whole months: one window per call."""
    windows = []
    for i in range(count):
        year, month = divmod(today.month - 1 + i, 12)
        first = date(today.year + year, month + 1, 1)
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        windows.append((max(first, today), last))
    return windows


# --- the rules ---


def _text(value) -> str | None:
    if value is None or isinstance(value, (bool, dict, list)):
        return None
    return str(value).strip() or None


def _date(value) -> date | None:
    if not isinstance(value, str) or not _DATE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _nights(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value)
    return value if isinstance(value, int) and value > 0 else None


def _price(value) -> Decimal | None:
    """Two-decimal dollars, or None when Traveltek has no usable price."""
    if value is None or isinstance(value, bool):
        return None
    try:
        price = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not price.is_finite() or price <= 0:
        return None
    price = price.quantize(CENT, ROUND_HALF_UP)
    return price if price <= MAX_PRICE else None


def _texts(value) -> list[str] | None:
    """A list of non-empty strings, or None if it is not a list or has a blank."""
    if not isinstance(value, list):
        return None
    items = [_text(v) for v in value]
    return None if any(v is None for v in items) else items


def check(raw) -> tuple[Sailing | None, str | None]:
    """A sailing ready to save, or the reason it is skipped."""
    if not isinstance(raw, dict):
        return None, "not an object"
    line = raw.get("line") if isinstance(raw.get("line"), dict) else {}
    ship = raw.get("ship") if isinstance(raw.get("ship"), dict) else {}

    codetocruiseid = _text(raw.get("codetocruiseid"))
    if not codetocruiseid:
        return None, "codetocruiseid is empty or null"
    required = {
        "line id": _text(line.get("id")),
        "line name": _text(line.get("name")),
        "ship id": _text(ship.get("id")),
        "ship name": _text(ship.get("name")),
        "ship imageurl": _text(ship.get("imageurl")),
        "name": _text(raw.get("name")),
    }
    for label, value in required.items():
        if not value:
            return None, f"{label} is empty or null"

    start, end = _date(raw.get("startdate")), _date(raw.get("enddate"))
    if not start:
        return None, f"startdate is not a YYYY-MM-DD date: {raw.get('startdate')!r}"
    if not end:
        return None, f"enddate is not a YYYY-MM-DD date: {raw.get('enddate')!r}"
    if end < start:
        return None, f"enddate {end} is before startdate {start}"
    nights = _nights(raw.get("nights"))
    if not nights:
        return None, f"nights is empty, null or not above 0: {raw.get('nights')!r}"

    ports = _texts(raw.get("portnames"))
    if not ports or len(ports) < 2:
        return None, "portnames is not a list of at least 2 port names"
    regions = _texts(raw.get("regionname"))
    if not regions:
        return None, "regionname is not a list of at least 1 region"
    port_ids = _texts(raw.get("portids")) or []

    price = _price(raw.get("price"))
    return Sailing(
        codetocruiseid=codetocruiseid,
        name=required["name"],
        line_id=required["line id"],
        line_name=required["line name"],
        ship_id=required["ship id"],
        ship_name=required["ship name"],
        ship_image_url=required["ship imageurl"],
        voyage_code=_text(raw.get("voyagecode")),
        start_date=start,
        end_date=end,
        nights=nights,
        port_names=ports,
        port_ids=port_ids,
        start_port=ports[0],
        end_port=ports[-1],
        regions=regions,
        price=price,
        price_per_night=(price / nights).quantize(CENT, ROUND_HALF_UP) if price else None,
    ), None


def _describe(key: tuple) -> str:
    line_id, ship_id, start, nights = key
    return f"line {line_id} ship {ship_id} {start} {nights} nights"


def dedupe(found: list[tuple[str, Sailing]], seen: Counter) -> tuple[list[Sailing], set[str], set[tuple], list[Problem]]:
    """Drop every copy of anything that is not unique in the run, because we cannot tell
    which copy is right. seen counts every codetocruiseid in the run, broken ones too.

    Returns (sailings to save, IDs to delete, sailing keys to delete, problems).
    """
    problems = []
    drop_ids = {cid for cid, n in seen.items() if n > 1}
    for month, s in found:
        if s.codetocruiseid in drop_ids:
            problems.append(Problem(month, s.codetocruiseid,
                                    f"duplicate codetocruiseid: seen {seen[s.codetocruiseid]} times in this run, all skipped"))
    rest = [(m, s) for m, s in found if s.codetocruiseid not in drop_ids]

    by_key: dict[tuple, list[tuple[str, Sailing]]] = defaultdict(list)
    for month, s in rest:
        by_key[s.identity].append((month, s))
    drop_keys = {key for key, copies in by_key.items() if len(copies) > 1}
    kept = []
    for key, copies in by_key.items():
        if key not in drop_keys:
            kept.append(copies[0][1])
            continue
        ids = ", ".join(s.codetocruiseid for _, s in copies)
        for month, s in copies:
            problems.append(Problem(month, s.codetocruiseid,
                                    f"duplicate sailing: {_describe(key)} has several IDs in this run ({ids}), all skipped"))
    return kept, drop_ids, drop_keys, problems


# --- the database ---

_INSERT = (
    f"INSERT INTO sailings ({', '.join(COLUMNS)}) "
    f"VALUES ({', '.join(f'%({c})s' for c in COLUMNS)})"
)
_CHANGING = [c for c in COLUMNS if c != "codetocruiseid"]
_UPDATE = (
    f"UPDATE sailings SET {', '.join(f'{c} = %({c})s' for c in _CHANGING)}, updated_at = now() "
    f"WHERE codetocruiseid = %(codetocruiseid)s "
    f"AND ({', '.join(_CHANGING)}) IS DISTINCT FROM ({', '.join(f'%({c})s' for c in _CHANGING)})"
)
_STORED = """
    SELECT codetocruiseid, line_id, ship_id, start_date, nights FROM sailings
    WHERE codetocruiseid = ANY(%(ids)s)
       OR (line_id, ship_id, start_date, nights) IN (
              SELECT * FROM unnest(%(lines)s::text[], %(ships)s::text[], %(starts)s::date[], %(nights)s::int[]))
"""


@dataclass
class Saved:
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0


def save(conn: psycopg.Connection, sailings: list[Sailing], drop_ids: set[str], drop_keys: set[tuple]) -> tuple[Saved, list[Problem]]:
    """Add, update and delete in the caller's transaction, one query per sailing.

    The table follows the same rule as the run: one ID is one sailing, and one
    sailing (line, ship, start date, nights) has one ID. Anything that breaks it
    is deleted and logged.
    """
    saved, problems = Saved(), []
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
    keys = list(drop_keys | {s.identity for s in sailings})
    rows = conn.execute(_STORED, {
        "ids": list(drop_ids | {s.codetocruiseid for s in sailings}),
        "lines": [k[0] for k in keys], "ships": [k[1] for k in keys],
        "starts": [k[2] for k in keys], "nights": [k[3] for k in keys],
    }).fetchall()
    key_of = {cid: (line_id, ship_id, start, nights) for cid, line_id, ship_id, start, nights in rows}
    ids_of: dict[tuple, set[str]] = defaultdict(set)
    for cid, key in key_of.items():
        ids_of[key].add(cid)

    delete: dict[str, str] = {}  # saved ID -> why

    def drop(cid: str, why: str) -> None:
        if cid in key_of and cid not in delete:
            delete[cid] = why

    for cid in drop_ids:
        drop(cid, "duplicate codetocruiseid in this run: deleted")
    for key in drop_keys:
        for cid in ids_of[key]:
            drop(cid, f"duplicate sailing in this run ({_describe(key)}): deleted")

    new, known = [], []
    for s in sailings:
        cid = s.codetocruiseid
        if cid in key_of and key_of[cid] != s.identity:
            drop(cid, f"codetocruiseid saved as {_describe(key_of[cid])}, now {_describe(s.identity)}: deleted")
            continue
        others = ids_of[s.identity] - {cid}
        if others:
            names = ", ".join(sorted(others | {cid}))
            for other in others:
                drop(other, f"duplicate sailing: {_describe(s.identity)} is saved and in this run under other IDs ({names}): deleted")
            drop(cid, f"duplicate sailing: {_describe(s.identity)} has several IDs ({names}): deleted")
            if cid not in key_of:
                problems.append(Problem(str(s.start_date)[:7], cid,
                                        f"duplicate sailing: {_describe(s.identity)} is saved under other IDs ({names}): skipped"))
            continue
        (known if cid in key_of else new).append(s)

    for cid, why in delete.items():
        problems.append(Problem(str(key_of[cid][2])[:7], cid, why))
    with conn.cursor() as cur:
        if delete:
            cur.executemany("DELETE FROM sailings WHERE codetocruiseid = %s", [(cid,) for cid in delete])
            saved.deleted = len(delete)
        if new:
            cur.executemany(_INSERT, [s.params() for s in new])
            saved.added = len(new)
        if known:
            cur.executemany(_UPDATE, [s.params() for s in known])
            saved.updated = cur.rowcount
            saved.unchanged = len(known) - saved.updated
    return saved, problems


# --- one run ---


def run(fetch, windows: list[tuple[date, date]], conn: psycopg.Connection, out=print) -> tuple[dict, list[Problem]]:
    """fetch(start, end) -> (results, warnings). Returns the counts and every problem."""
    found: list[tuple[str, Sailing]] = []
    problems: list[Problem] = []
    seen: Counter = Counter()
    fetched = no_price = 0
    for start, end in windows:
        month = start.strftime("%Y-%m")
        try:
            results, warnings = fetch(start, end)
        except ApiError as e:
            raise ApiError(f"{start} to {end}: {e}") from None
        out(f"  {start} to {end}: {len(results)} sailings")
        for w in warnings:
            problems.append(Problem(month, "-", f"Traveltek warning: {json.dumps(w, ensure_ascii=False)}"))
        fetched += len(results)
        for raw in results:
            cid = _text(raw.get("codetocruiseid")) if isinstance(raw, dict) else None
            if cid:
                seen[cid] += 1
            sailing, reason = check(raw)
            if reason:
                problems.append(Problem(month, cid or "-", reason))
                continue
            no_price += sailing.price is None
            found.append((month, sailing))

    sailings, drop_ids, drop_keys, dupes = dedupe(found, seen)
    problems += dupes
    saved, in_table = save(conn, sailings, drop_ids, drop_keys)
    problems += in_table
    counts = {
        "fetched": fetched,
        "valid": len(found),
        "without price": no_price,
        "duplicate IDs": len(drop_ids),
        "duplicate sailings": len(drop_keys),
        "added": saved.added,
        "updated": saved.updated,
        "unchanged": saved.unchanged,
        "deleted": saved.deleted,
    }
    return counts, problems


def write_log(problems: list[Problem], counts: dict, when: datetime) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / f"sailings-{when:%Y%m%d-%H%M%S}.log"
    lines = [f"sailings sync {when:%Y-%m-%d %H:%M:%S}"]
    lines += [f"{k}: {v}" for k, v in counts.items()]
    lines += ["", "month\tcodetocruiseid\treason"]
    lines += [f"{p.month}\t{p.codetocruiseid}\t{p.reason}" for p in problems]
    path.write_text("\n".join(lines) + "\n")
    return path


def write_error(message: str, when: datetime) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / f"sailings-{when:%Y%m%d-%H%M%S}.log"
    path.write_text(f"sailings sync {when:%Y-%m-%d %H:%M:%S}\nstopped, nothing was saved: {message}\n")
    return path


def _reason_kind(reason: str) -> str:
    return reason.split(":")[0].split(" (")[0]


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True) or REPO / ".env")
    parser = argparse.ArgumentParser(description="Sync 12 months of sailings from Traveltek into the sailings table.")
    parser.add_argument("--dry-run", action="store_true", help="do everything, then roll back")
    args = parser.parse_args()

    settings = {name: os.getenv(name, "").strip() for name in ("TTK_AUTH", "TTK_SID", "DATABASE_URL")}
    missing = [name for name, value in settings.items() if not value]
    if missing:
        sys.exit(f"set {', '.join(missing)} in .env")

    started = datetime.now()
    windows = months(started.date())
    try:
        with psycopg.connect(settings["DATABASE_URL"]) as conn:
            basic = basic_auth(settings["TTK_AUTH"])
            print("getting a Traveltek token")
            token = get_token(basic)
            print(f"asking for {len(windows)} months of sailings, one month at a time")
            counts, problems = run(lambda s, e: search(token, settings["TTK_SID"], s, e), windows, conn)
            if args.dry_run:
                conn.rollback()
            else:
                conn.commit()
    except ApiError as e:
        log = write_error(str(e), started)
        sys.exit(f"stopped, nothing was saved: {e}\n  log: {log.relative_to(REPO)}")
    except psycopg.errors.UndefinedTable:
        sys.exit("there is no sailings table yet: run `make migrate` first")
    except psycopg.OperationalError as e:
        sys.exit(f"cannot connect to the database (on a laptop, is `make tunnel` running?): {e}")

    log = write_log(problems, counts, started)
    print()
    for k, v in counts.items():
        print(f"  {k:<22} {v}")
    skipped = Counter(_reason_kind(p.reason) for p in problems)
    if skipped:
        print("  logged:")
        for reason, n in skipped.most_common():
            print(f"    {n:>5}  {reason}")
    print(f"  log: {log.relative_to(REPO)}")
    print("dry run: nothing was saved" if args.dry_run else f"done in {(datetime.now() - started).seconds}s")


if __name__ == "__main__":
    main()
