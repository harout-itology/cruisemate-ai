"""Who is asking, for the guests table: the device from the browser's
User-Agent, and the country from a file on this server (`make geoip`), so no
visitor's address is sent anywhere."""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("cruisemate.api")

Country = Callable[[str], str | None]  # IP address -> "US", or None if unknown


@dataclass(frozen=True)
class Guest:
    ip_hash: str
    device: str
    os: str
    country_code: str | None = None


# The first match wins: Android also says "Linux", and iPhones say "like Mac OS X".
_SYSTEMS = (
    ("ios", re.compile(r"iPhone|iPad|iPod")),
    ("android", re.compile(r"Android")),
    ("windows", re.compile(r"Windows")),
    ("chromeos", re.compile(r"CrOS")),
    ("macos", re.compile(r"Macintosh|Mac OS X")),
    ("linux", re.compile(r"Linux|X11")),
)
_BOT = re.compile(r"bot\b|crawl|spider|headless", re.IGNORECASE)


def device(user_agent: str) -> tuple[str, str]:
    """(device, os). iPads that ask for desktop pages, the default, look like Macs."""
    os = next((name for name, pattern in _SYSTEMS if pattern.search(user_agent)), "other")
    if os == "other" or _BOT.search(user_agent):
        return "other", os
    if os == "ios":
        return ("tablet" if "iPad" in user_agent else "mobile"), os
    if os == "android":
        return ("mobile" if "Mobile" in user_agent else "tablet"), os
    return "desktop", os


def country_lookup(path: Path) -> Country:
    """Reads the country file once. Without it, every country is unknown and the chat still works."""
    import maxminddb

    try:
        reader = maxminddb.open_database(path, maxminddb.MODE_MEMORY)
    except (OSError, maxminddb.InvalidDatabaseError):
        log.warning("no country file at %s: guests are saved without a country (run `make geoip`)", path)
        return lambda _ip: None

    def find(ip: str) -> str | None:
        try:
            code = ((reader.get(ip) or {}).get("country") or {}).get("iso_code")
        except ValueError:  # not an IP address
            return None
        return code if code and re.fullmatch(r"[A-Z]{2}", code) and code != "ZZ" else None

    return find
