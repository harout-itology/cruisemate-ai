"""The chat API. The browser's side of the contract is described at the top of web/app.js.

POST /api/chat      {"question": "...", "history": [{"question": "...", "answer": "..."}]}
                    -> text/event-stream: data {"text"} pieces, then event done {"answer_id"}
                       or event error {"message"}. Refusals are JSON {"message"} with 422/429/503.
POST /api/feedback  {"answer_id": "...", "rating": "up" | "down"} -> 204
GET  /api/health    -> {"ok": true}
"""

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import time
import uuid
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .llm import SYSTEM_PROMPT, Answer, Model, Turn
from .settings import Limits
from .store import Refused, Store

log = logging.getLogger("cruisemate.api")

HISTORY_ANSWER_MAX_CHARS = 4000  # an answer is at most a few hundred tokens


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


def create_app(limits: Limits, store: Store, model: Model, ip_secret: bytes, lifespan=None) -> FastAPI:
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
        history = [Turn(t.question, t.answer) for t in body.history[-limits.history_max_turns:]] \
            if limits.history_max_turns else []
        if in_flight >= limits.concurrent_answers + limits.queue_size:
            return refuse(503, "Busy right now. Try again shortly.")

        texts = [SYSTEM_PROMPT, question, *(t.question + t.answer for t in history)]
        reserve_usd = limits.cost(estimate_tokens(*texts), limits.answer_max_tokens)
        try:
            outcome = await store.reserve(hash_ip(client_ip(request), ip_secret), reserve_usd)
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
            answer = Answer()
            status, started = "failed", time.monotonic()
            try:
                async with slots:
                    async with asyncio.timeout(limits.answer_timeout_seconds):
                        async for piece in model.stream(question, history, answer):
                            yield sse({"text": piece})
                if answer.usage.stop_reason == "refusal":
                    yield sse({"message": "Sorry, I can't help with that one. Try asking about ships, cabins or decks."}, "error")
                else:
                    status = "done"
                    yield sse({"answer_id": str(answer_id)}, "done")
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
                cost = limits.cost(u.input_tokens, u.output_tokens) if known else None
                log.info(json.dumps({
                    "event": "answer", "id": str(answer_id), "status": status,
                    "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
                    "stop_reason": u.stop_reason, "cost_usd": str(cost) if known else None,
                    "seconds": round(time.monotonic() - started, 2),
                }))
                # Shielded: a stopped answer still records its cost (or keeps its reserved maximum).
                with contextlib.suppress(Exception):
                    await asyncio.shield(store.finish(answer_id, status, u.input_tokens, u.output_tokens, cost))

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
