"""Pilot weeks, data folders and the topic gate for Threads, TikTok and news.

Weeks and queries come from crawlers/lez_hanoi/pilots.py. The gate is matches() from
crawlers/lez_hanoi/filter.py. A match is only a candidate, so it is "uncertain" (a human
sets `keep`), never "accept".
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from crawlers.lez_hanoi.filter import matches
from crawlers.lez_hanoi.pilots import PILOTS, QUERIES, window

PROJECT = Path(__file__).resolve().parents[2]
VN_TZ = timezone(timedelta(hours=7))


def gate(title="", body="", caption="", hashtags=()):
    """(verdict, rule). "title" in the rule means the title alone already matches."""
    if not matches(title=title, body=body, caption=caption, hashtags=hashtags):
        return "reject", "lez_v3:no_match"
    if title and matches(title=title):
        return "uncertain", "lez_v3:title"
    return "uncertain", "lez_v3:match"


def queries(pilot):
    """The week's focus queries first, then the shared ones, without duplicates."""
    return tuple(dict.fromkeys(PILOTS[pilot][1] + QUERIES))


def data_dir(source, pilot):
    path = PROJECT / "data" / source / f"pilot_{pilot}"
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def vn_time(value):
    """Epoch seconds or ISO string -> ISO 8601 at +07:00, or "" if unknown.
    A string without an offset is read as Vietnam time."""
    try:
        if isinstance(value, str):
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=VN_TZ)
        elif value and value > 0:
            moment = datetime.fromtimestamp(value, VN_TZ)
        else:
            return ""
    except (ValueError, OverflowError, OSError):
        return ""
    return moment.astimezone(VN_TZ).isoformat()


def in_pilot(value, pilot):
    """True if the time falls in the pilot week. Unknown times are False."""
    stamp = vn_time(value)
    if not stamp:
        return False
    start, end = window(pilot)
    return start <= datetime.fromisoformat(stamp) < end
