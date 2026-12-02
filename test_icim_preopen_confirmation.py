from datetime import date, datetime
import gzip
import json
from copy import deepcopy
import shutil
from pathlib import Path

import pytest

import ic_im_fear_grid_v1 as feed
import run_icim_preopen_confirmation as preopen
import poe_ic_im_v1_4_state as state


def test_preopen_window_uses_exchange_sessions_and_rejects_open():
    zone = feed.BEIJING
    assert preopen.preopen_window(datetime(2026, 12, 7, 9, 20, tzinfo=zone)) == (
        date(2026, 12, 4), datetime(2026, 12, 7, 9, 30, tzinfo=zone))
    for moment in [datetime(2026, 12, 5, 9, 20, tzinfo=zone), datetime(2026, 12, 7, 9, 30, tzinfo=zone)]:
        with pytest.raises(ValueError):
            preopen.preopen_window(moment)


def test_actual_source_validator_with_simulated_preopen_clock(monkeypatch):
    fixture = Path(__file__).parent / 'tests/fixtures/fear_split_20261109'
    fetched = datetime(2026, 11, 9, 9, 5, tzinfo=feed.BEIJING)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fetched.astimezone(tz)
    monkeypatch.setattr(feed, 'datetime', Clock)
    monkeypatch.setattr(feed, '_bounded_get', lambda url, limit: gzip.decompress(
        (fixture / ('source.csv.gz' if url == feed.CSV_URL else 'page.html.gz')).read_bytes()))
    day = date(2026, 11, 6)
    deadline = fetched.replace(minute=30)
    observed = feed._fetch_score_uncached(day, 'close')
    assert observed['fear_greed_index'] == 18.97
    monkeypatch.setattr(feed, 'SAME_DAY_REQUIRED_FROM', day)
    signals = dict(observed, market_date=day, next_trade_date=fetched.date(), close_confirmed=True,
                   grid_decision_status=feed.CONFIRMED_PREOPEN, grid_decision_recorded_at=fetched.isoformat(),
                   grid_decision_deadline=deadline.isoformat(), grid_pending_digest='a'*64,
                   signal_generated_at='2026-11-06T20:00:00+08:00', signal_generation_timing='close_confirmed')
    feed.validate_source_evidence(signals, validation_clock=fetched)
    with pytest.raises(RuntimeError):
        feed.validate_source_evidence(dict(signals, grid_decision_recorded_at=deadline.isoformat()),
                                      validation_clock=deadline)
    with pytest.raises(RuntimeError):
        feed.validate_source_evidence(dict(signals, fear_data_date='2026-11-05'), validation_clock=fetched)


def test_actual_commit_guard_after_fsync(monkeypatch, tmp_path):
    deadline = datetime(2026, 12, 3, 9, 30, tzinfo=feed.BEIJING)
    now = deadline.replace(minute=29)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(state, 'datetime', Clock)
    original_sync = state.os.fsync
    def sync_past_open(fd):
        nonlocal now
        original_sync(fd)
        now = deadline
    monkeypatch.setattr(state.os, 'fsync', sync_past_open)
    store = state.StateStore(tmp_path, journal_deadline=deadline)
    target = store.journal_dir / '000001-2026-12-02.json'
    with pytest.raises(TimeoutError):
        store._atomic_write(target, {'verified_day': '2026-12-02'})
    assert not target.exists() and not store.latest_path.exists()


@pytest.mark.parametrize("decision", ["confirmed_preopen", "expired_preopen_no_trade"])
def test_pending_real_ledger_other_legs_frozen(monkeypatch, tmp_path, decision):
    # Real approved ledger with a simulated missing Fear source and cutoff.
    root = Path(__file__).parent / "tests/fixtures/icim_verified_ledger_20261021/journal"
    day = date(2026, 10, 20)
    now = datetime(2026, 10, 20, 20, 1, 47, tzinfo=feed.BEIJING)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(feed, 'SAME_DAY_REQUIRED_FROM', day)
    monkeypatch.setattr(feed, 'datetime', Clock)
    monkeypatch.setattr(state, 'datetime', Clock)
    monkeypatch.setattr(feed, '_bounded_get', lambda *_: (_ for _ in ()).throw(
        feed.requests.ConnectionError('outage')))
    missing = feed._fetch_score_uncached(day, 'close')
    now = now.replace(minute=4)
    store = state.StateStore(tmp_path)
    store.journal_dir.mkdir()
    for entry in sorted(root.glob('*.json'))[:18]:
        shutil.copyfile(entry, store.journal_dir / entry.name)
    shutil.copyfile(root/'000017-2026-10-19.json', store.latest_path)
    base = store.load_latest()
    saved = json.loads((root/'000018-2026-10-20.json').read_text(encoding='utf-8'))
    pending = deepcopy(saved["signals"])
    for signal in pending.values():
        for key in list(signal):
            if key.startswith('fear_'):
                del signal[key]
        signal.update(missing)
        signal.update(grid_target=signal['grid_current'], grid_entry_source_target=signal['grid_entry_source_current'],
                      grid_action='HOLD', grid_transition_reason='fear_unavailable', signal_complete=False,
                      persistence_eligible=False)
    store.save_pending_fear(base, day, pending)
    assert store.load_latest()['digest'] == base['digest']
    now = datetime(2026, 10, 21, 9, 20, tzinfo=feed.BEIJING)
    cutoff = now.replace(minute=30)
    source = {k: v for k, v in saved["signals"]["IC"].items() if k.startswith("fear_")}
    source.update(fear_fetch_started_at=now.isoformat(), fear_retrieved_at=now.isoformat(),
                  fear_data_status='retrospective_replay')
    if decision == feed.EXPIRED_PREOPEN:
        with pytest.raises(RuntimeError):
            store.resolve_pending_fear(base, day)
        now = cutoff
        with pytest.raises(RuntimeError):
            state.StateStore(tmp_path, journal_deadline=cutoff).resolve_pending_fear(base, day, observed=source)
        with pytest.raises(RuntimeError, match="跨日网格"):
            store.append_confirmed_signals(base, saved["signals"])
        assert store.load_latest()['digest'] == base['digest']
        recorded = store.resolve_pending_fear(base, day)
    else:
        store = state.StateStore(tmp_path, journal_deadline=cutoff)
        with pytest.raises(RuntimeError, match="仍未取得"):
            store.resolve_pending_fear(base, day, observed=missing)
        with pytest.raises(RuntimeError, match="仍未取得"):
            store.resolve_pending_fear(base, day, observed=dict(source, fear_data_date='2026-10-19'))
        with pytest.raises(RuntimeError, match="内容哈希不符"):
            store.load_pending_fear(dict(base, digest='b'*64), day)
        recorded = store.resolve_pending_fear(base, day, observed=source)
    assert store.load_latest()['digest'] == recorded['digest']
    for product, signal in recorded["signals"].items():
        assert signal["grid_decision_status"] == decision
        assert signal["signal_generated_at"] == saved["signals"][product]["signal_generated_at"]
        if decision == feed.EXPIRED_PREOPEN:
            assert signal["grid_current"] == signal["grid_target"]
            assert signal["grid_entry_source_current"] == signal["grid_entry_source_target"]
            assert signal["fear_greed_index"] is None
        else:
            assert signal["fear_greed_index"] == source["fear_greed_index"]
        assert recorded["products"][product] == saved["products"][product]
    # The next close makes its own decision with its native same-day read,
    # including when the previous day's value never reappeared.
    now = datetime(2026, 10, 21, 20, 5, tzinfo=feed.BEIJING)
    next_session = json.loads((root/'000019-2026-10-21.json').read_text(encoding='utf-8'))
    updated = state.StateStore(tmp_path).append_confirmed_signals(recorded, next_session["signals"])
    assert updated["previous_digest"] == recorded["digest"]
    assert updated["products"] == next_session["products"]
    assert all(s["fear_data_date"] == "2026-10-21" and s["fear_greed_index"] == 37.27
               for s in updated["signals"].values())
