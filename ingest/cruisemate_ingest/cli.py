"""Command line: `uv run cruisemate-ingest [--upload]`."""

import argparse
import json
import logging
import os
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

from .pipeline import run
from .source import OUTPUT_PREFIX, Bucket

REPO = Path(__file__).resolve().parents[2]


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True) or REPO / ".env")
    parser = argparse.ArgumentParser(description="Download the CruiseMate sources from S3 and split them into chunks.")
    parser.add_argument("--bucket", default=os.getenv("SOURCE_BUCKET"), help="source bucket (default: SOURCE_BUCKET in .env)")
    parser.add_argument("--region", default=os.getenv("AWS_REGION", "us-east-1"))
    parser.add_argument("--data-dir", type=Path, default=REPO / "data", help="local copy and results (default: ./data)")
    parser.add_argument("--upload", action="store_true", help=f"also upload the results to {OUTPUT_PREFIX} in the bucket")
    args = parser.parse_args()
    if not args.bucket:
        parser.error("set SOURCE_BUCKET in .env or pass --bucket")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("pypdf").setLevel(logging.ERROR)  # it warns about every odd PDF object

    bucket = Bucket(args.bucket, args.region, args.data_dir / "raw")
    manifest = run(bucket, args.data_dir / "processed", upload=args.upload)
    summary = {k: manifest[k] for k in ("chunks", "chunks_by_kind", "tokens", "tables", "faq", "deck_plans", "guides", "ship_pages", "ports", "ignored_keys",
                                        "pdfs_without_ship_row", "ship_pages_without_ship_row", "ships_without_ship_page")}
    print(json.dumps(summary, indent=2))
    print(f"Results: {args.data_dir / 'processed'}")


if __name__ == "__main__":
    main()
