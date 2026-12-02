"""XMLTV streaming parser.

XMLTV files are routinely 50–200 MB uncompressed. The frontend used to
DOM-parse them in JS — a memory + battery disaster on phones. The
backend uses `xml.etree.ElementTree.iterparse` which streams element-
by-element with constant memory (~5 MB peak for any input size).

We emit channel names and programme rows carrying every TEXT field a
broadcaster might hide the programme name in — title, sub-title, desc,
category. Non-text XMLTV fields (credits, rating, image attachments) are
dropped — no player surface consumes them today.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import IO
from xml.etree import ElementTree as ET


@dataclass(slots=True)
class XmltvProgramme:
    """One <programme> row from an XMLTV feed.

    We keep `sub_title` in addition to `title`/`desc` because providers are
    inconsistent about WHERE they put the real programme name: a lazy guide sets
    `<title>` to the channel name and hides the actual match in `<sub-title>` or
    `<desc>`. Carrying all three lets the live-event classifier read the match from
    whichever field holds it (see iptv/live_now.py) — the standard says nothing
    about which field a broadcaster must use, so we don't assume."""

    channel_id: str
    start: datetime
    stop: datetime
    title: str
    description: str | None
    category: str | None
    sub_title: str | None = None


@dataclass(slots=True)
class XmltvChannel:
    """One <channel> row from an XMLTV feed (id + display name)."""

    channel_id: str
    display_name: str


_XMLTV_TIME_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\s*([+-]\d{4}))?$"
)


def parse_xmltv_time(value: str) -> datetime | None:
    """Parse the XMLTV timestamp format: `YYYYMMDDHHMMSS +HHMM`."""
    match = _XMLTV_TIME_RE.match(value.strip())
    if not match:
        return None
    year, month, day, hour, minute, second, tz = match.groups()
    try:
        dt = datetime(
            int(year), int(month), int(day),
            int(hour), int(minute), int(second),
            tzinfo=UTC,
        )
    except ValueError:
        return None
    if tz:
        # `+HHMM` or `-HHMM` — convert to a UTC offset.
        sign = 1 if tz[0] == "+" else -1
        offset_min = sign * (int(tz[1:3]) * 60 + int(tz[3:5]))
        dt = dt.replace(tzinfo=UTC).fromtimestamp(
            dt.timestamp() - offset_min * 60, tz=UTC,
        )
    return dt


def iter_channels(source: IO[bytes] | str) -> Iterator[XmltvChannel]:
    """Yield <channel> rows. `source` is a file-like or a path."""
    for event, elem in ET.iterparse(source, events=("end",)):
        if elem.tag != "channel":
            continue
        channel_id = elem.get("id") or ""
        if not channel_id:
            elem.clear()
            continue
        display = elem.find("display-name")
        name = (display.text if display is not None and display.text else channel_id).strip()
        yield XmltvChannel(channel_id=channel_id, display_name=name)
        elem.clear()


def iter_programmes(source: IO[bytes] | str) -> Iterator[XmltvProgramme]:
    """Yield <programme> rows. Constant memory; safe on multi-GB feeds.

    The caller can BatchPut the yields straight to DynamoDB without
    needing to buffer."""
    for event, elem in ET.iterparse(source, events=("end",)):
        if elem.tag != "programme":
            continue
        channel_id = elem.get("channel")
        start_raw = elem.get("start") or ""
        stop_raw = elem.get("stop") or ""
        if not channel_id or not start_raw:
            elem.clear()
            continue
        start = parse_xmltv_time(start_raw)
        stop = parse_xmltv_time(stop_raw) if stop_raw else None
        if start is None or stop is None:
            elem.clear()
            continue
        title_elem = elem.find("title")
        title = (title_elem.text if title_elem is not None and title_elem.text else "").strip()
        if not title:
            elem.clear()
            continue
        sub_elem = elem.find("sub-title")
        sub_title = (sub_elem.text or "").strip() if sub_elem is not None else None
        desc_elem = elem.find("desc")
        description = (desc_elem.text or "").strip() if desc_elem is not None else None
        cat_elem = elem.find("category")
        category = (cat_elem.text or "").strip() if cat_elem is not None else None
        yield XmltvProgramme(
            channel_id=channel_id,
            start=start,
            stop=stop,
            title=title,
            description=description or None,
            category=category or None,
            sub_title=sub_title or None,
        )
        elem.clear()
