from cruisemate_ingest import ports
from cruisemate_ingest.chunking import MAX_TOKENS
from cruisemate_ingest.pipeline import _PORT_KEY


def _chunks(line_code, records, names=None, **extra):
    data = {"line": "Test", "base": "https://example.com", "ports": records, **extra}
    return ports.chunks(data, source_key=f"{line_code}/ports-test.json", line_code=line_code, line_name="Test Cruises", names=names)


def _text(c):
    return c.text.split("\n\n", 1)[1]


def test_the_port_files_are_recognised():
    assert _PORT_KEY.match("CCL/ports-carnival.json").group(1) == "CCL"
    assert not _PORT_KEY.match("Cruise-Ports.csv") and not _PORT_KEY.match("CCL/Ships/ports-x.json")


def test_a_port_with_its_facts_and_excursions_is_one_chunk():
    (c,) = _chunks("RCC", [{
        "u": "/cruise-from/seward-alaska", "n": "Seward, Alaska", "l": "English", "c": "U.S. Dollar (USD)",
        "h": ["Explore Exit Glacier"], "p": ["Seward Skip", "Resurrection Bay. Then", "Karla’s"],
        "x": [{"t": "Glacier Cruise", "d": "9 hrs", "a": "Mild"}], "xn": "22",
    }])
    assert c.title == "Seward, Alaska (Test Cruises port)"
    assert _text(c) == (
        "Test Cruises cruises depart from here.\nLanguage: English\nCurrency: U.S. Dollar (USD)\n"
        "Highlights: Explore Exit Glacier\nPlaces named on the page: Resurrection Bay, Karla\n"
        "Shore excursions: 1 listed (22 in all).\n- Glacier Cruise (9 hrs, mild activity)"
    )
    assert (c.kind, c.line_code, c.source_url) == ("port", "RCC", "https://example.com/cruise-from/seward-alaska")
    assert c.metadata["port_name"] == "Seward, Alaska"


def test_the_same_port_twice_becomes_one_linked_to_the_page_with_details():
    (c,) = _chunks("CCL", [
        {"u": "/cruise-to/caribbean-cruises/grenada-cruises", "n": "grenada"},
        {"u": "/shore-excursions/grenada", "n": "grenada", "x": ["rum beach", "rum beach"]},
    ])
    assert _text(c) == "Cruise region: Caribbean\nShore excursions: 1 listed.\n- Rum beach"
    assert c.source_url == "https://example.com/shore-excursions/grenada"
    assert len(c.metadata["urls"]) == 2


def test_names_from_web_addresses_take_the_spelling_of_other_files():
    files = {"NCL": {"ports": [{"u": "/a", "n": "Haugesund, Norway"}, {"u": "/b", "n": "Adelaide, Australia"},
                               {"u": "/c", "n": "Victoria, British Columbia"}]},
             "HAL": {"ports": [{"u": "/d", "n": "Adelaide, South Australia, Australia"}, {"u": "/e", "n": "Victoria, Mahe, Seychelles"}]}}
    names = ports.known_names(files, ["Acajutla, El Salvador"])
    out = _chunks("PCL", [{"u": f"/{s}", "n": s} for s in ("acajutla-el-salvador", "haugesund", "adelaide", "victoria")], names)
    assert [c.metadata["port_name"] for c in out] == ["Acajutla, El Salvador", "Haugesund, Norway", "Adelaide, Australia", "Victoria"]


def test_a_port_with_only_a_name_still_gets_a_chunk():
    (c,) = _chunks("PCL", [{"u": "/shore-excursions/aarhus-denmark", "n": "aarhus-denmark", "x": []}])
    assert _text(c) == "Test Cruises lists Aarhus Denmark among its ports; the page gives no other details."


def test_celebrity_titles_become_names_and_no_tender_is_not_a_dock():
    out = _chunks("CEL", [
        {"u": "/ports/adelaide", "t": "Cruises to Adelaide, Australia", "tender": False, "tip": ["10%"]},
        {"u": "/ports/boston", "t": "Cruises from Boston, Massachusetts", "tender": True},
        {"u": "/ports/juneau", "t": "JUNEAU CRUISES", "sights": ["Mendenhall Glacier"]},
        {"u": "/ports/test", "tender": False},
    ])
    assert [c.metadata["port_name"] for c in out] == ["Adelaide, Australia", "Boston, Massachusetts", "Juneau"]
    assert _text(out[0]) == "Tipping: 10%"
    assert _text(out[1]) == "Test Cruises cruises depart from here.\nShips anchor offshore; guests go ashore by tender boat."


def test_norwegian_fields_are_cleaned_and_its_excursions_joined():
    cut = "The local currency is the rupee. Dollars are not widely accepted on the island, so bring some rupee. Historic Fortificati"
    out = _chunks("NCL", [
        {"u": "/cruises-to/port-louis", "n": "Port Louis, Mauritius", "port": "Your", "dock": "DOCK or ANCHOR OFFSHORE",
         "lang": ["English", "Kalispera", "French"], "cur": cut, "food": ["oysters?"], "tags": ["beaches"]},
        {"u": "/cruises-to/civitavecchia", "n": "Civitavecchia (Rome), Italy", "port": "Port of Civitavecchia - Italy", "dock": "DOCK"},
    ], exc=[
        {"k": "PLU", "n": "Port Louis, Mauritius", "u": "/shore-excursions/PLU_01/x", "x": ["Island Tour"]},
        {"k": "CIV", "n": "Rome (Civitavecchia), Italy", "u": "/shore-excursions/CIV_01/x", "x": ["Vatican"]},
        {"k": "NEW", "n": "Nowhere, Atlantis", "u": "/shore-excursions/NEW_01/x", "x": ["Ruins Walk"]},
    ])
    louis, rome, new = out
    assert _text(louis) == (
        "Ships dock or anchor offshore, depending on the call.\nLanguage: English, French\n"
        "Currency: The local currency is the rupee. Dollars are not widely accepted on the island, so bring some rupee.\n"
        "Known for: beaches\nLocal food: oysters\nShore excursions: 1 listed.\n- Island Tour"
    )
    assert _text(rome).startswith("Port: Port of Civitavecchia - Italy\nShips dock at the pier.")
    assert rome.text.endswith("- Vatican")
    assert new.metadata["port_name"] == "Nowhere, Atlantis" and new.source_url == "https://example.com/shore-excursions/NEW_01/x"


def test_a_long_list_of_excursions_gets_chunks_of_its_own():
    trips = [f"tour number {i} with a long name to fill the chunk" for i in range(80)]
    out = _chunks("CCL", [{"u": "/shore-excursions/cozumel", "n": "cozumel", "x": trips}])
    assert [c.metadata["section_path"] for c in out][:2] == [["Port guide"], ["Shore excursions"]]
    assert out[0].title == "Cozumel (Test Cruises port): Port guide"
    assert all(c.tokens <= MAX_TOKENS for c in out) and len(out) > 2
    assert len({c.id for c in out}) == len(out)
