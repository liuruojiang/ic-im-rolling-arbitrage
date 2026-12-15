"""Strict previous-session exception for estimates, never for official closes."""
from datetime import date, datetime

import pytest

import ic_im_fear_grid_v1 as feed
from test_ic_im_fear_page_layout_20261202 import FORMAL


def observation(monkeypatch, *, day="2026-12-15", csv_day="2026-12-14", page_day="2026-12-14",
                csv_value="37.60", hour=14, mode="intraday", csv_extra="", page_update=None):
    session = date.fromisoformat(day)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(session.year, session.month, session.day, hour, 15, tzinfo=tz)

    def read(url, limit):
        if url == feed.CSV_URL and csv_day:
            return f"date,fear_greed_index,short_term_sentiment\n{csv_day},20.72,{csv_value}\n{csv_extra}".encode()
        if url == feed.PAGE_URL and page_day:
            return FORMAL.replace("2026-12-01", page_day).replace(
                "2026-12-02 06:19", page_update or day + " 06:19").encode()
        raise TimeoutError

    monkeypatch.setattr(feed, "datetime", Clock)
    result = feed._fetch_score_uncached(session, mode, read=read)
    return dict(result, market_date=day, close_confirmed=mode == "close", mode=mode,
                signal_generated_at=Clock.now(feed.BEIJING).isoformat(),
                signal_generation_timing=("close_confirmed" if mode == "close"
                                          else "intraday_hypothetical_if_now_close"),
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


@pytest.mark.parametrize("trailer", [
    "2026-12-15,22,12\n2026-12-15,21,51\n",
    "2026-12-15,22,12\n2026-12-13,21,51\n",
    "2026-12-15,22\n",
])
def test_damaged_csv_is_not_nonpublication(monkeypatch, trailer):
    row = observation(monkeypatch, csv_extra=trailer)
    reason = "日期顺序非法" if trailer.count("\n") == 2 else "行字段不符"
    assert reason in row["fear_source_errors"]["csv"]
    assert row["fear_greed_index"] is None and not row["fear_fallback_applied"]
    assert feed.publication_view(row)["total_units_target"] is None


@pytest.mark.parametrize("stamp,accepted", [
    ("2026-12-14 14:01", False), ("2026-12-14 15:00", False),
    ("2026-12-14 15:01", True), ("2026-12-15 06:18", True),
])
def test_prior_page_must_have_been_updated_after_its_close(monkeypatch, stamp, accepted):
    row = observation(monkeypatch, csv_day=None, page_update=stamp)
    assert row["fear_fallback_applied"] is accepted
    assert (feed.publication_view(row)["total_units_target"] is not None) is accepted


def test_valid_today_despite_other_malformed_source(monkeypatch):
    row = observation(monkeypatch, page_day="2026-12-15",
                      csv_extra="2026-12-15,12,13\n2026-12-15,25,43\n")
    feed.validate_source_evidence(row)
    assert row["fear_selected_source"] == "page" and row["fear_data_date"] == "2026-12-15"
    assert not row["fear_fallback_applied"]


@pytest.mark.parametrize("bad", [
    {"fear_strategy_metric": None}, {"fear_greed_index": 37.604},
    {"signal_generated_at": None}, {"mode": "close"},
    {"signal_generation_timing": "retrospective_replay"},
    {"fear_source_warning": ""}, {"fear_page_updated_at": "2026-12-14T15:00:00+08:00"},
    {"fear_csv_observations": {"2026-12-15": 12}}, {"fear_csv_sha256": "a" * 64},
    {"fear_fetch_started_at": "2026-12-15T08:59:00+08:00"},
])
def test_bad_single_page_proof_blocks_targets(monkeypatch, bad):
    row = {**observation(monkeypatch, csv_day=None), **bad}
    with pytest.raises(RuntimeError):
        feed.validate_source_evidence(row)
    assert feed.publication_view(row)["grid_target"] is None


@pytest.mark.parametrize("bad_csv", [
    b"", b"x" * (1024 * 1024 + 1),
    b"date,fear_greed_index\n2026-12-14,11\n",
    b"date,fear_greed_index,short_term_sentiment\n2026-12-14,12,\n",
], ids=["empty", "oversize", "ambiguous", "missing-six"])
def test_http_success_with_invalid_snapshot_is_not_a_transport_outage(monkeypatch, bad_csv):
    observation(monkeypatch)
    page = FORMAL.replace("2026-12-01", "2026-12-14").replace("2026-12-02", "2026-12-15")
    def response(url, **kwargs):
        result = feed.requests.Response()
        result.status_code = 200
        result._content = bad_csv if url == feed.CSV_URL else page.encode()
        return result

    monkeypatch.setattr(feed.requests, "get", response)
    row = feed._fetch_score_uncached(date(2026, 12, 15), "intraday")
    assert row["fear_greed_index"] is None and not row["fear_fallback_applied"]
    assert "暂停沿用" in row["fear_source_warning"]


@pytest.mark.parametrize("fault,allow", [
    (403, False), (401, False), (404, False), (503, True),
    (feed.requests.exceptions.SSLError, False),
    (feed.requests.exceptions.ChunkedEncodingError, False),
    (feed.requests.exceptions.ContentDecodingError, False),
    (feed.requests.Timeout, True),
])
def test_carry_only_on_transient_interruption(monkeypatch, fault, allow):
    observation(monkeypatch)
    page = FORMAL.replace("2026-12-01", "2026-12-14").replace("2026-12-02", "2026-12-15")

    def response(url, **kwargs):
        result = feed.requests.Response()
        result.status_code = 200
        result._content = page.encode()
        if url == feed.CSV_URL:
            if not isinstance(fault, int):
                raise fault("unavailable")
            result.status_code = fault
        return result

    monkeypatch.setattr(feed.requests, "get", response)
    row = feed._fetch_score_uncached(date(2026, 12, 15), "intraday")
    assert row["fear_fallback_applied"] is allow
    assert row["fear_greed_index"] == (37.6 if allow else None)


@pytest.mark.parametrize("status,headers,allow", [
    (206, {}, False), (200, {"Content-Range": "bytes 0-65/99"}, False),
    (200, {"Content-Length": "99"}, False),
    (200, {"Content-Length": "99", "Content-Encoding": "gzip"}, True),
])
def test_valid_prior_prefix_does_not_prove_whole_file(monkeypatch, status, headers, allow):
    observation(monkeypatch)

    def response(url, **kwargs):
        if url == feed.PAGE_URL:
            raise feed.requests.Timeout
        result = feed.requests.Response()
        result.status_code = status
        result.headers.update(headers)
        result._content = b"date,fear_greed_index,short_term_sentiment\n2026-12-14,19.34,37.60\n"
        return result

    monkeypatch.setattr(feed.requests, "get", response)
    row = feed._fetch_score_uncached(date(2026, 12, 15), "intraday")
    assert row["fear_fallback_applied"] is allow
    assert row["fear_greed_index"] == (37.6 if allow else None)
