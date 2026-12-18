"""Settings: the limits from limits.yaml, and the model, its prices, the
secrets and addresses from env vars."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import yaml

API_DIR = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Limits:
    per_ip_minute: int
    per_ip_day: int
    budget_day: Decimal
    budget_week: Decimal
    budget_month: Decimal
    question_max_chars: int
    answer_max_tokens: int
    history_max_turns: int
    concurrent_answers: int
    queue_size: int
    answer_timeout_seconds: float
    model: str
    effort: str | None  # only for models that take it (Claude Haiku 5.5)
    price_input: Decimal   # dollars per million input tokens
    price_output: Decimal  # dollars per million output tokens
    search_mode: str = "hybrid"     # hybrid, vector or keyword
    search_candidates: int = 20
    search_top_k: int = 5
    search_min_similarity: float = 0.40

    def cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        return (input_tokens * self.price_input + output_tokens * self.price_output) / 1_000_000


SEARCH_MODES = ("hybrid", "vector", "keyword")
MODEL_SETTINGS = ("CHAT_MODEL", "CHAT_PRICE_INPUT", "CHAT_PRICE_OUTPUT")


def load_limits(path: Path | None = None, env: Mapping[str, str] = os.environ) -> Limits:
    """The limits from limits.yaml; the model and its prices from env (CHAT_*)."""
    path = path or Path(env.get("LIMITS_FILE", API_DIR / "limits.yaml"))
    raw = yaml.safe_load(path.read_text())
    missing = [name for name in MODEL_SETTINGS if not env.get(name)]
    if missing:
        raise SystemExit(f"set {', '.join(missing)} (see .env.example)")
    money = lambda v: Decimal(str(v))  # noqa: E731 - str() keeps 0.1 exact
    try:
        price_input, price_output = money(env["CHAT_PRICE_INPUT"]), money(env["CHAT_PRICE_OUTPUT"])
    except ArithmeticError:
        raise SystemExit("CHAT_PRICE_INPUT and CHAT_PRICE_OUTPUT must be numbers, e.g. 1.00") from None
    search = raw["search"]
    if search["mode"] not in SEARCH_MODES:
        raise SystemExit(f"search mode must be one of {', '.join(SEARCH_MODES)} in {path.name}")
    return Limits(
        per_ip_minute=int(raw["per_ip"]["per_minute"]),
        per_ip_day=int(raw["per_ip"]["per_day"]),
        budget_day=money(raw["budget_usd"]["day"]),
        budget_week=money(raw["budget_usd"]["week"]),
        budget_month=money(raw["budget_usd"]["month"]),
        question_max_chars=int(raw["question_max_chars"]),
        answer_max_tokens=int(raw["answer_max_tokens"]),
        history_max_turns=int(raw["history_max_turns"]),
        concurrent_answers=int(raw["concurrent_answers"]),
        queue_size=int(raw["queue_size"]),
        answer_timeout_seconds=float(raw["answer_timeout_seconds"]),
        model=env["CHAT_MODEL"],
        effort=env.get("CHAT_EFFORT") or None,
        price_input=price_input,
        price_output=price_output,
        search_mode=search["mode"],
        search_candidates=int(search["candidates"]),
        search_top_k=int(search["top_k"]),
        search_min_similarity=float(search["min_similarity"]),
    )


@dataclass(frozen=True)
class Env:
    database_url: str
    ip_hash_secret: bytes
    aws_region: str
    country_file: Path


def load_env() -> Env:
    missing = [name for name in ("DATABASE_URL", "IP_HASH_SECRET") if not os.getenv(name)]
    if missing:
        raise SystemExit(f"set {' and '.join(missing)} (see .env.example)")
    return Env(
        database_url=os.environ["DATABASE_URL"],
        ip_hash_secret=os.environ["IP_HASH_SECRET"].encode(),
        aws_region=os.getenv("AWS_REGION", "us-east-1"),
        country_file=Path(os.getenv("COUNTRY_FILE", API_DIR.parent / "data" / "geoip" / "country.mmdb")),
    )
