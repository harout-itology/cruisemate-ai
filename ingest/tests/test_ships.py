from cruisemate_ingest import ships
from cruisemate_ingest.chunking import MAX_TOKENS
from cruisemate_ingest.pipeline import _GUIDE_KEY, _SHIP_KEY


def _file(name, body, line="TST"):
    slug = name.lower().replace(" ", "-")
    return {
        "key": f"{line}/Ships/{slug}.md",
        "markdown": f"# {name.upper()}\n\nCruise line: Test Cruises\nSource: https://example.com/{slug}\n\n{body}",
        "ship": {"name": name, "ship_id": slug[-1], "website": "https://example.com/other"},
    }


def _chunks(*files, line="TST"):
    return ships.chunks(list(files), line_code=line, line_name="Test Cruises", line_url="https://example.com")


def _by_heading(out):
    return {c.metadata["section_path"][-1]: c for c in out}


def test_a_section_names_its_ship_and_page():
    (c,) = _chunks(_file("Ship A", "## Staterooms\n\n### Inside\n\n- Size: 150 sq. ft."))
    assert c.text == "Ship A (Test Cruises): Staterooms > Inside\n\n- Size: 150 sq. ft."
    assert (c.kind, c.line_code, c.source_url) == ("ship", "TST", "https://example.com/ship-a")
    assert (c.metadata["ship_name"], c.metadata["ship_id"]) == ("Ship A", "a")


def test_same_text_on_two_ships_is_kept_once_with_both_names():
    pool = "Open to everyone from eight every morning."
    out = _chunks(
        _file("Ship A", f"## Pools on Ship A\n\n{pool}\n\n## Inside\n\n- Size: 150 sq. ft."),
        _file("Ship B", f"## Pools on Ship B\n\n{pool}\n\n## Inside\n\n- Size: 170 sq. ft."),
    )
    shared = [c for c in out if "ships" in c.metadata]
    assert len(out) == 3 and len(shared) == 1
    assert shared[0].text == f"Test Cruises ships: Pools\nApplies to: Ship A, Ship B\n\n{pool}"
    assert shared[0].metadata["ship_ids"] == ["a", "b"] and "ship_name" not in shared[0].metadata
    assert shared[0].source_url == "https://example.com"


def test_same_text_under_two_cabins_stays_with_each_cabin():
    perks = "#### Services\n\n- A butler for the whole cruise"
    out = _chunks(_file("Ship A", f"## Rooms\n\n### Royal Suite\n\n{perks}\n\n### Sky Suite\n\n{perks}"))
    assert [c.metadata["section_path"][1] for c in out] == ["Royal Suite", "Sky Suite"]


def test_a_heading_used_twice_gives_two_ids_and_an_exact_copy_gives_one():
    cabin = "### Aft Suite\n\n- Category codes: "
    out = _chunks(_file("Ship A", f"## Rooms\n\n{cabin}SH1\n\n{cabin}SI1\n\n{cabin}SI1"))
    assert len(out) == 2 and len({c.id for c in out}) == 2


def test_website_leftovers_are_removed():
    body = (
        "Open drop down\n\nStaterooms\n\nBook now and save today only\n\n## Dining\n\n01\n\n/\n\n10\n\nFresh pizza at every hour of day.\n\n"
        "Log In & Book\n\nWe’ve made some updates to improve your experience.\n\n### Tabs\n\nDining\n\n### Label\n\nPinnacle Class"
    )
    (c,) = _chunks(_file("Ship A", body))
    assert c.text.endswith("Dining\n\nFresh pizza at every hour of day.")


def test_princess_slogans_say_which_cabin_they_mean():
    file = _file("Ship A", "## Staterooms\n\n#### A Room with a View\n\nApprox. 146 to 206 sq. ft.", "PCL")
    assert _chunks(file, line="PCL")[0].title.endswith("Staterooms > Oceanview (A Room with a View)")
    assert _chunks(file)[0].title.endswith("Staterooms > A Room with a View")


def test_a_cabin_that_lost_its_heading_is_not_mixed_with_the_one_above():
    body = (
        "## Suites\n\n##### Iconic Suite\n\nThe largest suite in the fleet.\n\n- Sq ft: 1,892 interior\n\n"
        "With separate living, dining, and sleeping areas, the name of this suite says it all.\n\n- Sq ft: 562-687 interior"
    )
    found = _by_heading(_chunks(_file("Ship A", body, "CEL"), line="CEL"))
    assert "562" in found["Royal Suite"].text and "562" not in found["Iconic Suite"].text

    body = "## Rooms\n\n##### Sanctuary Balcony\n\n###### Cherish it\n\nEnjoy not only your balcony views and luxury amenities, but more."
    assert len(_chunks(_file("Ship A", body, "PCL"), line="PCL")) == 1


def test_holland_america_cabin_groups_become_headings():
    body = "## Guide\n\nVerandah Staterooms\n\nDoors lead to your own balcony.\n\n#### Spa\n\nThese 228 sq. ft. rooms are near the spa."
    found = _by_heading(_chunks(_file("Ship A", body, "HAL"), line="HAL"))
    assert found["Spa"].metadata["section_path"] == ["Guide", "Verandah Staterooms", "Spa"]


def test_fleet_overviews_do_not_claim_the_ship_has_every_cabin():
    body = "## Suites\n\n#### Your home oceans away from home\n\n##### Iconic Suite\n\n- Sq ft: 1,892 interior"
    for files in ([_file("Ship A", body)], [_file("Ship A", body), _file("Ship B", body)]):
        (c,) = _chunks(*files)
        assert "not every ship has it" in c.text and "Ship A" not in c.text
        assert c.metadata["fleet_wide"] and "ships" not in c.metadata and "ship_name" not in c.metadata


def test_long_shared_sections_fit_with_the_list_of_ships():
    body = "## Rules\n\n" + "\n".join(f"- Rule {i} " + "word " * 30 for i in range(40))
    out = _chunks(*(_file(f"Wonderful Ship of the Seas {i}", body) for i in range(30)))
    assert len(out) > 1 and len({c.id for c in out}) == len(out)
    assert all(c.tokens <= MAX_TOKENS and "Applies to:" in c.text for c in out)


def test_a_page_with_no_row_in_the_ships_table():
    file = _file("Ship A", "## Pools\n\nThere are 3 pools.") | {"ship": None}
    (c,) = _chunks(file)
    assert c.title == "SHIP A (Test Cruises): Pools" and c.metadata["ship_id"] is None


def test_which_files_are_ship_pages():
    assert _SHIP_KEY.match("CCL/Ships/mardi-gras.md").groups() == ("CCL", "mardi-gras")
    assert not _SHIP_KEY.match("CCL/carnival-about-us.md")
    assert not _GUIDE_KEY.match("CCL/Ships/mardi-gras.md")
