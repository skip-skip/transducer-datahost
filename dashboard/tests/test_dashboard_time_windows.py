from datetime import datetime
from zoneinfo import ZoneInfo

from transducer_dashboard import time_windows

SITE_TZ = "America/New_York"


def test_window_covers_each_configured_range() -> None:
    now = datetime(2026, 11, 17, 12, 30, 0)

    start, end = time_windows.window("24h", now=now, site_timezone=SITE_TZ)
    assert end == "2026-11-17T12:30:00"
    assert start == "2026-11-16T12:30:00"

    start, end = time_windows.window("7d", now=now, site_timezone=SITE_TZ)
    assert start == "2026-11-10T12:30:00"

    start, end = time_windows.window("30d", now=now, site_timezone=SITE_TZ)
    assert start == "2026-10-18T12:30:00"


def test_default_figure_dates_cover_the_past_month() -> None:
    now = datetime(2026, 12, 2, 9, 15, 0)

    start, end = time_windows.default_figure_dates(
        now=now, site_timezone=SITE_TZ
    )

    assert start == "2026-11-02"
    assert end == "2026-12-02"


def test_default_figure_dates_use_the_site_date() -> None:
    now = datetime(2026, 12, 2, 2, 0, tzinfo=ZoneInfo("UTC"))

    start, end = time_windows.default_figure_dates(
        now=now, site_timezone=SITE_TZ
    )

    assert start == "2026-11-01"
    assert end == "2026-12-01"


def test_window_falls_back_to_the_default_range() -> None:
    now = datetime(2026, 11, 17, 12, 0)

    assert time_windows.window("nope", now=now, site_timezone=SITE_TZ) == (
        time_windows.window("7d", now=now, site_timezone=SITE_TZ)
    )


def test_window_converts_an_aware_now_to_the_site_timezone() -> None:
    now = datetime(2026, 11, 17, 17, 0, tzinfo=ZoneInfo("UTC"))

    start, end = time_windows.window("24h", now=now, site_timezone=SITE_TZ)

    assert end == "2026-11-17T12:00:00"
    assert start == "2026-11-16T12:00:00"
