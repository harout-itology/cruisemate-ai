from pathlib import Path

import pytest

from cruisemate_api.guests import country_lookup, device

COUNTRY_FILE = Path(__file__).resolve().parents[2] / "data" / "geoip" / "country.mmdb"


@pytest.mark.parametrize("user_agent, expected", [
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/140.0 Safari/537.36", ("desktop", "windows")),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15", ("desktop", "macos")),
    ("Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0", ("desktop", "linux")),
    ("Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) Chrome/140.0", ("desktop", "chromeos")),
    ("Mozilla/5.0 (Linux; Android 10; K) Chrome/140.0 Mobile Safari/537.36", ("mobile", "android")),
    ("Mozilla/5.0 (Linux; Android 10; K) Chrome/140.0 Safari/537.36", ("tablet", "android")),
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148", ("mobile", "ios")),
    ("Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) Mobile/15E148", ("tablet", "ios")),
    ("Mozilla/5.0 (Linux; Android 6.0.1) Mobile (compatible; Googlebot/2.1)", ("other", "android")),
    ("curl/8.7.1", ("other", "other")),
    ("", ("other", "other")),
])
def test_device(user_agent, expected):
    assert device(user_agent) == expected


def test_without_the_file_every_country_is_unknown(tmp_path):
    assert country_lookup(tmp_path / "missing.mmdb")("8.8.8.8") is None


@pytest.mark.skipif(not COUNTRY_FILE.exists(), reason="run `make geoip`")
def test_country():
    country = country_lookup(COUNTRY_FILE)
    assert country("8.8.8.8") == "US"
    assert country("192.168.0.1") is None and country("unknown") is None
