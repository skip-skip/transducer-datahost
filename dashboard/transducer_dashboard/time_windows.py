"""Chart range helpers shared by dashboard scenes.

The read API expects naive local ISO timestamps. Ranges are anchored to the
configured site time zone so a scene shows the same local window regardless of
the browser's clock.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

RANGES = ("24h", "7d", "30d")
DEFAULT_RANGE = "7d"
RANGE_WINDOWS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}


def window(
    range_key: str,
    *,
    now: datetime | None = None,
    site_timezone: str,
) -> tuple[str, str]:
    """Return the naive local ``(start, end)`` strings the read API expects."""

    key = range_key if range_key in RANGES else DEFAULT_RANGE
    zone = ZoneInfo(site_timezone)
    if now is None:
        end = datetime.now(zone)
    elif now.tzinfo is None:
        end = now.replace(tzinfo=zone)
    else:
        end = now.astimezone(zone)
    end = end.replace(tzinfo=None, microsecond=0)
    start = end - RANGE_WINDOWS[key]
    return start.isoformat(), end.isoformat()


__all__ = ["RANGE_WINDOWS", "RANGES", "DEFAULT_RANGE", "window"]
