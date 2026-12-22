from cruisemate_ingest import guides
from cruisemate_ingest.chunking import MAX_TOKENS
from cruisemate_ingest.pipeline import _GUIDE_KEY

GUIDE = """---
cruise_line: Test Cruises
source_url: https://example.com/safety
also:
  - https://example.com/other
retrieved: 2026-12-18
---

# Test Cruises — Safety and Security

## Muster drill
- Every guest completes it.
- Contact only:
  - Customer Service

## Medical care
Every ship has a doctor.
"""


def _chunks(text, doc_type="safety-security"):
    return guides.chunks(text, doc_type=doc_type, source_key="TST/test-safety-security.md",
                         line_code="TST", line_name="Test Cruises", fallback_url="https://example.com")


def test_one_chunk_per_heading_with_its_source():
    drill, medical = _chunks(GUIDE)
    assert drill.title == "Test Cruises Safety and Security: Muster drill"
    assert drill.text == drill.title + "\n\n- Every guest completes it.\n- Contact only:\n- Customer Service"
    assert medical.text.endswith("Every ship has a doctor.")
    assert (drill.kind, drill.line_code, drill.source_url) == ("policy", "TST", "https://example.com/safety")
    assert drill.metadata["retrieved"] == "2026-12-18"
    assert "cruise_line:" not in drill.text


def test_no_header_and_text_before_the_first_heading():
    (c,) = _chunks("# Test Cruises\n\nFounded in 1990.", "about-us")
    assert (c.kind, c.title, c.source_url) == ("about", "Test Cruises About Us", "https://example.com")


def test_long_sections_are_split():
    out = _chunks("## Rules\n" + "\n".join(f"- Rule {i} " + "word " * 30 for i in range(60)))
    assert len(out) > 1 and len({c.id for c in out}) == len(out)
    assert all(c.tokens <= MAX_TOKENS for c in out)


def test_which_files_are_guides():
    assert _GUIDE_KEY.match("CCL/carnival-about-us.md").groups() == ("CCL", "about-us")
    assert _GUIDE_KEY.match("HAL/holland-america-safety-security.md").groups() == ("HAL", "safety-security")
    assert _GUIDE_KEY.match("RCC/royal-caribbean-staterooms.md").groups() == ("RCC", "staterooms")
    assert not _GUIDE_KEY.match("CCL/notes.md")
    assert not _GUIDE_KEY.match("carnival-about-us.md")


STATEROOMS = """# Test Cruises – stateroom categories by ship class

## Test Cruises – which ship is in which class

- **Excel class**: Mardi Gras, Test Celebration

## Test Cruises (TST) – Excel class – Suites

Ships: Mardi Gras, Test Celebration.

- **Excel Aft Suite** (code LS): 463 sq ft + 398 sq ft balcony; sleeps up to 5.
"""


def test_stateroom_files_become_category_chunks_without_repeating_the_line():
    classes, suites = _chunks(STATEROOMS, "staterooms")
    assert classes.kind == "category" and suites.kind == "category"
    # Headings repeat the line's name (with or without a short form): the title does not.
    assert classes.title == "Test Cruises Stateroom Categories: which ship is in which class"
    assert suites.title == "Test Cruises Stateroom Categories: Excel class – Suites"
    assert suites.text.endswith("sleeps up to 5.")
    # The raw headings stay in the metadata, and the ids are built from them.
    assert suites.metadata["section_path"] == ["Test Cruises (TST) – Excel class – Suites"]
