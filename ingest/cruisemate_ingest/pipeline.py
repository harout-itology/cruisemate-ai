"""Download the sources, chunk them and write the results."""

import json
import logging
import re
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from . import decks, faq, guides, ports, ships, tables
from .chunking import ENCODING, MAX_TOKENS, OVERLAP_TOKENS, Chunk
from .source import OUTPUT_PREFIX, Bucket

log = logging.getLogger(__name__)

CHUNKER_VERSION = "4"

LINES_KEY = "Cruise-Lines.csv"
SHIPS_KEY = "Cruise-Ships.csv"
PORTS_KEY = "Cruise-Ports.csv"
_FAQ_KEY = re.compile(r"^([A-Z]{2,5})/\1-FAQs\.html?$")
_DECK_KEY = re.compile(r"^([A-Z]{2,5})/Decks/(.+)-deck-plans\.pdf$")
_GUIDE_KEY = re.compile(rf"^([A-Z]{{2,5}})/[^/]+-({'|'.join(guides.TYPES)})\.md$")
_SHIP_KEY = re.compile(r"^([A-Z]{2,5})/Ships/([^/]+)\.md$")
_PORT_KEY = re.compile(r"^([A-Z]{2,5})/ports-[^/]+\.json$")


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def run(bucket: Bucket, out_dir: Path, *, upload: bool) -> dict:
    objects = bucket.objects()
    etags = bucket.sync(objects)
    keys = sorted(etags)

    for required in (LINES_KEY, SHIPS_KEY, PORTS_KEY):
        if required not in etags:
            raise SystemExit(f"{required} is missing from the bucket")
    line_rows = tables.lines(bucket.read(LINES_KEY))
    ship_rows = tables.ships(bucket.read(SHIPS_KEY), line_rows)
    port_rows = tables.ports(bucket.read(PORTS_KEY))
    line_by_code = {l["code"]: l for l in line_rows}
    ship_by_slug = {s["slug"]: s for s in ship_rows}
    # Some ship pages use a different address than the ship's name (Princess does).
    for s in ship_rows:
        ship_by_slug.setdefault(s["website"].rstrip("/").rsplit("/", 1)[-1], s)

    chunks: list[Chunk] = []
    report: dict = {"faq": {}, "deck_plans": {}, "guides": {}, "ship_pages": {}, "ports": {}, "ignored_keys": [],
                    "pdfs_without_ship_row": [], "ship_pages_without_ship_row": [], "ships_without_ship_page": []}
    deck_pages: dict[str, int] = {}
    cabin_rows: list[dict] = []
    ship_pages: dict[str, list[dict]] = {}  # line code -> its pages, chunked together to find shared text
    port_files: dict[str, tuple[str, dict]] = {}  # line code -> (key, file), chunked after all are read

    for key in keys:
        if m := _FAQ_KEY.match(key):
            code = m.group(1)
            line = line_by_code.get(code, {})
            html = bucket.read(key).decode("utf-8", errors="replace")
            found = faq.chunks(
                html,
                source_key=key,
                line_code=code,
                line_name=line.get("name", code),
                fallback_url=line.get("website") or None,
            )
            report["faq"][code] = len(found)
            chunks.extend(found)
            log.info("%s: %d chunks", key, len(found))
        elif m := _DECK_KEY.match(key):
            code, name = m.groups()
            line = line_by_code.get(code, {})
            ship = ship_by_slug.get(name)
            if ship is None:
                report["pdfs_without_ship_row"].append(key)
            found, cabins, stats = decks.chunks(
                bucket.read(key), source_key=key, line_code=code, line_name=line.get("name", code), ship=ship
            )
            deck_pages[(ship or {}).get("slug", name)] = stats["pages"]
            entry = report["deck_plans"].setdefault(code, Counter())
            entry.update({"pdfs": 1, "chunks": len(found), **stats})
            chunks.extend(found)
            cabin_rows.extend(cabins)
        elif m := _GUIDE_KEY.match(key):
            code, doc_type = m.groups()
            line = line_by_code.get(code, {})
            found = guides.chunks(
                bucket.read(key).decode("utf-8", errors="replace"),
                doc_type=doc_type,
                source_key=key,
                line_code=code,
                line_name=line.get("name", code),
                fallback_url=line.get("website") or None,
            )
            report["guides"][key] = len(found)
            chunks.extend(found)
            log.info("%s: %d chunks", key, len(found))
        elif m := _SHIP_KEY.match(key):
            code, name = m.groups()
            ship = ship_by_slug.get(name)
            if ship is None:
                report["ship_pages_without_ship_row"].append(key)
            ship_pages.setdefault(code, []).append(
                {"key": key, "markdown": bucket.read(key).decode("utf-8", errors="replace"), "ship": ship}
            )
        elif m := _PORT_KEY.match(key):
            if m.group(1) in port_files:
                raise SystemExit(f"two port files for {m.group(1)}: {port_files[m.group(1)][0]} and {key}")
            port_files[m.group(1)] = (key, json.loads(bucket.read(key).decode("utf-8-sig")))
        elif key not in (LINES_KEY, SHIPS_KEY, PORTS_KEY):
            report["ignored_keys"].append(key)
            log.warning("%s: skipped, no rule for this file name", key)
    log.info("deck plans: %d chunks", sum(e["chunks"] for e in report["deck_plans"].values()))

    for code, pages in ship_pages.items():
        line = line_by_code.get(code, {})
        found = ships.chunks(pages, line_code=code, line_name=line.get("name", code), line_url=line.get("website") or None)
        report["ship_pages"][code] = {"pages": len(pages), "chunks": len(found), "shared": sum("ship_name" not in c.metadata for c in found)}
        chunks.extend(found)
        log.info("%s ship pages: %d chunks from %d pages", code, len(found), len(pages))
    with_page = {p["ship"]["ship_id"] for pages in ship_pages.values() for p in pages if p["ship"]}
    report["ships_without_ship_page"] = [s["name"] for s in ship_rows if s["ship_id"] not in with_page]

    # Carnival and Princess name ports by web address: the other files spell them out.
    names = ports.known_names({code: data for code, (_, data) in port_files.items()}, [p["name"] for p in port_rows])
    for code, (key, data) in sorted(port_files.items()):
        line = line_by_code.get(code, {})
        found = ports.chunks(data, source_key=key, line_code=code, line_name=line.get("name", code), names=names)
        report["ports"][code] = {"ports": len({c.metadata["port_name"] for c in found}), "chunks": len(found)}
        chunks.extend(found)
        log.info("%s: %d chunks", key, len(found))

    chunks.extend(tables.chunks(line_rows, ship_rows, deck_pages, lines_key=LINES_KEY, ships_key=SHIPS_KEY))

    duplicates = [i for i, n in Counter(c.id for c in chunks).items() if n > 1]
    if duplicates:
        raise SystemExit(f"{len(duplicates)} chunk ids are not unique, for example {duplicates[0]}")

    files = {
        "chunks.jsonl": [asdict(c) for c in chunks],
        "tables/cruise_lines.jsonl": line_rows,
        "tables/ships.jsonl": ship_rows,
        "tables/ports.jsonl": port_rows,
        "tables/cabins.jsonl": cabin_rows,
    }
    for name, rows in files.items():
        _write_jsonl(out_dir / name, rows)

    tokens = sorted(c.tokens for c in chunks)
    manifest = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "bucket_objects": len(objects),
        "chunker": {"version": CHUNKER_VERSION, "encoding": ENCODING, "max_tokens": MAX_TOKENS, "overlap_tokens": OVERLAP_TOKENS},
        "chunks": len(chunks),
        "chunks_by_kind": dict(Counter(c.kind for c in chunks)),
        "tokens": {"total": sum(tokens), "median": tokens[len(tokens) // 2], "max": tokens[-1]},
        "tables": {name: len(rows) for name, rows in files.items() if name.startswith("tables/")},
        **report,
        "sources": etags,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))

    if upload:
        for name in [*files, "manifest.json"]:
            kind = "application/json" if name.endswith(".json") else "application/x-ndjson"
            bucket.upload(out_dir / name, OUTPUT_PREFIX + name, kind)
        log.info("uploaded %d files to s3://%s/%s", len(files) + 1, bucket.name, OUTPUT_PREFIX)
    return manifest
