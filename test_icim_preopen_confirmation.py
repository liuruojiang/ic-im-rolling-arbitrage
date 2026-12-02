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
import run_ic_im_v1_4_github_digest as digest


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


def test_consecutive_close_partials_and_preopen_authenticated_observation(monkeypatch, tmp_path):
    """Use real frozen legs, simulate unavailable Fear, and run the native ledger/digest entrypoints."""
    root = Path(__file__).parent / "tests/fixtures/icim_verified_ledger_20261021/journal"
    day = date(2026, 10, 20)
    now = datetime(2026, 10, 20, 20, 1, 47, tzinfo=feed.BEIJING)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(feed, "SAME_DAY_REQUIRED_FROM", day)
    monkeypatch.setattr(feed, "datetime", Clock)
    monkeypatch.setattr(state, "datetime", Clock)
    monkeypatch.setattr(preopen, "datetime", Clock)
    monkeypatch.setattr(digest, "datetime", Clock)
    monkeypatch.setattr(feed, "_bounded_get", lambda *_: (_ for _ in ()).throw(
        feed.requests.ConnectionError("controlled unavailable Fear")))
    monkeypatch.setattr(feed, "fetch_jiu_reference", lambda *_: {})
    monkeypatch.setenv("ICIM_REQUIRE_MIGRATION", "0")
    store = state.StateStore(tmp_path / "state")
    store.journal_dir.mkdir(parents=True)
    for entry in sorted(root.glob("*.json"))[:18]:
        shutil.copyfile(entry, store.journal_dir / entry.name)
    shutil.copyfile(root / "000017-2026-10-19.json", store.latest_path)
    old = store.load_latest()

    def close_fixture(name):
        return json.loads((root / name).read_text(encoding="utf8"))

    first = close_fixture("000018-2026-10-20.json")
    second = close_fixture("000019-2026-10-21.json")
    partials = {}
    for original in (first, second):
        signal_day = date.fromisoformat(original["verified_day"])
        now = min(datetime.fromisoformat(s["signal_generated_at"]) for s in original["signals"].values())
        missing = feed._fetch_score_uncached(signal_day, "close")
        raw = deepcopy(original["signals"])
        for signal in raw.values():
            for key in list(signal):
                if key.startswith("fear_"):
                    del signal[key]
            signal.update(missing, grid_target=signal["grid_current"],
                          grid_entry_source_target=signal["grid_entry_source_current"],
                          grid_action="HOLD", grid_transition_reason="fear_unavailable",
                          signal_complete=False, persistence_eligible=False)
            signal["total_units_target"] = signal["core_units_target"] + signal["momentum_units_target"] + signal["grid_current"]
            signal["total_units_change"] = signal["total_units_target"] - signal["total_units_current"]
        partials[signal_day] = raw

    def unavailable_query(self, query, clock, **kwargs):
        return "native close with unavailable Fear", [], deepcopy(partials[clock.date()])

    monkeypatch.setattr(digest.LedgerCoordinator, "execute_query", unavailable_query)
    for original in (first, second):
        signal_day = date.fromisoformat(original["verified_day"])
        now = max(datetime.fromisoformat(s["signal_generated_at"]) for s in original["signals"].values()).replace(second=59)
        out = tmp_path / signal_day.isoformat()
        result = digest.build_artifacts(state_dir=store.root, out_dir=out, clock=now,
                                       max_sessions=3, expected_market_date=str(signal_day))
        current = store.load_latest()
        pending = store.load_pending_fear(current, signal_day)
        assert result["status"] == result["signal_completeness"] == "partial"
        assert result["market_date"] == result["completed_day"] == str(signal_day)
        assert result["verified_day"] == current["verified_day"] != str(signal_day)
        assert result["digest"] == result["pending_fear_parent_digest"] == pending["parent_digest"] == current["digest"]
        assert result["pending_fear_digest"] == pending["digest"]
        assert set(result["incomplete_components"]) == {"IC.grid", "IC.total_futures", "IM.grid", "IM.total_futures"}
        for product, signal in result["signals"].items():
            assert signal["grid_target"] is None and signal["total_units_target"] is None
            assert signal["grid_action"] == "UNCONFIRMED"
            assert signal["core_units_target"] == original["signals"][product]["core_units_target"]
        text = (out / result["report_file"]).read_text(encoding="utf8")
        assert "# IC / IM 1.4 收盘网格待确认" in text
        assert "本日尚未推进正式账本" in text
        assert "历史模型补录" not in text
        assert (out / "result.json").is_file()
        if original is first:
            assert current["digest"] == old["digest"]
            # The first pending checkpoint does not prevent a newly complete
            # same-day native close from being committed.
            retry_root = tmp_path / "same_day_retry"
            shutil.copytree(store.root, retry_root)

            def qualified_query(self, query, clock, **kwargs):
                self.store.append_confirmed_signals(self.store.load_latest(), first["signals"])
                return "same-day recovered", [], deepcopy(first["signals"])

            monkeypatch.setattr(digest.LedgerCoordinator, "execute_query", qualified_query)
            complete = digest.build_artifacts(
                state_dir=retry_root, out_dir=tmp_path / "same_day_complete",
                clock=now, max_sessions=3, expected_market_date=str(signal_day))
            assert complete["status"] == "ok" and complete["verified_day"] == str(signal_day)
            assert "pending_fear_digest" not in complete and "incomplete_components" not in complete
            assert state.StateStore(retry_root).load_latest()["products"] == first["products"]
            monkeypatch.setattr(digest.LedgerCoordinator, "execute_query", unavailable_query)
        else:
            assert current["verified_day"] == first["verified_day"]
            assert current["products"] == first["products"]
            assert all(s["grid_decision_status"] == feed.EXPIRED_PREOPEN for s in current["signals"].values())

    cutoff = feed.next_open_cutoff(date.fromisoformat(second["verified_day"]))
    now = cutoff.replace(minute=20)
    source = {k: v for k, v in second["signals"]["IC"].items() if k.startswith("fear_")}
    source.update(fear_fetch_started_at=now.isoformat(), fear_retrieved_at=now.isoformat(),
                  fear_data_status="retrospective_replay")
    monkeypatch.setattr(feed, "fetch_score", lambda *_: pytest.fail("authenticated observation must not re-fetch"))
    expired_root = tmp_path / "expired"
    missing_root = tmp_path / "missing"
    shutil.copytree(store.root, expired_root)
    shutil.copytree(store.root, missing_root)
    signal_day = date.fromisoformat(second["verified_day"])
    missing_store = state.StateStore(missing_root)
    original_path = missing_store.pending_fear_path(signal_day)
    original_path.rename(original_path.with_suffix(".withheld"))
    with pytest.raises(FileNotFoundError):
        preopen.resume_preopen(missing_root, observed=source)
    assert missing_store.load_latest()["digest"] == current["digest"]
    with pytest.raises(ValueError):
        preopen.expire_pending_after_open(expired_root)
    with pytest.raises(RuntimeError):
        preopen.resume_preopen(store.root, observed={**source, "fear_data_date": "2026-10-20"})
    assert store.load_latest()["digest"] == current["digest"]
    result = preopen.resume_preopen(store.root, observed=source)
    assert result["status"] == "confirmed"
    assert store.load_latest()["products"] == second["products"]
    assert preopen.resume_preopen(store.root, observed={"bad": True})["status"] == "already_confirmed"
    now = cutoff
    with pytest.raises(ValueError):
        preopen.resume_preopen(store.root, observed=source)
    with pytest.raises(FileNotFoundError):
        preopen.expire_pending_after_open(missing_root)
    assert missing_store.load_latest()["digest"] == current["digest"]
    expired = preopen.expire_pending_after_open(expired_root)
    assert expired["status"] == "expired_no_trade"
    expired_head = state.StateStore(expired_root).load_latest()
    assert expired_head["digest"] == expired["digest"]
    assert all(s["grid_decision_status"] == feed.EXPIRED_PREOPEN and
               s["grid_current"] == s["grid_target"] and s["fear_greed_index"] is None
               for s in expired_head["signals"].values())
    assert preopen.expire_pending_after_open(expired_root)["status"] == "already_confirmed"
    assert preopen.expire_pending_after_open(store.root)["status"] == "already_confirmed"
    now = cutoff.replace(hour=15, minute=0)
    with pytest.raises(ValueError):
        preopen.expire_pending_after_open(expired_root)
