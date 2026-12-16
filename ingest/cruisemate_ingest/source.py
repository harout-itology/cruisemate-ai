"""Reading the source bucket, with a local copy so unchanged files are not downloaded again."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import boto3

log = logging.getLogger(__name__)

OUTPUT_PREFIX = "processed/"  # where results are uploaded; never read back as source


class Bucket:
    def __init__(self, name: str, region: str, cache_dir: Path) -> None:
        self.name = name
        self.s3 = boto3.client("s3", region_name=region)
        self.cache_dir = cache_dir
        self._etags_file = cache_dir / ".etags.json"

    def objects(self) -> list[dict]:
        objects = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.name):
            objects.extend(page.get("Contents", []))
        return [o for o in objects if not o["Key"].startswith(OUTPUT_PREFIX) and not o["Key"].endswith("/")]

    def sync(self, objects: list[dict]) -> dict[str, str]:
        """Download what changed since the last run. Returns key -> ETag for every object."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        known = json.loads(self._etags_file.read_text()) if self._etags_file.exists() else {}
        todo = [o for o in objects if known.get(o["Key"]) != o["ETag"] or not self.path(o["Key"]).exists()]
        log.info("%d objects in the bucket, %d to download", len(objects), len(todo))

        def fetch(obj: dict) -> tuple[str, str]:
            target = self.path(obj["Key"])
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_name(target.name + ".part")
            self.s3.download_file(self.name, obj["Key"], str(partial))
            partial.replace(target)
            return obj["Key"], obj["ETag"]

        with ThreadPoolExecutor(max_workers=8) as pool:
            for key, etag in pool.map(fetch, todo):
                known[key] = etag
                # Saved after each file, so an interrupted run resumes where it stopped.
                self._etags_file.write_text(json.dumps(known, indent=1, sort_keys=True))
        return {o["Key"]: o["ETag"] for o in objects}

    def path(self, key: str) -> Path:
        target = (self.cache_dir / key).resolve()
        if self.cache_dir.resolve() not in target.parents:
            raise ValueError(f"object key leaves the cache folder: {key!r}")
        return target

    def read(self, key: str) -> bytes:
        return self.path(key).read_bytes()

    def upload(self, local: Path, key: str, content_type: str) -> None:
        self.s3.upload_file(str(local), self.name, key, ExtraArgs={"ContentType": content_type})
