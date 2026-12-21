"""Committed journal semantics across the FIX12 valuation cutover.

Uses the existing checkpoint fixture and controlled dates and prices. All ledger
changes stay under pytest's temporary directory, with no external market calls.
"""
from copy import deepcopy
from datetime import date, datetime, time

import pytest

import ic_im_put_execution_v1 as execution
import poe_ic_im_mainline_v1_4_bot as bot
import poe_ic_im_v1_4_state as state
import test_ic_im_ordinary_put_route_fix_20261013 as old


LOCK = date(2026, 12, 18)
CLOSE = date(2026, 12, 21)
NEXT = date(2026, 12, 22)


def _pair(previous, day):
    signals = {}
    for product, held in state.anchors_from_record(previous).items():
        if day == LOCK:
            signal = old._signal(product, held, day, extra=dict(
                option_monthly_reset_due=True, option_monthly_reset_execution_date=day,
                put_monthly_reset_execution_date=day, core_put_action="RESIZE_OR_ROLL"))
            signal["monthly_put_plan"] = execution.monthly_plan(product, held, signal)
        else:
            event = None
            if day == CLOSE:
                plan = held["monthly_put_pending"]["plan"]
                prices = [dict(contract=c, security_id=i, day=str(day),
                               source="上交所行情接口" if product == "IC" else "中金所官方日行情",
                               close=.3 if product == "IC" else 300.)
                          for c, i in execution.monthly_symbols(plan)]
                event = dict(phase="close", plan=plan, prices=prices)
                held = execution.project_monthly(product, held, event, day)
            signal = old._signal(product, held, day)
            if event:
                signal.update(monthly_put_close_event=event,
                              v14_core_put_mark=execution.monthly_core_mark(event))
            if product == "IC":
                signal["v14_core_put_current_contract"] = held["v14_core_put_contract"]
            signal.update(signal_calculation_started_at=f"{day}T17:00:00+08:00",
                          signal_generated_at=f"{day}T17:02:00+08:00",
                          signal_generation_timing="close_confirmed",
                          signal_complete=True, persistence_eligible=True,
                          grid_entry_source_current="none", grid_entry_source_target="none",
                          grid_action="HOLD", grid_transition_reason="hold_flat",
                          score=.7 if product == "IC" else 1.2,
                          grid_policy=bot.fear_grid.valuation_rule(product),
                          valuation_provenance=dict(market_date=str(day), revision="legulegu_daily_v1",
                                                    mode="proxy", proxy_anchor_date="2026-08-14",
                                                    reason="offline test"))
            signal.update(momentum_units_current=0., momentum_units_target=0., momentum_units_change=0.)
            if product == "IC":
                signal.update(put_current_total_qty=signal["put_current_core_qty"],
                              put_current_grid_qty=0, put_target_grid_qty=0)
            bot.v14_policy.attach_core_calibration(signal)
        signal["v14_opening_events"] = []
        signals[product] = signal
    return signals


@pytest.fixture
def journal(tmp_path, monkeypatch):
    class Clock(datetime):
        session = LOCK

        @classmethod
        def now(cls, tz=None):
            t = datetime.combine(cls.session, time(19), tzinfo=bot.BEIJING)
            return t.astimezone(tz) if tz else t.replace(tzinfo=None)

    monkeypatch.setattr(state, "datetime", Clock)
    monkeypatch.setattr(bot.fear_grid, "_validation_clock", lambda: Clock.now(bot.BEIJING))
    # Old fixture omits the retired feed. Exercise the production valuation
    # validation and actual exchange session boundaries starting on the 21st.
    monkeypatch.setattr(bot.fear_grid, "EFFECTIVE_SIGNAL_DATE", CLOSE)
    monkeypatch.setattr(bot, "_OFFICIAL_EXCHANGE_CALENDAR_YEARS", frozenset({2026, 2027}))
    roll = bot.quarter_roll.roll_state

    def listing(product, held, listed, *args):
        if listed == [product + "2612", product + "2703"]:
            listed = [product + "2703", product + "2706"]
        return roll(product, held, listed, *args)

    monkeypatch.setattr(bot.quarter_roll, "roll_state", listing)
    initial = old._record()
    initial["verified_day"] = "2026-12-17"
    for product, anchor in initial["products"].items():
        anchor.update(last_verified_day=initial["verified_day"], post_core_contract=product + "2703",
                      verified_grid_entry_source="none", verified_next_grid_entry_source="none")
    initial["products"]["IC"].update(
        v14_core_put_contract="510500P2703M06250", v14_core_put_security_id="10012284",
        post_put_contract="510500P2703M06250", post_put_security_id="10012284")
    initial["products"]["IM"].update(
        post_put_contract="MO2703-P-6200", post_core_put_contract="MO2703-P-6200")
    initial["digest"] = state._digest(initial)
    store = state.StateStore(tmp_path)
    store._atomic_write(store.latest_path, initial)
    store._atomic_write(store.journal_dir / "000000-2026-12-17.json", initial)
    records = [initial]
    for day in (LOCK, CLOSE, NEXT):
        Clock.session = day
        parent = records[-1]
        records.append(store.append_confirmed_signals(parent, _pair(parent, day)))
    return store, records, Clock


def test_completed_and_recovered_positions_match(journal):
    store, records, clock = journal
    assert store.load_latest() == records[3]
    assert store.load_sequence(2) == records[2]
    for product in state.PRODUCTS:
        assert records[2]["products"][product]["v14_core_put_entry_premium"] == (
            records[1]["products"][product]["v14_core_put_entry_premium"])
    store._atomic_write(store.latest_path, records[1])
    assert store.recover_committed_successor(records[1], CLOSE) == records[2]
    assert store.recover_committed_successor(records[2], NEXT) == records[3]


@pytest.mark.parametrize("leg,field,value", [
    ("IC", "v14_core_put_entry_premium", 9.),
    ("IM", "v14_core_put_entry_premium", 900.),
    ("IC", "v14_core_put_profit3x_eligible", False),
    ("IM", "v14_core_put_profit3x_eligible", False),
    ("IC", "v14_core_put_current_contract", "510500P2703M05750"),
    ("IM", "core_put_current_contract", "MO2703-P-5600"),
    ("IC", "put_current_core_qty", 1),
    ("IC", "put_current_momentum_qty", 1),
    ("IM", "core_put_current_qty_normalized", 2.),
    ("IC", "signal_complete", False),
    ("IM", "persistence_eligible", False),
    ("IC", "v14_build_id", "wrong build"),
    ("IC", "total_units_current", 77.),
    ("IM", "total_units_target", 77.),
    ("IC", "total_units_change", 1.),
    ("IM", "momentum_units_change", 1.),
    ("IC", "momentum_current_weight", False),
    ("IM", "momentum_units_target", 77.),
    ("IC", "put_current_grid_qty", 1),
    ("IC", "put_target_total_qty", 77),
    ("IM", "total_put_target_qty_normalized", 77.),
    ("IC", "monthly_put_locked", {}),
    ("IM", "monthly_put_reference", {}),
])
def test_same_rejection_for_rehashed_journal(journal, leg, field, value):
    store, records, clock = journal
    for sequence, day in ((2, CLOSE), (3, NEXT)):
        parent, good = records[sequence - 1:sequence + 1]
        clock.session = day
        path = store.journal_dir / f"{sequence:06d}-{day}.json"
        bad = deepcopy(good)
        bad["signals"][leg][field] = value
        bad["digest"] = state._digest(bad)
        store._atomic_write(path, bad)
        store._atomic_write(store.latest_path, bad)
        with pytest.raises(RuntimeError):
            store.load_latest()
        store._atomic_write(store.latest_path, parent)
        with pytest.raises(RuntimeError):
            store.recover_committed_successor(parent, day)
        with pytest.raises(RuntimeError):
            store.append_confirmed_signals(parent, _pair(parent, day))
        assert store.load_latest() == parent
        store._atomic_write(path, good)
        assert store.recover_committed_successor(parent, day) == good


def test_missing_sleeve_or_coherent_false_totals_are_rejected_on_append(journal):
    _, records, _ = journal
    pair = _pair(records[2], NEXT)
    del pair["IC"]["momentum_units_change"]
    with pytest.raises(RuntimeError, match="momentum_units_change"):
        state.derive_next_anchors(records[2], pair)
    pair = _pair(records[2], NEXT)
    pair["IM"].update(momentum_units_target=.5, momentum_units_change=.5,
                      total_units_target=1., total_units_change=.5)
    with pytest.raises(RuntimeError, match="momentum_units_target"):
        state.derive_next_anchors(records[2], pair)


@pytest.mark.parametrize("product", ["IC", "IM"])
@pytest.mark.parametrize("case,reason", [
    ("core_zero", "core_units_current"),
    ("core_excess", "core_units_current"),
    ("core_target", "底仓目标"),
    ("momentum", "当前动量权重"),
    ("grid", "当前网格"),
])
def test_coherent_totals_cannot_replace_verified_sleeves(journal, product, case, reason):
    store, records, _ = journal
    parent, bad = records[2], deepcopy(records[3])
    row = bad["signals"][product]
    if case == "core_target":
        row["core_units_target"] = 0.
    elif case == "momentum":
        row.update(momentum_current_weight=1., momentum_units_current=.5,
                   momentum_units_change=row["momentum_units_target"] - .5)
        bad["products"][product]["verified_momentum_weight"] = 1.
    elif case == "grid":
        target, source, transition = bot.fear_grid.valuation_transition(
            product, .5, "valuation_only", row["score"])
        row.update(grid_current=.5, grid_entry_source_current="valuation_only",
                   grid_target=target, grid_entry_source_target=source, grid_transition_reason=transition,
                   grid_action="HOLD" if target == .5 else "EXIT_GRID")
        bad["products"][product].update(
            verified_grid_units=.5, verified_grid_entry_source="valuation_only",
            verified_next_grid_units=target, verified_next_grid_entry_source=source)
    else:
        row["core_units_current"] = 0. if case == "core_zero" else 5.5
        bot.v14_policy.attach_core_calibration(row)
    for phase in ("current", "target"):
        row["total_units_" + phase] = (
            row["core_units_" + phase] + row["momentum_units_" + phase] + row["grid_" + phase])
    row["total_units_change"] = row["total_units_target"] - row["total_units_current"]
    bad["digest"] = state._digest(bad)
    with pytest.raises(RuntimeError, match=reason):
        state.derive_next_anchors(parent, bad["signals"])
    store._atomic_write(store.journal_dir / f"000003-{NEXT}.json", bad)
    store._atomic_write(store.latest_path, bad)
    with pytest.raises(RuntimeError, match=reason):
        store.load_latest()
    store._atomic_write(store.latest_path, parent)
    with pytest.raises(RuntimeError, match=reason):
        store.recover_committed_successor(parent, NEXT)
    assert store.load_latest() == parent


def test_intermediate_journal_cannot_change_verified_positions(journal):
    store, records, _ = journal
    bad, tail = deepcopy(records[2:])
    bad["products"]["IC"]["verified_momentum_put_qty"] = 1
    bad["digest"] = state._digest(bad)
    tail["previous_digest"] = bad["digest"]
    tail["digest"] = state._digest(tail)
    store._atomic_write(store.journal_dir / f"000002-{CLOSE}.json", bad)
    store._atomic_write(store.journal_dir / f"000003-{NEXT}.json", tail)
    store._atomic_write(store.latest_path, tail)
    with pytest.raises(RuntimeError):
        store.load_sequence(2)
    with pytest.raises(RuntimeError):
        store.load_latest()
