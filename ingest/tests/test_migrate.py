import pytest

from cruisemate_ingest.migrate import MIGRATIONS_DIR, load, parse


def test_parse_splits_up_and_down():
    m = parse("0009_x.sql", "-- note\n-- migrate:up\nCREATE TABLE x (a int);\n-- migrate:down\nDROP TABLE x;\n")
    assert m.version == "0009_x"
    assert m.up == "CREATE TABLE x (a int);"
    assert m.down == "DROP TABLE x;"


def test_parse_requires_up():
    with pytest.raises(ValueError):
        parse("0009_x.sql", "-- migrate:down\nDROP TABLE x;\n")


def test_checksum_changes_with_the_file():
    a = parse("0009_x.sql", "-- migrate:up\nSELECT 1;\n")
    b = parse("0009_x.sql", "-- migrate:up\nSELECT 2;\n")
    assert a.checksum != b.checksum


def test_repo_migrations_are_valid_and_ordered():
    migrations = load(MIGRATIONS_DIR)
    versions = [m.version for m in migrations]
    assert versions == sorted(versions)
    assert all(m.down for m in migrations), "every migration needs a down section"
