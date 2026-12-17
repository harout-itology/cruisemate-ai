"""Limit and budget checks. The SQL tests need a throwaway Postgres (they wipe
chat_answers): set TEST_DATABASE_URL, as for the ingest tests (see README)."""

import os
import uuid
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from cruisemate_api.settings import load_limits
from cruisemate_api.store import Refused, Store, refusal

MODEL_ENV = {"CHAT_MODEL": "test-model", "CHAT_PRICE_INPUT": "1.00", "CHAT_PRICE_OUTPUT": "5.00"}
LIMITS = replace(load_limits(env=MODEL_ENV), per_ip_minute=2, per_ip_day=3,
                 budget_day=Decimal("1"), budget_week=Decimal("5"), budget_month=Decimal("15"))
D = Decimal


def counts(minute=0, day=0, spent_day="0", spent_week="0", spent_month="0"):
    return (minute, day, D(spent_day), D(spent_week), D(spent_month))


@pytest.mark.parametrize("state, expected", [
    (counts(), None),
    (counts(minute=2), 429),
    (counts(day=3), 429),
    (counts(spent_day="0.999"), 503),            # the new answer's maximum would pass $1
    (counts(spent_day="0.5", spent_week="4.999"), 503),
    (counts(spent_month="14.999"), 503),
])
def test_refusal(state, expected):
    result = refusal(LIMITS, state, D("0.002"))
    assert (result.status if result else None) == expected


def test_refusal_messages_say_when_to_come_back():
    assert "tomorrow" in refusal(LIMITS, counts(spent_day="1"), D("0.01")).message
    assert "next week" in refusal(LIMITS, counts(spent_week="5"), D("0.01")).message
    assert "next month" in refusal(LIMITS, counts(spent_month="15"), D("0.01")).message


# ---------- against a real database ----------

URL = os.getenv("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not URL, reason="set TEST_DATABASE_URL to a throwaway Postgres")
MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "0004_chat_answers.sql"


@pytest.fixture
async def store():
    up = MIGRATION.read_text().split("-- migrate:up")[1].split("-- migrate:down")[0]
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS chat_answers")
        conn.execute(up)
    pool = AsyncConnectionPool(URL, min_size=1, max_size=4, open=False)
    await pool.open()
    yield Store(pool, LIMITS)
    await pool.close()


async def sql(store, query, *params):
    async with store.pool.connection() as conn:
        cur = await conn.execute(query, params)
        return await cur.fetchall() if cur.description else None


@needs_db
async def test_per_ip_limits(store):
    assert isinstance(await store.reserve("ip1", D("0.001")), uuid.UUID)
    assert isinstance(await store.reserve("ip1", D("0.001")), uuid.UUID)
    assert (await store.reserve("ip1", D("0.001"))).status == 429  # 2 a minute
    assert isinstance(await store.reserve("ip2", D("0.001")), uuid.UUID)  # others are not affected
    await sql(store, "UPDATE chat_answers SET created_at = now() - interval '2 minutes'")
    assert isinstance(await store.reserve("ip1", D("0.001")), uuid.UUID)
    await sql(store, "UPDATE chat_answers SET created_at = now() - interval '2 minutes'")
    assert (await store.reserve("ip1", D("0.001"))).message.endswith("come back tomorrow.")  # 3 a day


@needs_db
async def test_budget_counts_reservations_and_real_costs(store):
    first = await store.reserve("a", D("0.60"))
    assert isinstance(await store.reserve("b", D("0.60")), Refused)  # 0.60 + 0.60 > $1 while the first is running
    await store.finish(first, "done", 100, 20, D("0.10"))  # it really cost 0.10
    assert isinstance(await store.reserve("b", D("0.60")), uuid.UUID)


@needs_db
async def test_an_answer_without_a_known_cost_keeps_its_reservation(store):
    answer = await store.reserve("a", D("0.40"))
    await store.finish(answer, "stopped", None, None, None)
    assert await sql(store, "SELECT status, cost_usd FROM chat_answers") == [("stopped", D("0.400000"))]


@needs_db
async def test_week_and_month_include_earlier_days(store):
    await sql(store, "INSERT INTO chat_answers (id, model, cost_usd, created_at, status) "
                     "VALUES (%s, 'm', 4.95, date_trunc('week', now(), 'UTC'), 'done')", uuid.uuid4())
    is_monday = (await sql(store, "SELECT date_trunc('day', now(), 'UTC') = date_trunc('week', now(), 'UTC')"))[0][0]
    result = await store.reserve("a", D("0.10"))
    assert isinstance(result, Refused)
    assert ("tomorrow" if is_monday else "next week") in result.message


@needs_db
async def test_feedback_only_for_finished_answers(store):
    answer = await store.reserve("a", D("0.01"))
    assert not await store.rate(answer, "up")  # still running
    await store.finish(answer, "done", 1, 1, D("0.001"))
    assert await store.rate(answer, "down")
    assert not await store.rate(uuid.uuid4(), "up")


@needs_db
async def test_clean_up_forgets_ips_then_rows(store):
    old, older = uuid.uuid4(), uuid.uuid4()
    for answer_id, age in ((old, "3 days"), (older, "40 days")):
        await sql(store, "INSERT INTO chat_answers (id, ip_hash, model, cost_usd, created_at) "
                         "VALUES (%s, 'ip', 'm', 0, now() - %s::interval)", answer_id, age)
    await store.reserve("ip", D("0.01"))
    await store.clean_up()
    rows = dict(await sql(store, "SELECT id, ip_hash FROM chat_answers"))
    assert rows.get(old, "gone") is None and older not in rows and len(rows) == 2
