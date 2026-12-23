"""The sailing search: Claude's filters cleaned, the fixed query, the cards, and the
two-ask tool loop. The SQL tests need a throwaway Postgres: set TEST_DATABASE_URL."""

import json
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from cruisemate_api import sailings
from cruisemate_api.llm import Answer, Bedrock
from cruisemate_api.sailings import Filters, PostgresSailings, Result, card, filters, itinerary, like, route

TODAY = date(2027, 1, 1)


# --- the filters Claude gives ---


def test_filters_keep_what_is_valid_and_drop_the_rest():
    f = filters({"line": "RCC", "ship": "  Icon   of the Seas ", "region": "Caribbean", "from_date": "2027-03-01",
                 "to_date": "2027-03-31", "min_nights": 7, "max_nights": 7, "max_price": 1500, "sort": "cheapest"})
    assert f == Filters("RCC", "Icon of the Seas", None, None, "Caribbean", date(2027, 3, 1), date(2027, 3, 31),
                        7, 7, Decimal("1500"), "cheapest")


@pytest.mark.parametrize("args", [
    {"line": "MSC"}, {"line": "rcc"}, {"from_date": "March"}, {"to_date": "2027-02-30"}, {"min_nights": 0},
    {"max_nights": "7"}, {"min_nights": True}, {"max_price": -1}, {"max_price": "1500"}, {"sort": "random"},
    {"ship": ""}, {"ship": 5}, {"drop": "table"},
])
def test_a_bad_value_is_left_out(args):
    assert filters(args) == Filters()


def test_filters_survive_garbage():
    assert filters(None) == Filters() and filters("SELECT 1") == Filters()


def test_long_text_is_cut():
    assert len(filters({"visits": "x" * 500}).visits) == sailings.TEXT_MAX


def test_like_takes_the_visitors_wildcards_literally():
    assert like("Miami") == "%Miami%"
    assert like("100%_off\\") == "%100\\%\\_off\\\\%"
    assert like(None) is None


# --- itineraries and cards ---

PORTS = ["Honolulu", "Kahului", "Kahului", "Hilo", "Kona", "Nawiliwili", "Nawiliwili", "Napali Coast", "Honolulu"]


def test_a_port_on_days_in_a_row_is_one_stop():
    assert itinerary(PORTS) == [{"port": "Honolulu", "days": 1}, {"port": "Kahului", "days": 2},
                                {"port": "Hilo", "days": 1}, {"port": "Kona", "days": 1},
                                {"port": "Nawiliwili", "days": 2}, {"port": "Napali Coast", "days": 1},
                                {"port": "Honolulu", "days": 1}]
    assert route(itinerary(["A", "B", "B", "B", "C"])) == "A → B (2 nights) → C"
    assert route(itinerary(PORTS)).startswith("Honolulu → Kahului (overnight) → Hilo")


def row(**changes):
    base = {"codetocruiseid": "1", "name": "7-Day Hawaii", "line_code": "NCL", "line_name": "Norwegian Cruise Line",
            "ship_name": "Pride of America", "ship_code": "AM", "ship_url": "https://ncl.example/pride",
            "line_url": "https://ncl.example", "ship_image_url": "https://img.example/pride.jpg",
            "voyage_code": "24182117", "start_date": date(2027, 1, 2), "end_date": date(2027, 1, 9), "nights": 7,
            "port_names": PORTS, "regions": ["Hawaii"], "price": Decimal("4614.40"),
            "price_per_night": Decimal("659.20"), "updated_at": datetime(2026, 12, 23, tzinfo=timezone.utc), "found": 12}
    return {**base, **changes}


def test_a_card_has_what_the_page_draws():
    c = card(row())
    assert c == {"name": "7-Day Hawaii", "line": "Norwegian Cruise Line", "ship": "Pride of America",
                 "image": "https://img.example/pride.jpg", "start": "2027-01-02", "end": "2027-01-09", "nights": 7,
                 "itinerary": itinerary(PORTS), "price": "4614.40", "per_night": "659.20", "id": "NCL20270102AM7",
                 "links": [{"kind": "book", "url": "https://www.cayole.com/Cruise-Files/Booking/Num_Passengers.php?Sailing_ID=NCL20270102AM7"}]}


def test_the_sailing_id_matches_cayoles_example():
    assert sailings.sailing_id(row(line_code="RCC", ship_code="NV", start_date=date(2026, 12, 24), nights=4)) == "RCC20261224NV4"


def test_without_a_ship_code_a_card_links_the_official_pages():
    c = card(row(price=None, price_per_night=None, ship_code=None))
    assert (c["price"], c["per_night"], c["id"]) == (None, None, None)
    assert c["links"] == [{"kind": "ship", "url": "https://ncl.example/pride"}]
    assert card(row(ship_code=None, ship_url=None))["links"] == [{"kind": "line", "url": "https://ncl.example"}]


def test_claude_reads_the_matches_in_brief():
    out = json.loads(sailings.for_model([row()], Filters(sort="cheapest")))
    assert out["matched"] == 12 and out["shown"] == 1 and out["prices_as_of"] == "2026-12-23"
    assert out["sailings"][0]["from_price_usd_for_2_adults"] == "4614.40"
    assert out["sailings"][0]["itinerary"].startswith("Honolulu → Kahului (overnight)")
    assert json.loads(sailings.for_model([], Filters()))["matched"] == 0


# --- the two asks: search, then answer ---


class FakeStream:
    def __init__(self, reply):
        self.reply = reply

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        async def events():
            yield SimpleNamespace(type="message_start", message=SimpleNamespace(usage=SimpleNamespace(input_tokens=self.reply["in"])))
            for block in self.reply["content"]:
                if block.type == "text":
                    yield SimpleNamespace(type="text", text=block.text)
        return events()

    async def get_final_message(self):
        return SimpleNamespace(content=self.reply["content"], stop_reason=self.reply["stop"],
                               usage=SimpleNamespace(input_tokens=self.reply["in"], output_tokens=self.reply["out"]))


class FakeClient:
    def __init__(self, *replies):
        self.replies, self.asks = list(replies), []
        self.messages = self

    def stream(self, **kwargs):
        self.asks.append(kwargs)
        return FakeStream(self.replies.pop(0))


def text(t):
    return SimpleNamespace(type="text", text=t)


def tool_use(args, id_="t1", name="search_sailings"):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=args)


class FakeSailings:
    def __init__(self):
        self.args = []

    async def search(self, args):
        self.args.append(args)
        return Result('{"matched": 12}', [card(row()), card(row()), card(row()), card(row())], 12)


def bedrock(client):
    b = Bedrock.__new__(Bedrock)
    b.client, b.model, b.max_tokens, b.extra = client, "m", 500, {}
    return b


async def collect(b, answer, found):
    return "".join([p async for p in b.stream("Hawaii cruises in January?", [], [], answer, sailings=found)])


async def test_a_sailing_question_searches_once_then_answers_with_both_asks_counted():
    client = FakeClient(
        {"content": [tool_use({"region": "Hawaii"})], "stop": "tool_use", "in": 1000, "out": 40},
        {"content": [text("I found 12 Hawaii sailings.")], "stop": "end_turn", "in": 1600, "out": 30},
    )
    found, answer = FakeSailings(), Answer()
    assert await collect(bedrock(client), answer, found) == "I found 12 Hawaii sailings."
    assert found.args == [{"region": "Hawaii"}]
    assert (answer.searches, len(answer.sailings)) == (1, 3)  # the page shows 3
    assert (answer.usage.input_tokens, answer.usage.output_tokens, answer.usage.stop_reason) == (2600, 70, "end_turn")
    first, second = client.asks
    assert first["tools"][0]["name"] == "search_sailings" and "tool_choice" not in first
    assert second["tool_choice"] == {"type": "none"}
    assert second["messages"][-2] == {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": "search_sailings", "input": {"region": "Hawaii"}}]}
    assert second["messages"][-1] == {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": '{"matched": 12}'}]}


async def test_a_second_search_in_one_ask_is_refused():
    client = FakeClient(
        {"content": [tool_use({"region": "Hawaii"}), tool_use({"region": "Alaska"}, "t2")], "stop": "tool_use", "in": 10, "out": 5},
        {"content": [text("Here you go.")], "stop": "end_turn", "in": 20, "out": 5},
    )
    found = FakeSailings()
    await collect(bedrock(client), Answer(), found)
    assert len(found.args) == 1
    assert client.asks[1]["messages"][-1]["content"][1]["is_error"] is True


async def test_an_ordinary_question_is_asked_once():
    client = FakeClient({"content": [text("Deck 10 has the pool.")], "stop": "end_turn", "in": 900, "out": 12})
    answer = Answer()
    assert await collect(bedrock(client), answer, FakeSailings()) == "Deck 10 has the pool."
    assert len(client.asks) == 1 and answer.searches == 0 and answer.sailings == []
    assert (answer.usage.input_tokens, answer.usage.output_tokens) == (900, 12)


async def test_without_sailings_there_is_no_tool():
    client = FakeClient({"content": [text("Hi!")], "stop": "end_turn", "in": 5, "out": 1})
    answer = Answer()
    assert "".join([p async for p in bedrock(client).stream("Hi", [], [], answer)]) == "Hi!"
    assert "tools" not in client.asks[0]


# --- the query, against a throwaway Postgres ---

URL = os.getenv("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not URL, reason="set TEST_DATABASE_URL to a throwaway Postgres")
MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"


def up(name: str) -> str:
    return (MIGRATIONS / name).read_text().split("-- migrate:up")[1].split("-- migrate:down")[0]


SAILINGS = [  # id, line, ship, name, start, nights, ports, regions, price
    ("past", "22", "1", "Old Caribbean", "2026-12-20", 7, ["Miami", "Nassau", "Miami"], ["Caribbean"], 900),
    ("icon-mar", "22", "1", "7 Night Eastern Caribbean", "2027-03-06", 7, ["Miami, Florida", "St. Thomas", "Perfect Day at CocoCay", "Miami, Florida"], ["Caribbean", "North America"], 2987.86),
    ("icon-apr", "22", "1", "7 Night Western Caribbean", "2027-04-10", 7, ["Miami, Florida", "Cozumel", "Roatan", "Miami, Florida"], ["North America", "Caribbean"], 2500),
    ("wonder", "22", "2", "4 Night Bahamas", "2027-03-02", 4, ["Port Canaveral, Florida", "Nassau", "Port Canaveral, Florida"], ["Bahamas"], 1100),
    ("hal-alaska", "15", "3", "7 Day Alaska", "2027-06-05", 7, ["Seattle", "Juneau", "Juneau", "Ketchikan", "Seattle"], ["Alaska"], None),
]


@pytest.fixture
async def found():
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS sailings, chunks, cabins, ports, ships, cruise_lines")
        for name in ("0001_extensions.sql", "0004_lookup_tables.sql", "0006_sailings.sql"):
            conn.execute(up(name))
        conn.execute("INSERT INTO cruise_lines VALUES ('22', 'RCC', 'Royal Caribbean', 'https://rc.example'), "
                     "('15', 'HAL', 'Holland America Line', 'https://hal.example')")
        conn.execute("INSERT INTO ships (ship_id, name, code, line_id, line_code, website) VALUES "
                     "('1', 'Icon of the Seas', 'IC', '22', 'RCC', 'https://icon.example'), "
                     "('2', 'Wonder of the Seas', 'WN', '22', 'RCC', NULL), "
                     "('3', 'Eurodam', 'ED', '15', 'HAL', 'https://eurodam.example')")
        ships = {"1": "Icon of the Seas", "2": "Wonder of the Seas", "3": "Eurodam"}
        for id_, line, ship, name, start, nights, ports, regions, price in SAILINGS:
            start_date = date.fromisoformat(start)
            conn.execute(
                """INSERT INTO sailings (codetocruiseid, name, line_id, line_name, ship_id, ship_name, ship_image_url,
                       start_date, end_date, nights, port_names, port_ids, start_port, end_port, regions, price, price_per_night)
                   VALUES (%s, %s, %s, %s, %s, %s, 'https://img.example/x.jpg', %s, %s::date + %s, %s, %s, '[]', %s, %s, %s, %s,
                           round(%s::numeric / %s, 2))""",
                (id_, name, line, "Royal Caribbean" if line == "22" else "Holland America Line", ship, ships[ship],
                 start_date, start_date, nights, nights, json.dumps(ports), ports[0], ports[-1], json.dumps(regions),
                 price, price, nights))
    p = AsyncConnectionPool(URL, min_size=1, max_size=2, open=False)
    await p.open()
    yield PostgresSailings(p)
    await p.close()


async def ids(search, **args):
    result = await search.search(args, today=TODAY)
    return [c["name"] for c in result.cards], result.matched


@needs_db
async def test_only_sailings_from_today_soonest_first_three_shown(found):
    names, matched = await ids(found)
    assert matched == 4 and len(names) == 3
    assert names == ["4 Night Bahamas", "7 Night Eastern Caribbean", "7 Night Western Caribbean"]


@needs_db
async def test_each_filter_narrows_the_search(found):
    assert await ids(found, line="HAL") == (["7 Day Alaska"], 1)
    assert await ids(found, ship="icon") == (["7 Night Eastern Caribbean", "7 Night Western Caribbean"], 2)
    assert await ids(found, departs_from="Miami") == (["7 Night Eastern Caribbean", "7 Night Western Caribbean"], 2)
    assert await ids(found, visits="Cozumel") == (["7 Night Western Caribbean"], 1)
    assert await ids(found, region="caribbean") == (["7 Night Eastern Caribbean", "7 Night Western Caribbean"], 2)
    assert await ids(found, from_date="2027-03-01", to_date="2027-03-31") == (["4 Night Bahamas", "7 Night Eastern Caribbean"], 2)
    assert await ids(found, max_nights=5) == (["4 Night Bahamas"], 1)
    assert await ids(found, min_nights=7, max_price=2600) == (["7 Night Western Caribbean"], 1)
    assert await ids(found, region="Antarctica") == ([], 0)


@needs_db
async def test_sorts(found):
    assert (await ids(found, sort="cheapest"))[0] == ["4 Night Bahamas", "7 Night Western Caribbean", "7 Night Eastern Caribbean"]
    assert (await ids(found, sort="best_per_night"))[0][0] == "4 Night Bahamas"  # 275 a night


@needs_db
async def test_cards_carry_codes_links_and_overnights(found):
    result = await found.search({"line": "HAL"}, today=TODAY)
    c = result.cards[0]
    assert (c["id"], c["price"]) == ("HAL20270605ED7", None)
    assert c["links"][0]["url"].endswith("Num_Passengers.php?Sailing_ID=HAL20270605ED7")
    assert c["itinerary"][1] == {"port": "Juneau", "days": 2}
