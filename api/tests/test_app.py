import asyncio
import json
import uuid
from dataclasses import replace
from decimal import Decimal

import httpx
import pytest

from cruisemate_api.app import choices, client_ip, create_app, estimate_tokens, hash_ip
from cruisemate_api.guests import Guest
from cruisemate_api.llm import (Answer, Turn, Usage, cited, language_ok, links, messages, needs_english,
                                question_language, with_sources)
from cruisemate_api.search import Names, Chunk, Found, join_parts, needs_link, one_per_answer, search_text
from cruisemate_api.settings import load_limits
from cruisemate_api.store import Refused

# The model settings normally come from .env.
MODEL_ENV = {"CHAT_MODEL": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
             "CHAT_PRICE_INPUT": "1.00", "CHAT_PRICE_OUTPUT": "5.00"}
LIMITS = load_limits(env=MODEL_ENV)


class FakeStore:
    def __init__(self, outcome=None):
        self.outcome = outcome
        self.reserved, self.finished, self.ratings = [], [], []

    async def reserve(self, guest, reserve_usd):
        self.guest = guest
        self.reserved.append((guest.ip_hash, reserve_usd))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome or uuid.UUID(int=1)

    async def finish(self, answer_id, guest, status, input_tokens, output_tokens, cost):
        self.finished.append((answer_id, status, input_tokens, output_tokens, cost))

    async def rate(self, answer_id, rating):
        self.ratings.append((answer_id, rating))
        return answer_id == uuid.UUID(int=1)


class FakeModel:
    def __init__(self, pieces=("Hello ", "sailor"), stop_reason="end_turn", error=None, delay=0):
        self.pieces, self.stop_reason, self.error, self.delay = pieces, stop_reason, error, delay
        self.calls = []

    async def stream(self, question, history, sources, answer: Answer, sailings=None):
        self.calls.append((question, history))
        self.sailings = sailings
        self.sources = sources
        answer.usage.input_tokens = 100
        for piece in self.pieces:
            await asyncio.sleep(self.delay)
            yield piece
        if self.error:
            raise self.error
        answer.usage.output_tokens = 20
        answer.usage.stop_reason = self.stop_reason

    async def to_english(self, text):
        self.translated = text
        return "Which deck has the spa?", Usage(30, 10, "end_turn")


CHUNKS = [Chunk("a", "Icon of the Seas deck plan, Deck 10", "Deck 10 has ...", "https://example.com/icon", 0.75,
                "deck_plan", "Icon of the Seas", "Royal Caribbean", "https://example.com"),
          Chunk("b", "Royal Caribbean FAQ: Wifi", "Wifi is ...", "https://example.com/faq", 0.6,
                "faq", None, "Royal Caribbean", "https://example.com")]


class FakeSearch:
    def __init__(self, chunks=(), error=None, named=(), choices=None):
        self.chunks, self.error, self.named, self.choices = list(chunks), error, list(named), choices
        self.texts = []

    async def find(self, text):
        self.texts.append(text)
        if self.error:
            raise self.error
        return Found(self.chunks, best_similarity=0.75 if self.chunks else 0.12, embed_tokens=10, named=self.named,
                     choices=self.choices)


def client(store=None, model=None, limits=LIMITS, search=None):
    app = create_app(limits, store or FakeStore(), model or FakeModel(), search or FakeSearch(), b"secret")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def parse(body: str) -> list[tuple[str, dict]]:
    events = []
    for raw in body.strip().split("\n\n"):
        kind, data = "message", {}
        for line in raw.split("\n"):
            if line.startswith("event: "):
                kind = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        events.append((kind, data))
    return events


async def test_streams_the_answer_then_done_and_records_the_real_cost():
    store = FakeStore()
    async with client(store) as c:
        r = await c.post("/api/chat", json={"question": "Hi?"}, headers={"x-forwarded-for": "1.2.3.4"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert parse(r.text) == [("message", {"text": "Hello "}), ("message", {"text": "sailor"}),
                             ("done", {"answer_id": str(uuid.UUID(int=1)), "links": []})]
    assert store.reserved[0][0] == hash_ip("1.2.3.4", b"secret")
    embed_cost = Found(embed_tokens=10).embed_cost
    assert store.finished == [(uuid.UUID(int=1), "done", 100, 20, LIMITS.cost(100, 20) + embed_cost)]


async def test_reserves_the_most_the_answer_can_cost():
    store = FakeStore()
    async with client(store) as c:
        await c.post("/api/chat", json={"question": "Hi?"})
    reserved = store.reserved[0][1]
    assert reserved >= LIMITS.cost(LIMITS.search_top_k * 500, LIMITS.answer_max_tokens)  # room for 5 full sources
    assert reserved > LIMITS.cost(100, 20)  # more than the answer really cost


async def test_a_limit_refuses_with_its_status_and_message():
    store = FakeStore(Refused(429, "Too many questions. Try again in a minute."))
    model = FakeModel()
    async with client(store, model) as c:
        r = await c.post("/api/chat", json={"question": "Hi?"})
    assert r.status_code == 429 and r.json() == {"message": "Too many questions. Try again in a minute."}
    assert model.calls == []


async def test_database_down_means_busy_not_an_unlimited_answer():
    model = FakeModel()
    async with client(FakeStore(RuntimeError("db down")), model) as c:
        r = await c.post("/api/chat", json={"question": "Hi?"})
    assert r.status_code == 503 and model.calls == []


@pytest.mark.parametrize("question, message", [
    ("x" * (LIMITS.question_max_chars + 1), "Please shorten your question"),
    ("   ", "Type a question first."),
])
async def test_rejects_bad_questions(question, message):
    async with client() as c:
        r = await c.post("/api/chat", json={"question": question})
    assert r.status_code == 422 and r.json()["message"].startswith(message)


async def test_malformed_body_gets_a_readable_message():
    async with client() as c:
        r = await c.post("/api/chat", json={"history": "nope"})
    assert r.status_code == 422 and isinstance(r.json()["message"], str)


async def test_sends_only_the_last_turns_of_history():
    model = FakeModel()
    history = [{"question": f"q{i}", "answer": f"a{i}"} for i in range(6)]
    async with client(model=model) as c:
        await c.post("/api/chat", json={"question": "Next?", "history": history})
    question, sent = model.calls[0]
    assert question == "Next?"
    assert [t.question for t in sent] == [f"q{i}" for i in range(6 - LIMITS.history_max_turns, 6)]


async def test_a_failed_answer_ends_with_an_error_and_keeps_the_reserved_cost():
    store = FakeStore()
    async with client(store, FakeModel(error=RuntimeError("bedrock down"))) as c:
        r = await c.post("/api/chat", json={"question": "Hi?"})
    assert parse(r.text)[-1] == ("error", {"message": "Sorry, something went wrong. Please try again."})
    assert store.finished[0][1] == "failed" and store.finished[0][4] is None


async def test_a_slow_answer_times_out():
    store = FakeStore()
    limits = replace(LIMITS, answer_timeout_seconds=0.05)
    async with client(store, FakeModel(pieces=["a"] * 10, delay=0.02), limits) as c:
        r = await c.post("/api/chat", json={"question": "Hi?"})
    assert parse(r.text)[-1] == ("error", {"message": "That took too long. Please try again."})
    assert store.finished[0][1] == "failed"


async def test_a_model_refusal_is_shown_as_an_error():
    async with client(model=FakeModel(stop_reason="refusal")) as c:
        r = await c.post("/api/chat", json={"question": "Hi?"})
    assert parse(r.text)[-1][0] == "error"


async def test_busy_when_the_queue_is_full():
    limits = replace(LIMITS, concurrent_answers=1, queue_size=0)
    model = FakeModel(delay=0.05)
    async with client(model=model, limits=limits) as c:
        first, second = await asyncio.gather(
            c.post("/api/chat", json={"question": "One?"}),
            c.post("/api/chat", json={"question": "Two?"}),
        )
    assert sorted([first.status_code, second.status_code]) == [200, 503]


async def test_feedback():
    store = FakeStore()
    async with client(store) as c:
        ok = await c.post("/api/feedback", json={"answer_id": str(uuid.UUID(int=1)), "rating": "up"})
        missing = await c.post("/api/feedback", json={"answer_id": str(uuid.UUID(int=2)), "rating": "down"})
        bad = await c.post("/api/feedback", json={"answer_id": str(uuid.UUID(int=1)), "rating": "meh"})
    assert (ok.status_code, missing.status_code, bad.status_code) == (204, 404, 422)


def test_client_ip_uses_the_address_caddy_added():
    class R:
        def __init__(self, xff):
            self.headers = {"x-forwarded-for": xff} if xff else {}
            self.client = type("C", (), {"host": "10.0.0.5"})()
    assert client_ip(R("6.6.6.6, 1.2.3.4")) == "1.2.3.4"  # a visitor can't fake it by sending their own header
    assert client_ip(R(None)) == "10.0.0.5"


def test_ip_hash_is_keyed_and_stable():
    assert hash_ip("1.2.3.4", b"a") == hash_ip("1.2.3.4", b"a") != hash_ip("1.2.3.4", b"b")
    assert "1.2.3.4" not in hash_ip("1.2.3.4", b"a")


async def test_the_guest_is_saved_with_device_and_country_but_no_address():
    store = FakeStore()
    app = create_app(LIMITS, store, FakeModel(), FakeSearch(), b"secret", country={"1.2.3.4": "US"}.get)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        await c.post("/api/chat", json={"question": "Hi?"}, headers={
            "x-forwarded-for": "1.2.3.4", "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/140"})
    assert store.guest == Guest(hash_ip("1.2.3.4", b"secret"), "desktop", "windows", "US")


def test_history_becomes_alternating_messages():
    sent = messages("q3", [Turn("q1", "a1")], [])
    assert sent[:2] == [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}]
    assert sent[2] == {"role": "user", "content": "<sources>none found</sources>\n\n<question>q3</question>"}


def test_sources_are_numbered_and_escaped():
    text = with_sources("Is <b> ok?", [Chunk("a", 'Deck "10"', "Pool & spa", None, 0.8), CHUNKS[1]])
    assert '<source number="1" title="Deck &quot;10&quot;">\nPool &amp; spa\n</source>' in text
    assert '<source number="2" title="Royal Caribbean FAQ: Wifi">' in text
    assert text.endswith("<question>Is &lt;b&gt; ok?</question>")


@pytest.mark.parametrize("answer, count, expected", [
    ("Deck 10 has a pool [2]. Wifi too [1][2].", 2, [2, 1]),
    ("Both [1, 2] say so, and [3] does not exist.", 2, [1, 2]),
    ("No sources here.", 2, []),
    ("A list [1]\n- item [a]", 1, [1]),
])
def test_cited_numbers(answer, count, expected):
    assert cited(answer, count) == expected


def test_follow_ups_search_with_the_previous_question():
    assert search_text("How many decks does it have?", "Tell me about Wonder of the Seas") == \
        "Tell me about Wonder of the Seas\nHow many decks does it have?"
    assert search_text("Hi", None) == "Hi"


SHIP = {"kind": "ship", "name": "Icon of the Seas", "url": "https://example.com/icon"}
LINE = {"kind": "line", "name": "Royal Caribbean", "url": "https://example.com"}


async def test_the_links_are_what_search_names_not_what_the_answer_cites():
    model = FakeModel(pieces=("On Royal Caribbean, deck 10 has a pool ", "[2]."))
    search = FakeSearch(CHUNKS, named=[SHIP, LINE])
    history = [{"question": "Tell me about Icon of the Seas", "answer": "It is big."}]
    async with client(model=model, search=search) as c:
        r = await c.post("/api/chat", json={"question": "And deck 10?", "history": history})
    assert search.texts == ["Tell me about Icon of the Seas\nAnd deck 10?"]
    assert model.sources == CHUNKS
    assert parse(r.text)[-1] == ("done", {"answer_id": str(uuid.UUID(int=1)), "links": [SHIP, LINE]})


def test_a_general_question_gets_no_link():
    assert links([]) == []


def test_a_question_about_a_line_gets_only_its_website():
    assert links([LINE]) == [LINE]


def test_a_question_about_ships_gets_their_pages_first_and_each_link_once():
    other = {"kind": "ship", "name": "Utopia of the Seas", "url": "https://example.com/utopia"}
    assert links([SHIP, LINE, other, LINE]) == [SHIP, other, LINE]


def test_names_match_ships_and_what_visitors_call_lines():
    names = Names([{"kind": "line", "name": "Norwegian Cruise Line", "url": "https://ncl.example"},
                   {"kind": "line", "name": "Holland America Line", "url": "https://hal.example"},
                   {"kind": "ship", "name": "Icon of the Seas", "url": "https://icon.example"}])
    assert [l["name"] for l in names.find("How big is icon of the seas?")] == ["Icon of the Seas"]
    assert [l["name"] for l in names.find("Wifi on NCL vs Holland America?")] == \
        ["Norwegian Cruise Line", "Holland America Line"]
    assert names.find("What should I pack?") == []
    assert names.find("Is Norwegiana a word?") == []


def test_a_named_ship_brings_its_cruise_line_along():
    names = Names([{"kind": "ship", "name": "Icon of the Seas", "url": "https://icon.example",
                    "line_name": "Royal Caribbean", "line_url": "https://rc.example"}])
    assert names.find("How big is Icon of the Seas?") == [
        {"kind": "ship", "name": "Icon of the Seas", "url": "https://icon.example"},
        {"kind": "line", "name": "Royal Caribbean", "url": "https://rc.example"}]


FLEET = Names([
    {"kind": "line", "name": "Carnival Cruise Line", "url": "https://carnival.example"},
    {"kind": "line", "name": "Princess Cruises", "url": "https://princess.example"},
    *({"kind": "ship", "name": f"Carnival Ship {i}", "url": f"https://carnival.example/{i}",
       "line_name": "Carnival Cruise Line", "line_url": "https://carnival.example"} for i in range(1, 9))])


def offered(question, on_topic=True):
    return FLEET.choices(question, on_topic)


LINES = {"kind": "line", "names": ["Carnival Cruise Line", "Princess Cruises"]}
SHIPS = {"kind": "ship", "names": [f"Carnival Ship {i}" for i in range(1, 7)]}


@pytest.mark.parametrize("question, expected", [
    # 1. General questions offer the cruise lines.
    ("What should I pack?", LINES),
    ("How long are cruises?", LINES),
    # 2. Questions about a line offer at most six of its ships.
    ("Tell me about Carnival Cruise Line", SHIPS),
    ("Does Carnival allow alcohol?", SHIPS),
    ("What should I pack? (Carnival Cruise Line)", SHIPS),
    ("Tell me about Princess", None),  # no ships known
    # 3. Other lines offer the lines we have.
    ("Tell me about MSC", LINES),
    ("What cabins does Disney Cruise Line have?", LINES),
    # 4 to 7. Ships, decks, cabins and specific sailings offer nothing.
    ("How big is Carnival Ship 2?", None),
    ("Which deck has the pool?", None),
    ("What cabins does Carnival have?", None),
    ("What is a balcony stateroom?", None),
    ("What stateroom categories does Carnival have?", None),
    ("What is the difference between cabin categories?", None),
    ("Where does the Carnival cruise on March 5 stop?", None),
    # 8. A line's own policy is the same on every ship: no ships to pick.
    ("What is Carnival's cancellation policy?", None),
    ("Can I get a refund from Carnival?", None),
    ("What is the cancellation policy?", LINES),
    # A follow-up: the latest question counts, the previous one only fills in a missing name.
    ("What is Carnival?\nAnd the wifi?", SHIPS),
    ("How big is Carnival Ship 2?\nAnd the wifi?", None),
    ("How big is Carnival Ship 2?\nTell me about Carnival Cruise Line", SHIPS),
    ("How big is Carnival Ship 2?\nWhat about MSC?", LINES),
    ("What is Carnival?\nThank you!", None),
])
def test_what_each_kind_of_question_offers(question, expected):
    assert offered(question) == expected


def test_off_topic_offers_nothing_but_another_line_always_offers_ours():
    assert offered("What is the capital of France?", on_topic=False) is None
    assert offered("Tell me about MSC", on_topic=False) == LINES


@pytest.mark.parametrize("question, linked", [
    ("How much is a Carnival cruise?", True),
    ("How do I book a cabin on Carnival?", True),
    ("Where does the Carnival cruise on 5 March stop?", True),
    ("Tell me about Carnival", False),
    ("How do I book Carnival?\nIs there wifi?", False),
    ("Does Carnival sail in May?", False),
])
def test_only_booking_and_specific_sailings_link_the_official_site(question, linked):
    assert needs_link(question) is linked


def test_a_choice_asks_the_question_again_naming_it():
    offered = {"kind": "line", "names": ["Carnival Cruise Line"]}
    assert choices("What should I pack?", offered) == {
        "prompt": "Choose a cruise line for a more accurate answer:",
        "options": [{"name": "Carnival Cruise Line", "question": "What should I pack? (Carnival Cruise Line)"}]}
    ships = choices("What should I pack? (Carnival Cruise Line)", {"kind": "ship", "names": ["Carnival Ship 1"]})
    assert ships["options"][0]["question"] == "What should I pack? (Carnival Ship 1)"
    assert choices("Что взять с собой?", offered)["prompt"].startswith("Выберите")
    # The prompt follows the question's language: Arabic, Armenian and German too.
    assert choices("ماذا يجب أن أحزم؟", offered)["prompt"].startswith("اختر")
    assert choices("Ի՞նչ վերցնեմ հետս", offered)["prompt"].startswith("Ընտրեք")
    assert choices("Was soll ich einpacken?", offered)["prompt"].startswith("Wählen")


async def test_the_choices_come_with_the_answer():
    search = FakeSearch(CHUNKS, choices={"kind": "line", "names": ["Carnival Cruise Line"]})
    async with client(search=search) as c:
        r = await c.post("/api/chat", json={"question": "What should I pack?"})
    assert parse(r.text)[-1][1]["choices"]["options"] == [
        {"name": "Carnival Cruise Line", "question": "What should I pack? (Carnival Cruise Line)"}]


def test_a_ship_named_like_a_city_needs_the_word_ship():
    names = Names([{"kind": "ship", "name": "Rotterdam", "url": "https://rotterdam.example"}])
    assert names.find("What is there to do in Rotterdam?") == []
    assert [l["name"] for l in names.find("How many decks does the Rotterdam ship have?")] == ["Rotterdam"]


async def test_a_failed_search_ends_with_an_error_and_never_asks_claude():
    store, model = FakeStore(), FakeModel()
    async with client(store, model, search=FakeSearch(error=RuntimeError("titan down"))) as c:
        r = await c.post("/api/chat", json={"question": "Hi?"})
    assert parse(r.text)[-1] == ("error", {"message": "Sorry, something went wrong. Please try again."})
    assert model.calls == []
    assert store.finished[0][1] == "failed" and store.finished[0][4] == 0  # nothing was spent


def test_token_estimate_is_generous():
    assert estimate_tokens("word " * 100) >= 250  # real count is about 100


def test_search_settings_load():
    assert (LIMITS.search_mode, LIMITS.search_top_k, LIMITS.search_candidates) == ("hybrid", 5, 20)
    assert 0 < LIMITS.search_min_similarity < 1


def test_limits_file_loads_and_costs_add_up():
    assert LIMITS.budget_day == Decimal("1.00") and LIMITS.budget_week == Decimal("5.00")
    assert LIMITS.budget_month == Decimal("15.00")
    assert LIMITS.cost(1_000_000, 0) == LIMITS.price_input
    assert LIMITS.cost(0, 1_000_000) == LIMITS.price_output


def test_model_and_prices_come_from_env():
    env = {"CHAT_MODEL": "us.anthropic.claude-haiku-5-5", "CHAT_EFFORT": "low",
           "CHAT_PRICE_INPUT": "0.10", "CHAT_PRICE_OUTPUT": "0.50"}
    limits = load_limits(env=env)
    assert limits.model == "us.anthropic.claude-haiku-5-5" and limits.effort == "low"
    assert limits.price_input == Decimal("0.10") and limits.price_output == Decimal("0.50")
    assert LIMITS.effort is None  # empty CHAT_EFFORT: not sent


@pytest.mark.parametrize("missing", ["CHAT_MODEL", "CHAT_PRICE_INPUT", "CHAT_PRICE_OUTPUT"])
def test_the_api_stops_without_a_model_setting(missing):
    env = {k: v for k, v in MODEL_ENV.items() if k != missing}
    with pytest.raises(SystemExit, match=missing):
        load_limits(env=env)


def test_the_api_stops_on_a_price_that_is_not_a_number():
    with pytest.raises(SystemExit, match="must be numbers"):
        load_limits(env={**MODEL_ENV, "CHAT_PRICE_INPUT": "one dollar"})


@pytest.mark.parametrize("text, ok", [
    ("Which deck has the spa?", True),
    ("На какой палубе спа?", True),
    ("Café on Wonder of the Seas — deck 5? 🚢", True),
    ("Welche Kabinen gibt es auf der Carnival Celebration?", True),
    ("ما هو تدريب السلامة؟", True),
    ("Ի՞նչ է muster drill-ը", True),
    ("Which deck 有 the spa?", False),
    ("Ποιο κατάστρωμα έχει το σπα;", False),
])
def test_only_the_supported_scripts_pass(text, ok):
    assert language_ok(text) is ok


async def test_other_languages_are_refused_before_any_cost():
    store, model = FakeStore(), FakeModel()
    async with client(store, model) as c:
        r = await c.post("/api/chat", json={"question": "スパは何階ですか？"})
    assert r.status_code == 422 and "English, Russian, Arabic, Armenian or German" in r.json()["message"]
    assert store.reserved == [] and model.calls == []


async def test_russian_is_searched_in_english_and_the_translation_is_paid_for():
    store, model, search = FakeStore(), FakeModel(), FakeSearch()
    async with client(store, model, search=search) as c:
        r = await c.post("/api/chat", json={"question": "На какой палубе спа?"})
    assert parse(r.text)[-1][0] == "done"
    assert model.translated == "На какой палубе спа?" and search.texts == ["Which deck has the spa?"]
    assert model.calls[0][0] == "На какой палубе спа?"  # Claude still answers the question as asked
    embed_cost = Found(embed_tokens=10).embed_cost
    assert store.finished[0][4] == LIMITS.cost(100, 20) + LIMITS.cost(30, 10) + embed_cost


async def test_english_is_not_translated():
    model, search = FakeModel(), FakeSearch()
    async with client(model=model, search=search) as c:
        await c.post("/api/chat", json={"question": "Which deck has the spa?"})
    assert not hasattr(model, "translated") and search.texts == ["Which deck has the spa?"]
    assert needs_english("Which deck?") is False and needs_english("Какая палуба?") is True


@pytest.mark.parametrize("text, lang", [
    ("Which deck has the spa?", "en"),
    ("На какой палубе спа?", "ru"),
    ("في أي طابق يوجد السبا؟", "ar"),
    ("Ո՞ր տախտակամածին է սպա-ն", "hy"),
    ("Welches Deck hat das Spa?", "de"),
    ("Größte Schiffe?", "de"),  # no common word, but ö and ß are German letters
    ("Mardi Gras decks", "en"),  # no German hint: searched as written
])
def test_the_questions_language_is_guessed_and_non_english_is_translated(text, lang):
    assert question_language(text) == lang
    assert needs_english(text) is (lang != "en")


def faq(part, parts, title="RC FAQ: Refunds", source="rc.html", similarity=0.8):
    return {"id": f"{title}-{part}", "kind": "faq", "title": title, "source_key": source,
            "part": part, "parts": parts, "similarity": similarity, "text": f"{title}\n\npart {part}"}


def test_a_split_faq_answer_is_sent_once_with_all_its_parts():
    other = {"id": "deck", "kind": "deck_plan", "title": "Deck 5", "part": None, "parts": None}
    rows = one_per_answer([faq(3, 4), other, faq(1, 4)])
    assert [r["id"] for r in rows] == ["RC FAQ: Refunds-3", "deck"]
    assert rows[0]["wanted"] == {1, 2, 3, 4} and "wanted" not in rows[1]


def test_a_long_faq_answer_brings_only_the_parts_next_to_the_one_found():
    assert one_per_answer([faq(1, 9)])[0]["wanted"] == {1, 2}
    assert one_per_answer([faq(5, 9), faq(9, 9)])[0]["wanted"] == {4, 5, 6, 8, 9}


def test_parts_are_joined_in_order_without_the_overlap_and_gaps_are_marked():
    t = "RC FAQ: Refunds"
    texts = {2: f"{t}\n\nb\nc\nd", 1: f"{t}\n\na\nb\nc", 4: f"{t}\n\nz"}
    assert join_parts(t, texts) == f"{t}\n\na\nb\nc\nd\n...\nz"


def test_emma_is_told_todays_date():
    from datetime import date
    from cruisemate_api.llm import system_prompt
    assert system_prompt(date(2026, 12, 22)).endswith("Today's date is December 22, 2026.")


def test_a_ship_brings_its_line_into_the_search():
    from cruisemate_api.search import lines_named, with_lines
    named = [{"kind": "ship", "name": "Icon of the Seas", "url": "u"}, {"kind": "line", "name": "Royal Caribbean", "url": "v"}]
    assert lines_named(named) == ["Royal Caribbean"]
    assert with_lines("Drinks on Icon of the Seas?", ["Royal Caribbean"]) == "Drinks on Icon of the Seas?\nRoyal Caribbean"
    assert with_lines("Royal Caribbean drinks?", ["Royal Caribbean"]) == "Royal Caribbean drinks?"


def test_a_question_about_one_line_keeps_only_its_passages():
    from cruisemate_api.search import only_lines
    rows = [{"id": 1, "line_name": "Royal Caribbean"}, {"id": 2, "line_name": "Celebrity Cruises"}, {"id": 3, "line_name": None}]
    assert [r["id"] for r in only_lines(rows, ["Royal Caribbean"])] == [1, 3]
    assert only_lines(rows, ["Royal Caribbean", "Celebrity Cruises"]) == rows
    assert only_lines(rows, []) == rows


class SailingModel(FakeModel):
    """Answers as if it had searched sailings: the cards are left on the answer."""

    async def stream(self, question, history, sources, answer: Answer, sailings=None):
        async for piece in super().stream(question, history, sources, answer, sailings):
            yield piece
        answer.searches, answer.sailings = 1, [{"name": "7 Night Caribbean", "id": "RCC20270306IC7"}]


async def test_sailing_cards_reach_the_page_without_links_or_choices():
    search = FakeSearch(named=[{"kind": "line", "name": "Royal Caribbean", "url": "https://rc.example"}],
                        choices={"kind": "line", "names": ["Royal Caribbean"]})
    model = SailingModel()
    app = create_app(LIMITS, FakeStore(), model, search, b"secret", sailings=object())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post("/api/chat", json={"question": "Caribbean cruise prices in March?"})
    done = parse(r.text)[-1]
    assert done == ("done", {"answer_id": str(uuid.UUID(int=1)), "links": [],
                             "sailings": [{"name": "7 Night Caribbean", "id": "RCC20270306IC7"}]})
    assert model.sailings is not None


async def test_with_sailings_the_reserve_covers_a_second_ask():
    plain, with_tool = FakeStore(), FakeStore()
    async with client(plain) as c:
        await c.post("/api/chat", json={"question": "Hi?"})
    app = create_app(LIMITS, with_tool, FakeModel(), FakeSearch(), b"secret", sailings=object())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        await c.post("/api/chat", json={"question": "Hi?"})
    assert with_tool.reserved[0][1] > 2 * plain.reserved[0][1] - LIMITS.cost(0, 1)
