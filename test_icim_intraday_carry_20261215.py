"""Strict previous-session exception for estimates, never for official closes."""
from datetime import date, datetime

import pytest

import ic_im_fear_grid_v1 as feed
from test_ic_im_fear_page_layout_20261202 import FORMAL


def observation(monkeypatch, *, day="2026-12-15", csv_day="2026-12-14", page_day="2026-12-14",
                csv_value="37.60", hour=14, mode="intraday"):
    session = date.fromisoformat(day)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(session.year, session.month, session.day, hour, 15, tzinfo=tz)

    def read(url, limit):
        if url == feed.CSV_URL and csv_day:
            return f"date,fear_greed_index,short_term_sentiment\n{csv_day},20.72,{csv_value}\n".encode()
        if url == feed.PAGE_URL and page_day:
            return FORMAL.replace("2026-12-01", page_day).replace("2026-12-02", day).encode()
        raise TimeoutError

    monkeypatch.setattr(feed, "datetime", Clock)
    result = feed._fetch_score_uncached(session, mode, read=read)
    return dict(result, market_date=day, close_confirmed=mode == "close",
                grid_target=0.5, total_units_target=1.5)


@pytest.mark.parametrize("sources", [{}, {"csv_day": None}, {"page_day": None}])
def test_admitted_carry_is_dated_and_visible(monkeypatch, sources):
    row = observation(monkeypatch, **sources)
    feed.validate_observation_clock(row)
    assert row["fear_data_date"] == "2026-12-14"
    assert row["fear_greed_index"] == 37.6
    assert row["fear_composite_reference"]["value"] == 20.72
    assert "上一交易日 2026-12-14" in feed.source_disclosure(row)
    assert feed.publication_view(row)["total_units_target"] == 1.5


def test_monday_uses_friday(monkeypatch):
    row = observation(monkeypatch, day="2026-12-21", csv_day="2026-12-18", page_day="2026-12-18")
    feed.validate_observation_clock(row)
    assert row["fear_data_date"] == "2026-12-18"


def test_today_including_zero_wins(monkeypatch):
    row = observation(monkeypatch, csv_day="2026-12-15", csv_value="0")
    feed.validate_observation_clock(row)
    assert row["fear_greed_index"] == 0 and row["fear_fallback_applied"] is False


@pytest.mark.parametrize("settings", [
    {"mode": "close", "hour": 16}, {"hour": 15}, {"csv_day": None, "page_day": None},
    {"csv_day": "2026-12-11", "page_day": "2026-12-11"}, {"csv_value": "39"},
    {"csv_day": "2026-12-15", "csv_value": "bad"}, {"csv_day": "2026-12-16"},
])
def test_unsafe_missing_or_conflicting_is_partial(monkeypatch, settings):
    row = observation(monkeypatch, **settings)
    assert row["fear_greed_index"] is None
    assert feed.publication_view(row)["grid_target"] is None


@pytest.mark.parametrize("tamper", [
    {"close_confirmed": True}, {"fear_latest_available_date": "2026-12-15"},
    {"fear_data_date": "2026-12-11"}, {"fear_fallback_applied": False},
    {"fear_page_value": 40, "fear_cross_validation": "mismatch"},
    {"fear_fetch_started_at": "2026-12-14T14:15:00+08:00"},
    {"fear_fallback_reason": "same_day_not_close_confirmed"},
])
def test_consumer_rejects_corrupt_carry(monkeypatch, tamper):
    row = {**observation(monkeypatch), **tamper}
    with pytest.raises(RuntimeError):
        feed.validate_observation_clock(row)
    assert feed.publication_view(row)["total_units_target"] is None
