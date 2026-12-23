from cruisemate_ingest import tables
from cruisemate_ingest.chunking import count_tokens, pack, stable_id
from cruisemate_ingest.decks import _cabin_line, _paragraphs, _ship_from_title


def test_pack_respects_limit_and_overlaps():
    blocks = [f"Paragraph {i} " + "word " * 40 for i in range(20)]
    out = pack(blocks, max_tokens=120, overlap=60)
    assert len(out) > 1
    assert all(count_tokens(c) <= 120 for c in out)
    # Each chunk starts with the last paragraph of the one before.
    for prev, nxt in zip(out, out[1:]):
        assert nxt.split("\n")[0] == prev.split("\n")[-1]


def test_pack_splits_one_oversized_block():
    out = pack(["This is one sentence. " * 200], max_tokens=100, overlap=0)
    assert len(out) > 1 and all(count_tokens(c) <= 100 for c in out)


def test_stable_id_is_deterministic():
    assert stable_id("a", 1) == stable_id("a", 1) != stable_id("a", 2)


def test_cabin_lines():
    assert _cabin_line("L109L110 L111L112") == ["L109", "L110", "L111", "L112"]
    assert _cabin_line("VB6002, VA8119 & I-8033") == ["VB6002", "VA8119", "I8033"]
    assert _cabin_line("2550 2552 2554") == ["2550", "2552", "2554"]
    for prose in ["Gross Tonnage: 130,000", "Call 1-800-438-6744", "Deck 9 opened in 2026", "Lido Deck"]:
        assert _cabin_line(prose) is None


def test_cabins_printed_with_no_space_are_split():
    assert _cabin_line("52015202") == ["5201", "5202"]
    assert _cabin_line("5302 53035304") == ["5302", "5303", "5304"]
    assert _cabin_line("12183 12177 1217512185") == ["12183", "12177", "12175", "12185"]
    # Halves that do not start like the same deck are not two cabins.
    assert _cabin_line("8005227648") is None


def test_paragraphs_rejoin_wrapped_lines_and_group_labels():
    lines = [
        "SUSHI", "BAR", "CROW'S NEST",
        "Neptune Suites: 2 lower beds convertible to",
        "1 king-size bed, bathroom with dual-sink vanity.",
    ]
    assert _paragraphs(lines) == [
        "SUSHI · BAR · CROW'S NEST",
        "Neptune Suites: 2 lower beds convertible to 1 king-size bed, bathroom with dual-sink vanity.",
    ]


def test_ship_from_pdf_title():
    assert _ship_from_title("Carnival Breeze Standard and Accessible Deck Plans | Carnival Cruise Line") == "Carnival Breeze"
    assert _ship_from_title("Eurodam Deck Plans") == "Eurodam"


def test_business_columns_never_leave_the_csv():
    lines_csv = (
        b"linename,lineid,cruisecode,commission,api,paxquerystring,type,website\n"
        b"Carnival Cruise Line,8,CCL,10,https://fusionapi.example/x,adults=2,cruise,https://www.carnival.com\n"
    )
    ships_csv = (
        b"website,shipname,shipid,linename,lineid,api,paxquerystring,type\n"
        b"https://www.carnival.com/cruise-ships/carnival-breeze,Carnival Breeze,1196,Carnival Cruise Line,8,"
        b"https://fusionapi.example/y,adults=2,cruise\n"
    )
    line_rows = tables.lines(lines_csv)
    ship_rows = tables.ships(ships_csv, line_rows)
    out = tables.chunks(line_rows, ship_rows, {"carnival-breeze": 2}, lines_key="L", ships_key="S")
    everything = repr(line_rows) + repr(ship_rows) + repr([c.text for c in out]) + repr([c.metadata for c in out])
    for secret in ("fusionapi", "commission", "adults=2"):
        assert secret not in everything
    assert ship_rows[0]["line_code"] == "CCL"
    assert ship_rows[0]["code"] is None
    assert "Deck plans are available (2 pages)." in out[1].text


SHIPS_HEADER = b"website,shipname,shipid,linename,lineid,api,paxquerystring,type,shipcode\n"
LINES_ROWS = [{"line_id": "22", "code": "RCC"}, {"line_id": "20", "code": "PCL"}, {"line_id": "17", "code": "NCL"}]


def ship_csv(*rows):
    return SHIPS_HEADER + b"".join(f"https://x,{n},{i},L,{l},api,q,cruise,{c}\n".encode() for n, i, l, c in rows)


def test_ship_code_is_kept_and_may_repeat_across_lines():
    rows = tables.ships(ship_csv(("Hero of the Seas", 7102, 22, "HE"), ("Sun Princess", 112, 20, "SU"),
                                 ("Norwegian Sun", 100, 17, "SU"), ("New Ship", 9, 22, "")), LINES_ROWS)
    assert [r["code"] for r in rows] == ["HE", "SU", "SU", None]


def test_a_bad_or_repeated_ship_code_stops_the_run():
    import pytest
    with pytest.raises(ValueError, match="2 capital letters"):
        tables.ships(ship_csv(("Hero of the Seas", 7102, 22, "RCCHE")), LINES_ROWS)
    with pytest.raises(ValueError, match="on both"):
        tables.ships(ship_csv(("Hero of the Seas", 7102, 22, "HE"), ("Other", 1, 22, "HE")), LINES_ROWS)
