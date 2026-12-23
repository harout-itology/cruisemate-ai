import base64
import copy
import json
import os
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from cruisemate_ingest import migrate, sailings

# Four real sailings from a Traveltek answer for 2027-01-01 to 2027-01-02, trimmed
# to the fields we read: Norwegian with a price, Royal Caribbean with a null
# price, Carnival with an empty voyagecode and no price, Celebrity with "United Kingdom" first.
SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "ttk_cruiseresults.json").read_text())
NCL, RCC, CCL, CEL = (copy.deepcopy(r) for r in SAMPLE["results"])


def raw(base=None, **changes):
    r = copy.deepcopy(base or NCL)
    for key, value in changes.items():
        target = r
        *path, last = key.split("__")
        for part in path:
            target = target[part]
        if value is ...:
            target.pop(last, None)
        else:
            target[last] = value
    return r


def test_a_full_sailing_is_read_as_saved():
    s, reason = sailings.check(NCL)
    assert reason is None
    assert s == sailings.Sailing(
        codetocruiseid="2239661",
        name="7-Day Hawaii Inter-Island from Honolulu",
        line_id="17",
        line_name="Norwegian Cruise Line",
        ship_id="103",
        ship_name="Pride of America",
        ship_image_url="https://static.traveltek.net/cruisepics/local_shipimages/1796149932.jpg",
        voyage_code="24182117",
        start_date=date(2027, 1, 2),
        end_date=date(2027, 1, 9),
        nights=7,
        port_names=["Honolulu", "Kahului", "Kahului", "Hilo", "Kona", "Nawillwili, HI, USA",
                    "Nawillwili, HI, USA", "Napali Coast, Kauai, Hawaii", "Honolulu"],
        port_ids=["134", "144", "144", "128", "557", "741", "741", "6020", "134"],
        start_port="Honolulu",
        end_port="Honolulu",
        regions=["Hawaii"],
        price=Decimal("4614.40"),
        price_per_night=Decimal("659.20"),
    )


def test_every_sample_sailing_is_kept():
    for r in SAMPLE["results"]:
        assert sailings.check(r)[1] is None, r["codetocruiseid"]


def test_a_null_price_is_saved_as_null():
    s, _ = sailings.check(RCC)
    assert (s.price, s.price_per_night) == (None, None)
    for value in (0, -5, "", "abc", True, 1e12):
        assert sailings.check(raw(price=value))[0].price is None, value


def test_price_is_dollars_and_cents():
    assert sailings.check(raw(price=1450))[0].price == Decimal("1450.00")
    assert sailings.check(raw(price="2987.855"))[0].price == Decimal("2987.86")
    s, _ = sailings.check(raw(price=1000, nights=3))
    assert s.price_per_night == Decimal("333.33")


def test_an_empty_voyage_code_is_kept_as_null():
    s, reason = sailings.check(CCL)
    assert reason is None and s.voyage_code is None


def test_all_regions_are_kept_in_their_order():
    s, _ = sailings.check(CEL)
    assert s.regions == ["United Kingdom", "South America", "Antarctica"]


@pytest.mark.parametrize(("changes", "reason"), [
    ({"codetocruiseid": None}, "codetocruiseid is empty or null"),
    ({"codetocruiseid": " "}, "codetocruiseid is empty or null"),
    ({"line__id": None}, "line id is empty or null"),
    ({"line__name": ""}, "line name is empty or null"),
    ({"line": ...}, "line id is empty or null"),
    ({"ship__id": None}, "ship id is empty or null"),
    ({"ship__name": ""}, "ship name is empty or null"),
    ({"ship__imageurl": None}, "ship imageurl is empty or null"),
    ({"name": ""}, "name is empty or null"),
    ({"startdate": "02/01/2027"}, "startdate is not a YYYY-MM-DD date: '02/01/2027'"),
    ({"startdate": "2027-02-30"}, "startdate is not a YYYY-MM-DD date: '2027-02-30'"),
    ({"enddate": None}, "enddate is not a YYYY-MM-DD date: None"),
    ({"enddate": "2027-01-01"}, "enddate 2027-01-01 is before startdate 2027-01-02"),
    ({"nights": 0}, "nights is empty, null or not above 0: 0"),
    ({"nights": None}, "nights is empty, null or not above 0: None"),
    ({"nights": ""}, "nights is empty, null or not above 0: ''"),
    ({"portnames": ["Honolulu"]}, "portnames is not a list of at least 2 port names"),
    ({"portnames": None}, "portnames is not a list of at least 2 port names"),
    ({"portnames": "Honolulu, Hilo"}, "portnames is not a list of at least 2 port names"),
    ({"portnames": ["Honolulu", ""]}, "portnames is not a list of at least 2 port names"),
    ({"regionname": []}, "regionname is not a list of at least 1 region"),
    ({"regionname": None}, "regionname is not a list of at least 1 region"),
])
def test_a_broken_sailing_is_skipped_with_its_reason(changes, reason):
    assert sailings.check(raw(**changes)) == (None, reason)


def test_months_are_today_to_month_end_then_whole_months():
    windows = sailings.months(date(2026, 12, 23))
    assert len(windows) == 12
    assert windows[0] == (date(2026, 12, 23), date(2026, 12, 31))
    assert windows[1] == (date(2027, 1, 1), date(2027, 1, 31))
    assert windows[2] == (date(2027, 2, 1), date(2027, 2, 28))
    assert windows[-1] == (date(2027, 11, 1), date(2027, 11, 30))


def found(*raws, month="2027-01"):
    """What run() passes to dedupe: the valid sailings and every ID seen."""
    seen = Counter(r["codetocruiseid"] for r in raws)
    return [(month, sailings.check(r)[0]) for r in raws], seen


def test_unique_sailings_are_all_kept():
    kept, drop_ids, drop_keys, problems = sailings.dedupe(*found(NCL, RCC, CCL, CEL))
    assert len(kept) == 4 and drop_ids == set() and drop_keys == set() and problems == []


def test_an_id_seen_twice_drops_every_copy_even_the_same_sailing():
    kept, drop_ids, _, problems = sailings.dedupe(*found(NCL, raw(price=999), RCC))
    assert [s.codetocruiseid for s in kept] == ["2308800"]
    assert drop_ids == {"2239661"}
    assert [p.reason for p in problems] == ["duplicate codetocruiseid: seen 2 times in this run, all skipped"] * 2


def test_an_id_seen_twice_counts_its_broken_copy_too():
    pairs, seen = found(NCL)
    seen["2239661"] += 1  # a second copy that failed the checks
    kept, drop_ids, _, _ = sailings.dedupe(pairs, seen)
    assert kept == [] and drop_ids == {"2239661"}


def test_one_sailing_under_two_ids_drops_both():
    twin = raw(codetocruiseid="9999999", price=10)
    kept, drop_ids, drop_keys, problems = sailings.dedupe(*found(NCL, twin, RCC))
    assert [s.codetocruiseid for s in kept] == ["2308800"]
    assert drop_ids == set() and drop_keys == {("17", "103", date(2027, 1, 2), 7)}
    assert {p.codetocruiseid for p in problems} == {"2239661", "9999999"}
    assert problems[0].reason.startswith("duplicate sailing: line 17 ship 103 2027-01-02 7 nights has several IDs")


def test_an_api_error_says_so_and_hides_the_token(monkeypatch):
    def answer(request, timeout):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps({"errors": [{"message": "bad requestid SECRET"}]}).encode()
        return Response()

    monkeypatch.setattr(sailings.urllib.request, "urlopen", answer)
    with pytest.raises(sailings.ApiError) as e:
        sailings.search("SECRET", "1", date(2027, 1, 1), date(2027, 1, 31))
    assert "Traveltek error" in str(e.value) and "SECRET" not in str(e.value)


def test_an_api_error_names_its_month_and_saves_nothing():
    def fetch(start, end):
        raise sailings.ApiError("HTTP 500 Internal Server Error")

    with pytest.raises(sailings.ApiError, match="^2027-01-01 to 2027-01-31: HTTP 500"):
        sailings.run(fetch, [(date(2027, 1, 1), date(2027, 1, 31))], conn=None, out=lambda *a: None)


def test_auth_takes_the_basic_value_with_or_without_the_word_basic():
    value = base64.b64encode(b"user:pass").decode()
    assert sailings.basic_auth(value) == value
    assert sailings.basic_auth(f"Basic {value}") == value
    assert sailings.basic_auth(value.rstrip("=")) == value.rstrip("=")  # sent as given
    for bad in ("", "Basic", "Basic  ", "two words"):
        with pytest.raises(sailings.ApiError):
            sailings.basic_auth(bad)


def test_search_asks_for_two_adults_in_dollars_on_the_six_lines(monkeypatch):
    seen = {}

    def answer(request, timeout):
        seen["url"] = request.full_url

        class Response:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(SAMPLE).encode()
        return Response()

    monkeypatch.setattr(sailings.urllib.request, "urlopen", answer)
    results, warnings = sailings.search("tok", "48783", date(2027, 1, 1), date(2027, 1, 31))
    assert len(results) == 4 and warnings == []
    assert seen["url"] == (
        "https://fusionapi.traveltek.net/2.2/json/cruiseresults.pl?sid=48783&requestid=tok"
        "&startdate=2027-01-01&enddate=2027-01-31&adults=2&children=0&currency=USD&lineid=8%2C17%2C22%2C3%2C15%2C20"
    )


# --- against a real Postgres: set TEST_DATABASE_URL to a throwaway database ---

DB = os.getenv("TEST_DATABASE_URL")


@pytest.fixture
def conn():
    if not DB:
        pytest.skip("TEST_DATABASE_URL is not set")
    migrate.ensure_database(DB)
    with psycopg.connect(DB, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        migrate.up(c, migrate.load())
    with psycopg.connect(DB) as c:
        yield c


def sync(conn, *months):
    """Run with one fake month per list of raw sailings."""
    answers = iter(months)
    windows = [(date(2027, i + 1, 1), date(2027, i + 1, 28)) for i in range(len(months))]
    counts, problems = sailings.run(lambda s, e: (next(answers), []), windows, conn, out=lambda *a: None)
    conn.commit()
    return counts, problems


def stored(conn):
    return {r[0]: r[1:] for r in conn.execute(
        "SELECT codetocruiseid, price, voyage_code, regions, port_ids, updated_at FROM sailings")}


def test_first_run_adds_and_a_second_updates_only_what_changed(conn):
    counts, problems = sync(conn, SAMPLE["results"] + [raw(codetocruiseid=None)])
    assert (counts["fetched"], counts["added"], counts["without price"]) == (5, 4, 2)
    assert [p.reason for p in problems] == ["codetocruiseid is empty or null"]
    first = stored(conn)
    assert first["2239661"][:4] == (Decimal("4614.40"), "24182117", ["Hawaii"],
                                    ["134", "144", "144", "128", "557", "741", "741", "6020", "134"])
    assert first["2189843"][1] is None

    counts, _ = sync(conn, [raw(price=4000), RCC, CCL, CEL])
    assert (counts["added"], counts["updated"], counts["unchanged"]) == (0, 1, 3)
    second = stored(conn)
    assert second["2239661"][0] == Decimal("4000.00")
    assert second["2239661"][-1] > first["2239661"][-1]
    assert second["2308800"][-1] == first["2308800"][-1]


def test_an_id_that_now_names_another_sailing_is_deleted(conn):
    sync(conn, [NCL, RCC])
    counts, problems = sync(conn, [raw(startdate="2027-01-03"), RCC])
    assert counts["deleted"] == 1
    assert set(stored(conn)) == {"2308800"}
    assert "saved as line 17 ship 103 2027-01-02 7 nights, now line 17 ship 103 2027-01-03" in problems[0].reason


def test_a_duplicate_id_in_one_run_deletes_the_saved_one(conn):
    sync(conn, [NCL, RCC])
    counts, _ = sync(conn, [NCL], [NCL, RCC])
    assert (counts["duplicate IDs"], counts["deleted"]) == (1, 1)
    assert set(stored(conn)) == {"2308800"}


def test_a_duplicate_sailing_in_one_run_deletes_the_saved_one(conn):
    sync(conn, [NCL, RCC])
    counts, _ = sync(conn, [NCL, raw(codetocruiseid="9999999"), RCC])
    assert (counts["duplicate sailings"], counts["deleted"]) == (1, 1)
    assert set(stored(conn)) == {"2308800"}


def test_a_sailing_saved_under_another_id_deletes_both(conn):
    sync(conn, [NCL, RCC])
    counts, problems = sync(conn, [raw(codetocruiseid="9999999"), RCC])
    assert (counts["added"], counts["deleted"]) == (0, 1)
    assert set(stored(conn)) == {"2308800"}
    assert {p.codetocruiseid for p in problems} == {"2239661", "9999999"}
