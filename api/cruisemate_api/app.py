"""The chat API. The browser's side of the contract is described at the top of web/app.js.

POST /api/chat      {"question": "...", "history": [{"question": "...", "answer": "..."}]}
                    -> text/event-stream: data {"text"} pieces, then
                       event done {"answer_id", "links": [{"kind": "line" | "ship", "name", "url"}]}
                       or event error {"message"}. Refusals are JSON {"message"} with 422/429/503.
                       The answer cites its passages as [n], which the page hides; links are the
                       official pages of the ships and lines named, at most 3, and only for
                       questions about booking or a specific sailing.
POST /api/feedback  {"answer_id": "...", "rating": "up" | "down"} -> 204
GET  /api/health    -> {"ok": true}
"""

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .guests import Country, Guest, device
from .llm import (SYSTEM_PROMPT, TRANSLATE_MAX_TOKENS, TRANSLATE_PROMPT, Answer, Model, Turn, Usage, cited,
                  language_ok, links, needs_english, question_language)
from .sailings import TOOL, Sailings
from .search import Found, Search, search_text
from .settings import Limits
from .store import Refused, Store

log = logging.getLogger("cruisemate.api")

SUPPORTED_LANGUAGES_ONLY = ("Please ask in English, Russian, Arabic, Armenian or German. "
                            "Пожалуйста, задайте вопрос на одном из этих языков.")
HISTORY_ANSWER_MAX_CHARS = 4000  # an answer is at most a few hundred tokens
CHUNK_MAX_TOKENS = 500  # the ingestion's largest chunk; used to reserve budget for the sources
SAILINGS_RESULT_TOKENS = 1500  # the most a sailing search's results take (3 sailings, in brief)


class TurnIn(BaseModel):
    question: str = Field(max_length=2000)
    answer: str = Field(max_length=HISTORY_ANSWER_MAX_CHARS)


class ChatIn(BaseModel):
    question: str = Field(max_length=10_000)  # the real limit comes from limits.yaml, with a friendly message
    history: list[TurnIn] = Field(default_factory=list, max_length=50)


class FeedbackIn(BaseModel):
    answer_id: uuid.UUID
    rating: Literal["up", "down"]


def client_ip(request: Request) -> str:
    """The visitor's IP. Caddy is the only way in and sets X-Forwarded-For itself,
    ignoring what the visitor sent, so its last entry is the address Caddy saw."""
    forwarded = request.headers.get("x-forwarded-for", "")
    last = forwarded.rsplit(",", 1)[-1].strip()
    return last or (request.client.host if request.client else "unknown")


def hash_ip(ip: str, secret: bytes) -> str:
    return hmac.new(secret, ip.encode(), hashlib.sha256).hexdigest()


def estimate_tokens(*texts: str) -> int:
    """Generous on purpose (English is about 4 characters a token): used to reserve budget."""
    return sum(len(t) for t in texts) // 2 + 50


def sse(data: dict, event: str | None = None) -> str:
    head = f"event: {event}\n" if event else ""
    return f"{head}data: {json.dumps(data)}\n\n"


def refuse(status: int, message: str) -> JSONResponse:
    return JSONResponse({"message": message}, status_code=status)


CHOOSE = {
    ("line", "en"): "Choose a cruise line for a more accurate answer:",
    ("ship", "en"): "Choose a ship for a more accurate answer:",
    ("line", "ru"): "Выберите круизную компанию для более точного ответа:",
    ("ship", "ru"): "Выберите лайнер для более точного ответа:",
    ("line", "ar"): "اختر شركة رحلات بحرية للحصول على إجابة أدق:",
    ("ship", "ar"): "اختر سفينة للحصول على إجابة أدق:",
    ("line", "hy"): "Ընտրեք կրուիզային ընկերություն՝ ավելի ճշգրիտ պատասխանի համար.",
    ("ship", "hy"): "Ընտրեք նավ՝ ավելի ճշգրիտ պատասխանի համար.",
    ("line", "de"): "Wählen Sie eine Reederei für eine genauere Antwort:",
    ("ship", "de"): "Wählen Sie ein Schiff für eine genauere Antwort:",
}
CHOSEN = re.compile(r"\s*\([^()]*\)\s*$")  # the " (Carnival Cruise Line)" a choice added


def choices(question: str, offered: dict) -> dict:
    """The lines or ships to choose from, each with the question it asks: the
    visitor's question again, naming the choice, so search and Claude see both."""
    base = CHOSEN.sub("", question) or question
    return {"prompt": CHOOSE[offered["kind"], question_language(question)],
            "options": [{"name": name, "question": f"{base} ({name})"} for name in offered["names"]]}


def create_app(limits: Limits, store: Store, model: Model, search: Search, ip_secret: bytes,
               lifespan=None, country: Country = lambda _ip: None, sailings: Sailings | None = None) -> FastAPI:
    app = FastAPI(title="CruiseMate AI chat", docs_url="/api/docs", openapi_url="/api/openapi.json",
                  redoc_url=None, lifespan=lifespan)
    slots = asyncio.Semaphore(limits.concurrent_answers)
    in_flight = 0  # answers being written or waiting for a slot

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, _exc: RequestValidationError):
        return refuse(422, "Please check your question and try again.")

    @app.get("/api/health")
    async def health():
        return {"ok": True}

    @app.post("/api/chat")
    async def chat(body: ChatIn, request: Request):
        nonlocal in_flight
        question = body.question.strip()
        if not question:
            return refuse(422, "Type a question first.")
        if len(question) > limits.question_max_chars:
            return refuse(422, f"Please shorten your question to {limits.question_max_chars} characters.")
        if not language_ok(question):
            return refuse(422, SUPPORTED_LANGUAGES_ONLY)
        history = [Turn(t.question, t.answer) for t in body.history[-limits.history_max_turns:]] \
            if limits.history_max_turns else []
        if in_flight >= limits.concurrent_answers + limits.queue_size:
            return refuse(503, "Busy right now. Try again shortly.")

        texts = [SYSTEM_PROMPT, question, *(t.question + t.answer for t in history)]
        sources_tokens = limits.search_top_k * CHUNK_MAX_TOKENS
        asked_tokens = estimate_tokens(*texts) + sources_tokens
        if sailings:
            # Claude may search sailings, then be asked again with the results.
            asked_tokens += estimate_tokens(json.dumps(TOOL))
            reserve_usd = (limits.cost(asked_tokens, limits.answer_max_tokens)
                           + limits.cost(asked_tokens + limits.answer_max_tokens + SAILINGS_RESULT_TOKENS,
                                         limits.answer_max_tokens))
        else:
            reserve_usd = limits.cost(asked_tokens, limits.answer_max_tokens)
        query = search_text(question, history[-1].question if history else None)
        if needs_english(query):
            reserve_usd += limits.cost(estimate_tokens(TRANSLATE_PROMPT, query), TRANSLATE_MAX_TOKENS)
        ip = client_ip(request)
        guest = Guest(hash_ip(ip, ip_secret), *device(request.headers.get("user-agent", "")), country(ip))
        try:
            outcome = await store.reserve(guest, reserve_usd)
        except Exception:
            log.exception("could not check the limits")
            return refuse(503, "Busy right now. Try again shortly.")
        if isinstance(outcome, Refused):
            log.info(json.dumps({"event": "refused", "status": outcome.status, "reason": outcome.message}))
            return refuse(outcome.status, outcome.message)
        answer_id = outcome

        in_flight += 1

        async def events():
            nonlocal in_flight
            answer, found, text, translated = Answer(), Found(), [], Usage()
            status, started, asked = "failed", time.monotonic(), False
            try:
                async with slots:
                    async with asyncio.timeout(limits.answer_timeout_seconds):
                        english = query
                        if needs_english(query):
                            english, translated = await model.to_english(query)
                        found = await search.find(english)
                        asked = True
                        async for piece in model.stream(question, history, found.chunks, answer, sailings=sailings):
                            text.append(piece)
                            yield sse({"text": piece})
                if answer.usage.stop_reason == "refusal":
                    yield sse({"message": "Sorry, I can't help with that one. Try asking about ships, cabins or decks."}, "error")
                else:
                    status = "done"
                    # Sailing cards carry their own links, and need no line or ship to choose.
                    done = {"answer_id": str(answer_id), "links": [] if answer.sailings else links(found.named)}
                    if answer.sailings:
                        done["sailings"] = answer.sailings
                    elif found.choices:
                        done["choices"] = choices(question, found.choices)
                    yield sse(done, "done")
            except TimeoutError:
                yield sse({"message": "That took too long. Please try again."}, "error")
            except (asyncio.CancelledError, GeneratorExit):
                status = "stopped"  # the visitor pressed Stop or left
                raise
            except Exception:
                log.exception("the answer failed")
                yield sse({"message": "Sorry, something went wrong. Please try again."}, "error")
            finally:
                in_flight -= 1
                u = answer.usage
                known = u.input_tokens is not None and u.output_tokens is not None
                t = translated
                before = found.embed_cost + (limits.cost(t.input_tokens, t.output_tokens)
                                             if t.input_tokens is not None and t.output_tokens is not None else 0)
                # Unknown Claude tokens after Claude was asked: keep the reserved maximum (cost None).
                if known:
                    cost = limits.cost(u.input_tokens, u.output_tokens) + before
                else:
                    cost = None if asked else before
                log.info(json.dumps({
                    "event": "answer", "id": str(answer_id), "status": status,
                    "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
                    "stop_reason": u.stop_reason, "cost_usd": str(cost) if cost is not None else None,
                    "translated": t.input_tokens is not None, "search_mode": limits.search_mode, "best_similarity": found.best_similarity,
                    "sources_sent": len(found.chunks), "sailing_searches": answer.searches,
                    "sailings_shown": len(answer.sailings),
                    "sources_cited": len(cited("".join(text), len(found.chunks))),
                    "embed_ms": found.embed_ms, "search_ms": found.search_ms,
                    "seconds": round(time.monotonic() - started, 2),
                }))
                # Shielded: a stopped answer still records its cost (or keeps its reserved maximum).
                with contextlib.suppress(Exception):
                    await asyncio.shield(store.finish(answer_id, guest, status, u.input_tokens, u.output_tokens, cost))

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/feedback", status_code=204)
    async def feedback(body: FeedbackIn):
        try:
            found = await store.rate(body.answer_id, body.rating)
        except Exception:
            log.exception("could not save feedback")
            return refuse(503, "That did not go through. Please try again.")
        return Response(status_code=204) if found else refuse(404, "That answer was not found.")

    return app
