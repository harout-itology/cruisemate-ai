from cruisemate_ingest import faq
from cruisemate_ingest.chunking import MAX_TOKENS


def page(body: str) -> str:
    return f'<html><head><link rel="canonical" href="https://example.com/faq"></head><body><main>{body}</main></body></html>'


def by_question(html: str) -> dict[str, list[str]]:
    found, _ = faq.sections(html)
    return {s.path[-1]: s.blocks for s in found}


def test_heading_questions_keep_their_category():
    found, url = faq.sections(page("<h3>Eating</h3><h4>Can I bring wine?</h4><p>Two bottles.</p>"))
    assert url == "https://example.com/faq"
    assert [(s.path, s.blocks) for s in found] == [(["Eating", "Can I bring wine?"], ["Two bottles."])]


def test_details_summary():
    html = page("<details><summary>Is Wi-Fi free?</summary><div><p>No, packages start at $20.</p></div></details>")
    assert by_question(html) == {"Is Wi-Fi free?": ["No, packages start at $20."]}


def test_source_line_breaks_are_spaces_but_br_is_kept():
    html = page("<details><summary>Can I bring\nwine?</summary><p>One bottle of\nwine per adult.<br>Ask at\nthe pier.</p></details>")
    assert by_question(html) == {"Can I bring wine?": ["One bottle of wine per adult.\nAsk at the pier."]}


def test_bold_paragraph_question():
    html = page("<p><b>Do I pay a corkage fee?</b></p><p>Not with the open bar package.</p>")
    assert by_question(html) == {"Do I pay a corkage fee?": ["Not with the open bar package."]}


def test_paragraph_inside_heading_is_kept():
    # NCL nests the question in a <p> inside an <h3>; lxml would empty the heading.
    html = page("<h3><p>What time is dinner?</p></h3><div><p>Whenever you like.</p></div>")
    assert by_question(html) == {"What time is dinner?": ["Whenever you like."]}


def test_bold_question_followed_by_answer_in_same_paragraph():
    html = page("<p><strong>1. What is a Future Cruise Credit?<br></strong><br>A credit toward your next cruise.</p>")
    assert by_question(html) == {"What is a Future Cruise Credit?": ["A credit toward your next cruise."]}


def test_links_only_and_page_furniture_are_dropped():
    html = page(
        '<h4>How do I check in?</h4><p>Online, 90 days before.</p><p><a href="#x">View form</a></p>'
        "<p>Watch Video</p><nav><p>Home</p></nav>"
    )
    assert by_question(html) == {"How do I check in?": ["Online, 90 days before."]}


def test_hidden_accordion_answers_are_kept():
    html = page('<h4>Can I smoke?</h4><div hidden aria-hidden="true"><p>Only in marked areas.</p></div>')
    assert by_question(html) == {"Can I smoke?": ["Only in marked areas."]}


def test_chunks_carry_title_and_stay_under_the_limit():
    long_answer = "".join(f"<p>Sentence number {i} about luggage rules and limits.</p>" for i in range(300))
    html = page(f"<h3>Luggage</h3><h4>How much can I bring?</h4>{long_answer}<h4>How much can I bring?</h4>{long_answer}")
    out = faq.chunks(html, source_key="X/X-FAQs.html", line_code="X", line_name="Line X", fallback_url=None)
    assert len(out) > 1
    assert all(c.tokens <= MAX_TOKENS for c in out)
    assert all(c.text.startswith("Line X FAQ: Luggage > How much can I bring?\n\n") for c in out)
    # The repeated section is dropped, so ids are unique and the count did not double.
    assert len({c.id for c in out}) == len(out)
    assert out[0].source_url == "https://example.com/faq"


def test_a_cell_spanning_rows_is_repeated_in_each_row():
    table = ("<h4>Cancellation charges?</h4><table>"
             "<tr><th>Cruise length</th><th>Days to sailing</th><th>Charge</th></tr>"
             '<tr><td rowspan="2">1–4 nights</td><td>75+ days</td><td>None</td></tr>'
             "<tr><td>74–61 days</td><td>50%</td></tr>"
             '<tr><td>6+ nights</td><td>120+ days</td><td rowspan="2">None</td></tr>'
             "<tr><td>6+ nights</td><td>119–90 days</td></tr>"
             "</table>")
    assert by_question(page(table))["Cancellation charges?"] == [
        "Cruise length | Days to sailing | Charge",
        "1–4 nights | 75+ days | None",
        "1–4 nights | 74–61 days | 50%",
        "6+ nights | 120+ days | None",
        "6+ nights | 119–90 days | None",
    ]
