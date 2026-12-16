import json

from cruisemate_ingest import embed


class FakeTitan:
    def __init__(self):
        self.calls = []

    def __call__(self, text):
        self.calls.append(text)
        return [0.5] * embed.DIMENSIONS, len(text.split())


def chunks(*texts):
    return [{"id": f"c{i}", "text": t} for i, t in enumerate(texts)]


def test_embeds_each_text_once(tmp_path):
    path = tmp_path / "embeddings.jsonl"
    titan = FakeTitan()
    first = embed.run(chunks("one", "two"), path, titan)
    assert first["embedded_now"] == 2 and first["still_missing"] == 0
    second = embed.run(chunks("one", "two"), path, titan)
    assert second["embedded_now"] == 0 and second["already_embedded"] == 2
    assert titan.calls == ["one", "two"]


def test_changed_text_is_embedded_again_and_old_ids_are_dropped(tmp_path):
    path = tmp_path / "embeddings.jsonl"
    titan = FakeTitan()
    embed.run(chunks("one", "two", "three"), path, titan)
    embed.run(chunks("one", "TWO changed"), path, titan)
    assert titan.calls[-1] == "TWO changed"
    rows = [json.loads(line) for line in path.open()]
    assert [r["id"] for r in rows] == ["c0", "c1"]
    assert rows[1]["text_sha"] == embed.text_sha("TWO changed")


def test_limit_and_resume(tmp_path):
    path = tmp_path / "embeddings.jsonl"
    titan = FakeTitan()
    part = embed.run(chunks("a", "b", "c"), path, titan, limit=1)
    assert part["embedded_now"] == 1 and part["still_missing"] == 2
    rest = embed.run(chunks("a", "b", "c"), path, titan)
    assert rest["embedded_now"] == 2 and rest["still_missing"] == 0
    assert titan.calls == ["a", "b", "c"]
