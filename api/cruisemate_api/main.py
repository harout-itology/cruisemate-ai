"""Entry point for uvicorn: `uvicorn cruisemate_api.main:app`."""

import asyncio
import contextlib
import logging

from psycopg_pool import AsyncConnectionPool

from .app import create_app
from .guests import country_lookup
from .llm import Bedrock
from .sailings import PostgresSailings
from .search import PostgresSearch, titan
from .settings import load_env, load_limits
from .store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("cruisemate.api")

CLEAN_UP_EVERY_SECONDS = 6 * 3600

env = load_env()
limits = load_limits()
pool = AsyncConnectionPool(env.database_url, min_size=1, max_size=limits.concurrent_answers + 2, open=False)
store = Store(pool, limits)


async def clean_up_forever():
    while True:
        try:
            await store.clean_up()
        except Exception:
            log.exception("clean-up failed")
        await asyncio.sleep(CLEAN_UP_EVERY_SECONDS)


@contextlib.asynccontextmanager
async def lifespan(_app):
    await pool.open(wait=False)  # start even if the database is briefly away; requests get 503 until it's back
    task = asyncio.create_task(clean_up_forever())
    log.info("limits: %s", limits)
    try:
        yield
    finally:
        task.cancel()
        await pool.close()


search = PostgresSearch(pool, titan(env.aws_region), limits.search_mode, limits.search_candidates,
                        limits.search_top_k, limits.search_min_similarity)
model = Bedrock(limits.model, env.aws_region, limits.answer_max_tokens, limits.effort)
app = create_app(limits, store, model, search, env.ip_hash_secret, lifespan=lifespan,
                 country=country_lookup(env.country_file), sailings=PostgresSailings(pool))
