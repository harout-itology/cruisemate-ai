"""The chat_answers table (the per-IP limits, the budgets, and feedback) and the guests table.

reserve() checks every limit and records the new answer in one transaction,
under a lock, so two questions arriving together cannot both slip under a
limit. The new row holds the most the answer can cost until finish() writes
the real cost.
"""

import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal

import psycopg
from psycopg_pool import AsyncConnectionPool

from .guests import Guest
from .settings import Limits

log = logging.getLogger("cruisemate.api")

LOCK_KEY = 4_172_801  # any fixed number: serializes reserve() across API processes


@dataclass(frozen=True)
class Refused:
    status: int
    message: str


CHECK = """
SELECT
  count(*) FILTER (WHERE ip_hash = %(ip)s AND created_at > now() - interval '1 minute'),
  count(*) FILTER (WHERE ip_hash = %(ip)s AND created_at > now() - interval '1 day'),
  coalesce(sum(cost_usd) FILTER (WHERE created_at >= date_trunc('day', now(), 'UTC')), 0),
  coalesce(sum(cost_usd) FILTER (WHERE created_at >= date_trunc('week', now(), 'UTC')), 0),
  coalesce(sum(cost_usd) FILTER (WHERE created_at >= date_trunc('month', now(), 'UTC')), 0)
FROM chat_answers
WHERE created_at >= least(date_trunc('month', now(), 'UTC'),
                          date_trunc('week', now(), 'UTC'),
                          now() - interval '1 day')
"""


def refusal(limits: Limits, counts: tuple, reserve_usd: Decimal) -> Refused | None:
    """Which limit, if any, stops this question. Budgets are checked with the new answer's maximum included."""
    minute, day, spent_day, spent_week, spent_month = counts
    if minute >= limits.per_ip_minute:
        return Refused(429, "Too many questions. Try again in a minute.")
    if day >= limits.per_ip_day:
        return Refused(429, "You've reached today's question limit. Please come back tomorrow.")
    if spent_month + reserve_usd > limits.budget_month:
        return Refused(503, "The chat has reached its monthly limit. Please come back next month.")
    if spent_week + reserve_usd > limits.budget_week:
        return Refused(503, "The chat has reached its weekly limit. Please come back next week.")
    if spent_day + reserve_usd > limits.budget_day:
        return Refused(503, "The chat has reached its daily limit. Please come back tomorrow.")
    return None


SEEN = """
INSERT INTO guests (ip_hash, device, os, country_code, questions_count)
VALUES (%(ip_hash)s, %(device)s, %(os)s, %(country_code)s, 1)
ON CONFLICT (ip_hash, device, os) DO UPDATE
SET questions_count = guests.questions_count + 1, last_seen_at = now(),
    country_code = coalesce(excluded.country_code, guests.country_code)
"""
SPENT = """
UPDATE guests SET total_cost_usd = total_cost_usd + %(cost)s
WHERE ip_hash = %(ip_hash)s AND device = %(device)s AND os = %(os)s
"""


class Store:
    def __init__(self, pool: AsyncConnectionPool, limits: Limits):
        self.pool = pool
        self.limits = limits

    async def _guest(self, conn: psycopg.AsyncConnection, query: str, guest: Guest, **values) -> None:
        """The guests table is only statistics: a problem with it never stops an answer."""
        try:
            async with conn.transaction():
                await conn.execute(query, {**vars(guest), **values})
        except psycopg.Error:
            log.exception("could not update the guest")

    async def reserve(self, guest: Guest, reserve_usd: Decimal) -> uuid.UUID | Refused:
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
            counts = await (await conn.execute(CHECK, {"ip": guest.ip_hash})).fetchone()
            refused = refusal(self.limits, counts, reserve_usd)
            if refused:
                return refused
            answer_id = uuid.uuid4()
            await conn.execute(
                "INSERT INTO chat_answers (id, ip_hash, model, cost_usd) VALUES (%s, %s, %s, %s)",
                (answer_id, guest.ip_hash, self.limits.model, reserve_usd),
            )
            await self._guest(conn, SEEN, guest)
            return answer_id

    async def finish(self, answer_id: uuid.UUID, guest: Guest, status: str, input_tokens: int | None,
                     output_tokens: int | None, cost_usd: Decimal | None) -> None:
        """Record how the answer ended. Without a known cost, the reserved maximum stays."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """UPDATE chat_answers
                   SET status = %s, input_tokens = %s, output_tokens = %s,
                       cost_usd = coalesce(%s, cost_usd), finished_at = now()
                   WHERE id = %s
                   RETURNING cost_usd""",
                (status, input_tokens, output_tokens, cost_usd, answer_id),
            )
            if row := await cur.fetchone():
                await self._guest(conn, SPENT, guest, cost=row[0])

    async def rate(self, answer_id: uuid.UUID, rating: str) -> bool:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE chat_answers SET rating = %s WHERE id = %s AND status = 'done'", (rating, answer_id)
            )
            return cur.rowcount == 1

    async def clean_up(self) -> None:
        """Forget IPs after 2 days (only the 24-hour limit needs them) rows after 35
        (enough for the month), and guests not seen for 12 months."""
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE chat_answers SET ip_hash = NULL WHERE ip_hash IS NOT NULL AND created_at < now() - interval '2 days'"
            )
            await conn.execute("DELETE FROM chat_answers WHERE created_at < now() - interval '35 days'")
        async with self.pool.connection() as conn:
            await conn.execute("DELETE FROM guests WHERE last_seen_at < now() - interval '12 months'")
