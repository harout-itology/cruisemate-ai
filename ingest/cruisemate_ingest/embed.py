"""Turn each chunk's text into a vector with Amazon Titan Text Embeddings V2.

`uv run cruisemate-embed` reads data/processed/chunks.jsonl and writes
data/processed/embeddings.jsonl, one line per chunk:

    {"id": "...", "text_sha": "...", "model": "...", "dimensions": 1024, "embedding": [...]}

Each line remembers a fingerprint of the text it was made from. A later run
asks Titan only for chunks that are new or whose text changed, so a text is
paid for once. Progress is appended as it goes, so an interrupted run loses
nothing; at the end the file is rewritten with only the current chunks.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

REPO = Path(__file__).resolve().parents[2]
MODEL = "amazon.titan-embed-text-v2:0"
DIMENSIONS = 1024
PRICE_PER_MILLION_TOKENS = 0.02  # USD, Titan Text Embeddings V2 on demand
WORKERS = 8

Embedder = Callable[[str], tuple[list[float], int]]  # text -> (vector, tokens billed)


def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def titan(region: str) -> Embedder:
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "bedrock-runtime",
        region_name=region,
        config=Config(retries={"max_attempts": 10, "mode": "adaptive"}, max_pool_connections=WORKERS),
    )

    def embed(text: str) -> tuple[list[float], int]:
        body = json.dumps({"inputText": text, "dimensions": DIMENSIONS, "normalize": True})
        response = json.loads(client.invoke_model(modelId=MODEL, body=body)["body"].read())
        return response["embedding"], response["inputTextTokenCount"]

    return embed


def read_cache(path: Path) -> dict[str, dict]:
    """The last line for each id wins, so appended progress replaces older lines."""
    cache: dict[str, dict] = {}
    if path.exists():
        with path.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    row = json.loads(line)
                    cache[row["id"]] = row
    return cache


def todo(chunks: Iterable[dict], cache: dict[str, dict]) -> list[dict]:
    """Chunks with no embedding yet for their current text and model."""
    out = []
    for c in chunks:
        hit = cache.get(c["id"])
        if not hit or hit["text_sha"] != text_sha(c["text"]) or hit["model"] != MODEL or hit["dimensions"] != DIMENSIONS:
            out.append(c)
    return out


def run(chunks: list[dict], path: Path, embed: Embedder, limit: int | None = None) -> dict:
    cache = read_cache(path)
    pending = todo(chunks, cache)
    already = len(chunks) - len(pending)
    if limit is not None:
        pending = pending[:limit]
    tokens = 0
    started = time.monotonic()

    def one(c: dict) -> dict:
        vector, used = embed(c["text"])
        if len(vector) != DIMENSIONS:
            raise ValueError(f"{c['id']}: got {len(vector)} numbers, expected {DIMENSIONS}")
        return {"id": c["id"], "text_sha": text_sha(c["text"]), "model": MODEL, "dimensions": DIMENSIONS, "tokens": used, "embedding": vector}

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f, ThreadPoolExecutor(WORKERS) as pool:
        for n, row in enumerate(pool.map(one, pending), start=1):
            f.write(json.dumps(row) + "\n")
            cache[row["id"]] = row
            tokens += row["tokens"]
            if n % 250 == 0 or n == len(pending):
                f.flush()
                print(f"  {n}/{len(pending)} embedded", flush=True)

    # Keep only the current chunks, in chunk order, so the file does not grow forever.
    current = [cache[c["id"]] for c in chunks if c["id"] in cache and cache[c["id"]]["text_sha"] == text_sha(c["text"])]
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for row in current:
            f.write(json.dumps(row) + "\n")
    tmp.replace(path)

    return {
        "chunks": len(chunks),
        "embedded_now": len(pending),
        "already_embedded": already,
        "still_missing": len(todo(chunks, cache)),
        "tokens_now": tokens,
        "cost_now_usd": round(tokens / 1_000_000 * PRICE_PER_MILLION_TOKENS, 4),
        "seconds": round(time.monotonic() - started, 1),
        "model": MODEL,
        "file": str(path),
    }


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True) or REPO / ".env")
    parser = argparse.ArgumentParser(description="Embed the chunks with Titan Text Embeddings V2.")
    parser.add_argument("--data-dir", type=Path, default=REPO / "data", help="default: ./data")
    parser.add_argument("--region", default=os.getenv("AWS_REGION", "us-east-1"))
    parser.add_argument("--limit", type=int, help="embed at most this many chunks (for a test)")
    args = parser.parse_args()

    processed = args.data_dir / "processed"
    chunks_file = processed / "chunks.jsonl"
    if not chunks_file.exists():
        sys.exit(f"{chunks_file} not found: run `make chunk` first")
    chunks = [json.loads(line) for line in chunks_file.open(encoding="utf-8") if line.strip()]
    ids = [c["id"] for c in chunks]
    if len(ids) != len(set(ids)):
        sys.exit("chunk ids are not unique: run `make chunk` again")

    path = processed / "embeddings.jsonl"
    waiting = len(todo(chunks, read_cache(path)))
    planned = min(waiting, args.limit) if args.limit is not None else waiting
    print(f"{len(chunks)} chunks, {waiting} need an embedding, embedding {planned} now with {MODEL}")
    summary = run(chunks, path, titan(args.region), limit=args.limit)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
