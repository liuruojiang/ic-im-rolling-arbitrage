"""Real published split source: keep six-component input, display composite."""
import gzip
from pathlib import Path
from datetime import date, datetime

import pytest
import ic_im_fear_grid_v1 as feed

FIXTURE = Path(__file__).parent / 'tests/fixtures/fear_split_20261109'


def test_real_csv_retains_six_component_input():
    values = feed._parse_csv(gzip.decompress((FIXTURE / 'source.csv.gz').read_bytes()))
    assert values[date(2026, 11, 6)] == 18.97
    assert values[date(2026, 11, 6)] != 10.01


def test_real_page_retains_six_component_input():
    day, value, updated = feed._parse_page(gzip.decompress((FIXTURE / 'page.html.gz').read_bytes()))
    assert day == date(2026, 11, 6) and value == 18.97
    assert updated.date() == date(2026, 11, 7)


@pytest.mark.parametrize('raw', [
    b'date,fear_greed_index,unknown\n2026-11-06,10.01,18.97\n',
    b'date,fear_greed_index,short_term_sentiment\n2026-11-06,10.01,\n',
    b'date,fear_greed_index,short_term_sentiment\n2026-11-06,10.01,nan\n',
    b'date,fear_greed_index,short_term_sentiment\n2026-11-06,10.01,101\n',
    b'date,fear_greed_index,short_term_sentiment\n2026-11-06,10.01,18.97\n2026-11-06,10.01,18.97\n',
])
def test_split_source_never_substitutes_composite_for_missing_legacy(raw):
    with pytest.raises(ValueError): feed._parse_csv(raw)


def real_feed(monkeypatch, mode='close'):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 9, 20 if mode == 'close' else 14, 20, tzinfo=tz)
    monkeypatch.setattr(feed, 'datetime', Clock)
    monkeypatch.setattr(feed, '_validation_clock', lambda: Clock.now(feed.BEIJING))
    monkeypatch.setattr(feed, '_bounded_get', lambda url, limit: gzip.decompress(
        (FIXTURE / ('source.csv.gz' if url == feed.CSV_URL else 'page.html.gz')).read_bytes()))
    return feed._fetch_score_uncached(date(2026, 11, 9), mode)


@pytest.mark.parametrize('mode', ['intraday', 'close'])
def test_saved_real_split_sources_preserve_fallback_and_display_both(monkeypatch, mode):
    evidence = real_feed(monkeypatch, mode)
    assert evidence['fear_greed_index'] == 18.97
    assert evidence['fear_data_date'] == '2026-11-06'
    assert evidence['fear_cross_validation'] == 'matched'
    assert evidence['fear_data_status'] == ('close_previous_session' if mode == 'close' else 'intraday_previous_session')
    assert evidence['fear_composite_reference']['value'] == 10.01
    assert evidence['fear_composite_reference']['role'] == 'reference_only'
    assert evidence['fear_composite_reference']['data_date'] == '2026-11-06'
    assert evidence['fear_composite_reference']['cross_validation'] == 'matched'
    for value in ('18.97', '10.01', 'short_term_sentiment', '仅观察', '原账本原值不回写'):
        assert value in feed.source_disclosure(evidence)


def test_new_composite_cannot_trigger_grid_exit(monkeypatch):
    evidence = real_feed(monkeypatch)
    evidence['fear_composite_reference']['value'] = 99
    assert feed.transition('IC', .5, 'fear_only', 2, evidence['fear_greed_index']) == (.5, 'fear_only', 'hold_grid')


@pytest.mark.parametrize('replacement', ['<p class="fg-stat-label">短期市场情绪</p>', '短期市场情绪'])
def test_new_page_without_legacy_score_cannot_fall_back_to_main(replacement):
    raw = gzip.decompress((FIXTURE / 'page.html.gz').read_bytes()).decode('utf8')
    with pytest.raises(RuntimeError): feed._parse_page(raw.replace(replacement, 'missing').encode())


def test_duplicate_legacy_page_card_is_rejected():
    raw = gzip.decompress((FIXTURE / 'page.html.gz').read_bytes())
    duplicate = '<p class="fg-stat-label">短期市场情绪</p><p class="fg-stat-value">18.97</p>'.encode()
    with pytest.raises(RuntimeError): feed._parse_page(raw + duplicate)


@pytest.mark.parametrize("mode", ["close", "intraday"])
def test_first_missing_session_waits_without_using_previous_reading(monkeypatch, mode):
    # The original, human-verified Nov 9 capture only contains Nov 6.
    # Replay this exact source either side of the policy boundary.
    carried = real_feed(monkeypatch, mode)
    monkeypatch.setattr(feed, "SAME_DAY_REQUIRED_FROM", date(2026, 11, 9))
    pending = real_feed(monkeypatch, mode)
    base = dict(market_date="2026-11-09", close_confirmed=mode == "close",
                grid_current=.5, grid_target=0., grid_action="EXIT_GRID", total_units_target=1.)
    assert pending["fear_greed_index"] is None and pending["fear_data_date"] is None
    assert pending["fear_fallback_applied"] is False
    assert pending["fear_latest_available_date"] == "2026-11-06"
    assert pending["fear_data_status"] == "unavailable"
    feed.validate_source_evidence({**base, **pending})
    with pytest.raises(RuntimeError, match="上一交易日"):
        feed.validate_source_evidence({**base, **carried})
    for evidence in (carried, pending):
        view = feed.publication_view({**base, **evidence})
        assert (view["grid_action"], view["grid_target"], view["total_units_target"]) == (
            "UNCONFIRMED", None, None)
        assert view["grid_current"] == .5


@pytest.mark.parametrize("has_signal_date", [True, False])
def test_next_session_retry_requires_previous_signals_own_dated_row(monkeypatch, has_signal_date):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 3, 9, 10, tzinfo=tz)

    def csv_only(url, limit):
        if url != feed.CSV_URL:
            raise RuntimeError("fixture supplies CSV only")
        rows = b"date,fear_greed_index,short_term_sentiment\n2026-12-01,20.72,37.60\n"
        return rows + (b"2026-12-02,21.30,22.00\n" if has_signal_date else b"")

    monkeypatch.setattr(feed, "datetime", Clock)
    monkeypatch.setattr(feed, "_bounded_get", csv_only)
    signal = dict(market_date="2026-12-02", close_confirmed=True,
                  signal_generated_at=Clock.now(feed.BEIJING).isoformat(),
                  signal_generation_timing="retrospective_replay")
    evidence = feed.fetch_score(date(2026, 12, 2), "close")
    feed.validate_source_evidence({**signal, **evidence})
    assert evidence["fear_fallback_applied"] is False
    if has_signal_date:
        assert evidence["fear_data_date"] == "2026-12-02"
        assert evidence["fear_greed_index"] == 22
        assert evidence["fear_data_status"] == "retrospective_replay"
    else:
        assert evidence["fear_greed_index"] is None
        assert feed.publication_view({**signal, **evidence})["grid_action"] == "UNCONFIRMED"
