"""FIX12 regression probes; controlled transition quotes are fixture data."""
from copy import deepcopy
from datetime import date, datetime, time, timedelta

import pandas as pd
import pytest

import ic_im_v1_4_policy as policy
import poe_ic_im_mainline_v1_4_bot as bot
import poe_ic_im_v1_4_state as state
import run_ic_im_v1_4_github_digest as report
import test_ic_im_ordinary_put_route_fix_20261013 as old_fixture


DAY = date(2026, 12, 3)
NEXT = date(2026, 12, 4)


def test_volume_d_waits_for_confirmation_and_excludes_placeholders():
    ratios = pd.Series([float("nan"), .84, .84, .84, .85, .85, .85, .85, .85, .85,
                        .84, .84, 1.249, 1.25])
    placeholders = pd.Series(False, index=ratios.index)
    placeholders.iloc[[2, 6]] = True
    actual = bot._im_volume_confirmation(ratios, placeholders, .85)
    assert actual.tolist() == [True, True, True, False, False, False, False, False, False, True,
                               True, False, False, True]


def test_grid_cutover_and_existing_entry_identity():
    previous = DAY - timedelta(days=1)
    assert report.delivery_revision_for_signal_day(previous) == report.FIX11_DELIVERY_REVISION
    assert report.delivery_revision_for_signal_day(DAY) == report.DELIVERY_REVISION
    old = bot.grid_rule("IM", previous)
    new = bot.grid_rule("IM", DAY)
    ic = bot.grid_rule("IC", DAY)
    transition = bot.fear_grid.transition
    assert transition("IM", 0., "none", 1.2, 20., rule=old) == (.5, "both", "enter_both")
    assert transition("IM", 0., "none", 1.2, 20., rule=new) == (0., "none", "hold_flat")
    assert transition("IM", 0., "none", .9, 15., rule=new) == (.5, "both", "enter_both")
    assert transition("IC", 0., "none", .5, 20., rule=ic) == (.5, "valuation_only", "enter_valuation_only")
    assert transition("IM", .5, "valuation_only", 1.7, 20., rule=new) == (0., "none", "exit_valuation")
    assert transition("IM", .5, "fear_only", 3., 49.9, rule=new) == (.5, "fear_only", "hold_grid")


def im_close(anchor, day=DAY, **fields):
    values = dict(product="IM", market_date=day, next_trade_date=bot._roll_forward_exchange_day(day + timedelta(days=1)),
                  close_confirmed=True, option_monthly_reset_due=False, momentum_next_weight=0.,
                  grid_target=0., core_units_current=.5, core_units_target=.5,
                  total_units_current=.5, total_units_target=.5,
                  v13_parent_puts_per_full_core=4, valuation_puts_per_full_core=1,
                  momentum_120=.1, momentum_put_target_qty_normalized=0.,
                  momentum_put_target_contract=None,
                  core_put_target_qty_normalized=2., core_put_target_contract="MO2703-P-7200",
                  core_put_current_qty_normalized=anchor.get("verified_core_put_qty_normalized", 0.),
                  total_put_target_qty_normalized=2.)
    values.update(fields)
    return values


def seller():
    return dict(tradable=True, iv=.6, contract="MO2701-P-6500",
                qty_normalized=1.5, premium=70., expiry=date(2027, 1, 15))


def confirmed_im_seller_anchor():
    anchor = policy.default_extension("IM")
    anchor.update(v14_route_state="short_put", v14_cycle_id="short",
                  v14_last_event_id="short-open", v14_short_put_contract="MO2701-P-6500",
                  v14_short_put_qty_normalized=1.5, v14_short_put_entry_premium=70.,
                  v14_short_put_expiry=date(2027, 1, 15),
                  v14_short_put_cost_basis="confirmed_dated_open", v14_short_put_entry_price_day=DAY)
    return anchor


def test_sell_put_cap_and_momentum_are_independent():
    anchor = confirmed_im_seller_anchor()
    signal = im_close(anchor, v14_short_put_mark=80., v14_short_put_mark_day=DAY,
                      v14_short_put_mark_contract=anchor["v14_short_put_contract"],
                      momentum_put_target_qty_normalized=1.5, momentum_put_target_contract="MO2703-P-6900")
    target = policy.apply_policy("IM", signal, anchor, candidate=None)
    assert target["im_volume_policy_revision"] == policy.IM_VOLUME_D_REVISION
    assert target["core_put_target_qty_normalized"] == 1.5
    assert target["momentum_put_target_qty_normalized"] == 1.5
    assert target["total_put_target_qty_normalized"] == 3.
    assert target["core_units_target"] == 0.
    no_ordinary_protection = policy.apply_policy("IM", {**signal, "core_put_target_qty_normalized": 0.}, anchor, candidate=None)
    assert no_ordinary_protection["core_put_target_qty_normalized"] == 0.
    assert no_ordinary_protection["momentum_put_target_qty_normalized"] == 1.5
    old_target = policy.apply_policy("IM", {**signal, "market_date": DAY - timedelta(days=1),
                                           "v14_short_put_mark_day": DAY - timedelta(days=1)}, anchor, candidate=None)
    assert old_target["core_put_target_qty_normalized"] == 0.


def test_cap_only_quantity_change_keeps_existing_three_times_basis():
    anchor = policy.default_extension("IM")
    anchor.update(post_core_contract="IM2612", post_core_put_contract="MO2703-P-7200",
                  verified_core_put_qty_normalized=2., verified_parent_puts=4,
                  v14_core_put_entry_premium=70., v14_core_put_profit3x_eligible=True)
    close = policy.apply_policy("IM", im_close(anchor), anchor, candidate=seller())
    assert close["v14_action"] == "ENTER_SHORT_PUT"
    assert {leg["contract"] for leg in close["v14_short_put_open_pending"]["required_quotes"]} == {"IM2612", "MO2701-P-6500"}
    bot._v14_schedule_ordinary_put("IM", close, anchor, None)
    state.validate_ordinary_put_plan("IM", anchor, close, DAY)
    plan = close["v14_ordinary_put_pending"]
    assert plan["legs"]["core"]["old_qty"] == 2.
    assert plan["legs"]["core"]["new_qty"] == 1.5
    assert plan["preserve_core_entry_basis"] is True
    held_at_open = {**anchor, **{key: close[key] for key in policy.default_extension("IM")}}
    marked = policy.project_ordinary_open("IM", held_at_open, plan,
        [{"contract": "MO2703-P-7200", "security_id": None, "openprice": 250.}])
    assert marked["verified_core_put_qty_normalized"] == 1.5
    assert marked["v14_core_put_entry_premium"] == 70.
    invalid = deepcopy(close)
    invalid["v14_ordinary_put_pending"]["preserve_core_entry_basis"] = False
    with pytest.raises(RuntimeError, match="基准保留标记"):
        state.validate_ordinary_put_plan("IM", anchor, invalid, DAY)


def test_expired_im_seller_cannot_request_new_protection_without_direction():
    anchor = confirmed_im_seller_anchor()
    anchor["v14_short_put_expiry"] = DAY
    result = policy.apply_policy("IM", im_close(anchor), anchor, candidate=None)
    assert result["v14_settlement_pending"] is True
    assert result["core_put_target_qty_normalized"] == 0.
    confirmed = im_close(anchor, v14_model_settlement_confirmed=True,
                         v14_model_settlement_outcome="assigned", v14_recovery_net_pnl_mark=-.1)
    result = policy.apply_policy("IM", confirmed, anchor, candidate=None)
    assert result["v14_route_state"] == "cash_wait"
    assert result["core_put_target_qty_normalized"] == 0.
    restored = policy.apply_policy("IM", im_close(result, v14_model_recovery_future_confirmed=True,
                                    v14_recovery_net_pnl_mark=-.1), result, candidate=None)
    assert restored["v14_route_state"] == "recovery_future"
    assert restored["core_put_target_qty_normalized"] == 2.


@pytest.mark.parametrize("route", ["short_put", "assigned_etf", "recovery_future"])
def test_ic_keeps_independent_core_put_on_protected_route(route):
    anchor = old_fixture._record()["products"]["IC"]
    anchor.update(v14_route_state=route, v14_cycle_id="ic-test",
                  v14_last_event_id="ic-event", v14_recovery_net_pnl=-.1)
    if route == "short_put":
        anchor.update(v14_short_put_contract="510500P2701M05500", v14_short_put_security_id="10012098",
                      v14_short_put_qty_normalized=10., v14_short_put_entry_premium=.15,
                      v14_short_put_expiry=date(2027, 1, 27))
    close = old_fixture._signal("IC", state._decode_anchor(anchor), DAY)
    assert close["v14_route_state"] == route
    assert close["put_target_core_qty"] == 14
    assert close["v14_core_put_contract"] == "510500P2612M07500"
    assert close["v14_core_put_entry_premium"] == .4



def test_short_entry_cap_survives_two_ledger_appends_and_restart(monkeypatch, tmp_path):
    from ic_im_put_execution_v1 import project_short_open

    class LedgerClock(datetime):
        day = DAY

        @classmethod
        def now(cls, tz=None):
            current = datetime.combine(cls.day, time(18), tzinfo=bot.BEIJING)
            return current.astimezone(tz) if tz is not None else current.replace(tzinfo=None)

    monkeypatch.setattr(state, "datetime", LedgerClock)
    # Keep the signed opening and continuation path intact while isolating
    # the grid-source contract in the separate date-aware grid test.
    monkeypatch.setattr(bot.fear_grid, "EFFECTIVE_SIGNAL_DATE", date(2100, 1, 1))
    monkeypatch.setattr(bot, "_OFFICIAL_EXCHANGE_CALENDAR_YEARS", frozenset({2026, 2027}))
    before = old_fixture._record()
    previous = (DAY - timedelta(days=1)).isoformat()
    before["verified_day"] = previous
    for anchor in before["products"].values():
        anchor["last_verified_day"] = previous
    im = before["products"]["IM"]
    im.update(verified_parent_puts=4, verified_core_put_qty_normalized=2.,
              verified_put_qty_normalized=2., verified_total_put_qty_normalized=2.,
              post_core_put_equivalent_units=1., post_put_equivalent_units=1.)
    before["digest"] = state._digest(before)
    store = state.StateStore(tmp_path)
    store._atomic_write(store.latest_path, before)
    store._atomic_write(store.journal_dir / f"000000-{previous}.json", before)
    anchors = state.anchors_from_record(store.load_latest())
    close = old_fixture._signal("IM", anchors["IM"], DAY, candidate=seller(),
                                extra={"momentum_120": .1, "valuation_puts_per_full_core": 1})
    signals = {"IM": close, "IC": old_fixture._signal("IC", anchors["IC"], DAY)}
    for signal in signals.values():
        signal["v14_opening_events"] = []
    LedgerClock.day = NEXT
    with pytest.raises(RuntimeError, match="跨日网格必须由信号日原件"):
        store.append_confirmed_signals(before, signals)
    assert store.load_latest()["digest"] == before["digest"]
    LedgerClock.day = DAY
    record = store.append_confirmed_signals(before, signals)
    held = state.anchors_from_record(state.StateStore(tmp_path).load_latest())
    im = held["IM"]
    assert im["verified_core_put_qty_normalized"] == 2.
    assert im["v14_short_put_open_pending"]["new_qty"] == 1.5
    assert im["v14_ordinary_put_pending"]["legs"]["core"]["new_qty"] == 1.5

    ordinary_plan = im["v14_ordinary_put_pending"]
    core_price = {"contract": ordinary_plan["legs"]["core"]["new_contract"],
                  "security_id": None, "price_day": NEXT, "openprice": 500., "source": "controlled_open"}
    short_plan = im["v14_short_put_open_pending"]
    short = {"kind": "short_put", "plan": short_plan, "status": "confirmed_open_research_price",
             "prices": [{**row, "price_day": NEXT, "openprice": 90. if row["kind"] == "option" else 6500.,
                         "source": "controlled_open"} for row in short_plan["required_quotes"]]}
    with pytest.raises(RuntimeError, match="synchronized core-Put cap reduction"):
        project_short_open("IM", im, short, NEXT)
    opened = policy.project_ordinary_open("IM", im, ordinary_plan, [core_price])
    opened = project_short_open("IM", opened, short, NEXT)
    end = old_fixture._signal("IM", opened, NEXT, extra={"v13_parent_puts_per_full_core": 4,
                            "core_put_target_qty_normalized": 2., "total_put_target_qty_normalized": 2.})
    end.update(v14_opening_events=[short], v14_ordinary_put_open_status="confirmed_open_research_price",
               v14_ordinary_put_open_plan=ordinary_plan, v14_ordinary_put_open_prices=[core_price])
    other = old_fixture._signal("IC", held["IC"], NEXT)
    other["v14_opening_events"] = []
    LedgerClock.day = NEXT
    store.append_confirmed_signals(record, {"IM": end, "IC": other})
    final = state.anchors_from_record(state.StateStore(tmp_path).load_latest())["IM"]
    assert final["verified_core_put_qty_normalized"] == final["v14_short_put_qty_normalized"] == 1.5
    assert final["v14_core_put_entry_premium"] == 400.
    assert final["v14_short_put_entry_premium"] == 90.


def test_monthly_open_before_cap_does_not_move_momentum_close():
    day = date(2026, 12, 17)
    anchor = policy.default_extension("IM")
    anchor.update(post_core_contract="IM2612", post_core_put_contract="MO2703-P-7200",
                  post_momentum_put_contract="MO2703-P-6900", verified_momentum_put_qty_normalized=1.5,
                  verified_core_put_qty_normalized=2., verified_parent_puts=4,
                  v14_core_put_entry_premium=70., v14_core_put_profit3x_eligible=True)
    close = policy.apply_policy("IM", im_close(anchor, day), anchor, candidate=seller())
    bot._v14_schedule_ordinary_put("IM", close, anchor, None)
    plan = close["v14_ordinary_put_pending"]
    assert plan["seller_cap_before_monthly"] is True
    assert plan["legs"]["core"]["changed"] is True
    assert plan["legs"]["momentum"]["changed"] is False
    state.validate_ordinary_put_plan("IM", anchor, close, day)



@pytest.mark.parametrize("route", ["short_put", "recovery_future"])
def test_core_profit_can_schedule_during_seller_roll_wait_or_futures_recovery(route):
    if route == "short_put":
        anchor = confirmed_im_seller_anchor()
    else:
        anchor = policy.default_extension("IM")
        anchor.update(v14_route_state=route, v14_cycle_id="recovery",
                      v14_last_event_id="recovery-entry", v14_recovery_net_pnl=-.1)
    anchor.update(post_core_put_contract="MO2703-P-7200", verified_core_put_qty_normalized=1.5,
                  v14_core_put_entry_premium=100., v14_core_put_profit3x_eligible=True)
    close = im_close(anchor, core_put_current_contract="MO2703-P-7200",
                     v14_short_put_mark=20., v14_short_put_mark_day=DAY,
                     v14_short_put_mark_contract=anchor.get("v14_short_put_contract"),
                     v14_core_put_mark=300., v14_profit_plan_qty=2.,
                     v14_profit_plan_contract="MO2703-P-7000")
    target = policy.apply_policy("IM", close, anchor, candidate=None)
    assert target["v14_action"] == "CORE_PUT_PROFIT3X_REENTER"
    assert target["v14_profit_reentry_qty"] == (1.5 if route == "short_put" else 2.)
    if route == "short_put":
        assert target["v14_roll_pending"] is True


def repair_record(day, product, **changes):
    record = old_fixture._record()
    previous = bot._roll_backward_exchange_day(day - timedelta(days=1)).isoformat()
    record["verified_day"] = previous
    for symbol, anchor in record["products"].items():
        anchor["last_verified_day"] = previous
        if day >= date(2026, 12, 18):
            anchor["post_core_contract"] = symbol + "2703"
    record["products"][product].update(changes)
    record["digest"] = state._digest(record)
    return record


def complete_quantities(signal):
    # The pre-cutover test builder omits these producer fields.
    current, target = .5 * signal["momentum_current_weight"], .5 * signal["momentum_next_weight"]
    signal.update(momentum_units_current=current, momentum_units_target=target,
                  momentum_units_change=target - current)
    if signal["product"] == "IC":
        signal.update(put_current_total_qty=signal["put_current_core_qty"] + signal["put_current_momentum_qty"],
                      put_current_grid_qty=0, put_target_grid_qty=0)


def paired_signals(record, product, signal):
    other = "IM" if product == "IC" else "IC"
    anchors = state.anchors_from_record(record)
    pair = {product: signal, other: old_fixture._signal(other, anchors[other], signal["market_date"])}
    for symbol, value in pair.items():
        bot.v14_policy.attach_core_calibration(value)
        value.setdefault("v14_opening_events", [])
        token = bot._CALENDAR_POLICY_DAY.set(value["market_date"])
        try:
            sources = bot.require_signal_calendar(symbol, value)
        finally:
            bot._CALENDAR_POLICY_DAY.reset(token)
        if sources:
            value["calendar_source_evidence"] = {
                "policy_revision": bot.state_council_calendar.REVISION,
                "exchange_notice_verified": False, "sources": sources,
            }
    return pair


@pytest.mark.parametrize("momentum", [False, True])
def test_ic_three_x_uses_held_quantity_and_only_books_at_open(monkeypatch, momentum):
    monkeypatch.setattr(bot.fear_grid, "EFFECTIVE_SIGNAL_DATE", date(2100, 1, 1))
    record = repair_record(DAY, "IC", v14_route_state="short_put", v14_cycle_id="short",
                           v14_last_event_id="seller-open", v14_short_put_contract="510500P2612M06500",
                           v14_short_put_security_id="10011800", v14_short_put_qty_normalized=10.,
                           v14_short_put_expiry="2026-12-23", v14_short_put_entry_premium=.4,
                           v14_short_put_cost_basis="confirmed_dated_open",
                           v14_short_put_entry_price_day="2026-12-02")
    anchor = state.anchors_from_record(record)["IC"]
    close = old_fixture._signal("IC", anchor, DAY, momentum=momentum, extra=dict(
        put_target_core_qty=8, put_target_total_qty=11 if momentum else 8,
        core_put_target_delta=.125, total_put_target_delta=.25 if momentum else .125,
        v14_core_put_qty=8, v14_core_put_mark=1.3,
        v14_profit_plan_contract="510500P2612M07000", v14_profit_plan_security_id="10012100",
        v14_profit_plan_qty=8,
    ))
    assert close["v14_profit_old_qty"] == 14
    assert close["v14_profit_reentry_qty"] == 8
    assert bool(close["v14_ordinary_put_pending"]) is momentum
    pair = paired_signals(record, "IC", close)
    successor = state.derive_next_anchors(record, pair)["IC"]
    assert successor["v14_core_put_qty"] == successor["verified_core_put_qty"] == 14
    forged = deepcopy(pair)
    forged["IC"]["v14_profit_old_qty"] = 8.
    with pytest.raises(RuntimeError, match="3x plan|3倍兑现预选旧腿"):
        state.derive_next_anchors(record, forged)


@pytest.mark.parametrize("momentum", [False, True])
def test_im_three_x_target_tier_moves_only_with_confirmed_open(monkeypatch, momentum):
    import ic_im_put_execution_v1 as execution

    monkeypatch.setattr(bot.fear_grid, "EFFECTIVE_SIGNAL_DATE", date(2100, 1, 1))
    day = NEXT
    execution_day = date(2026, 12, 7)
    record = repair_record(day, "IM", **confirmed_im_seller_anchor())
    im = record["products"]["IM"]
    im.update(verified_parent_puts=2, verified_core_put_qty_normalized=1.,
              verified_put_qty_normalized=1., verified_total_put_qty_normalized=1.,
              post_core_put_equivalent_units=.5, post_put_equivalent_units=.5,
              v14_core_put_entry_premium=400., v14_core_put_profit3x_eligible=True)
    record["digest"] = state._digest(record)
    anchor = state.anchors_from_record(record)["IM"]
    close = old_fixture._signal("IM", anchor, day, momentum=momentum, extra=dict(
        v13_parent_puts_per_full_core=4, core_put_target_qty_normalized=2.,
        v14_core_put_mark=1200., v14_profit_plan_qty=2.,
        v14_profit_plan_contract="MO2612-P-7000",
    ))
    assert close["v14_profit_reentry_qty"] == 1.5
    if momentum:
        assert close["v14_ordinary_put_pending"]["parent_puts"] == 2
        for invalid in (0, 3, True, "2", None):
            forged = deepcopy(close)
            forged["v14_ordinary_put_pending"]["parent_puts"] = invalid
            with pytest.raises(RuntimeError, match="父档"):
                state.validate_ordinary_put_plan("IM", anchor, forged, day)
    else:
        assert close["v14_ordinary_put_pending"] is None
    held = state.derive_next_anchors(record, paired_signals(record, "IM", close))["IM"]
    assert held["verified_core_put_qty_normalized"] == 1.
    assert held["verified_parent_puts"] == 2
    if momentum:
        ordinary = held["v14_ordinary_put_pending"]
        held = policy.project_ordinary_open("IM", held, ordinary)
        assert held["verified_core_put_qty_normalized"] == 1.
        assert held["verified_parent_puts"] == 2
    plan = execution.profit_plan("IM", held, execution_day)
    prices = [{**row, "price_day": execution_day, "openprice": 90., "source": "controlled_open"}
              for row in plan["required_quotes"]]
    opened = execution.project_profit_open("IM", held,
        {"plan": plan, "status": "confirmed_open_research_price", "prices": prices}, execution_day)
    assert opened["verified_core_put_qty_normalized"] == 1.5
    assert opened["verified_parent_puts"] == 4


def test_ic_missing_settlement_freezes_only_core_and_blocks_a_forged_resize(monkeypatch):
    monkeypatch.setattr(bot.fear_grid, "EFFECTIVE_SIGNAL_DATE", date(2100, 1, 1))
    day = date(2026, 12, 23)
    next_quarter = bot.quarter_roll.next_quarter
    monkeypatch.setattr(bot.quarter_roll, "next_quarter", lambda product, listed, held, expiry:
                        next_quarter(product, [*listed, product + "2706"], held, expiry))
    record = repair_record(day, "IC", v14_route_state="short_put", v14_cycle_id="short",
                           v14_last_event_id="seller-open", v14_short_put_contract="510500P2612M06500",
                           v14_short_put_security_id="10011800", v14_short_put_qty_normalized=10.,
                           v14_short_put_expiry=day.isoformat(), v14_short_put_entry_premium=.4,
                           v14_short_put_cost_basis="confirmed_dated_open",
                           v14_short_put_entry_price_day="2026-12-02",
                           v14_core_put_contract="510500P2702M07500", verified_core_put_delta=.25,
                           post_put_contract="510500P2702M07400")
    record["products"]["IM"].update(post_put_contract="MO2703-P-7200", post_core_put_contract="MO2703-P-7200")
    # A post-cutover parent is a dated, complete pair, never an empty seed.
    previous = day - timedelta(days=1)
    record.update(sequence=1, updated_at="2026-12-22T18:00:00+08:00")
    monkeypatch.setattr(bot.fear_grid, "_validation_clock",
                        lambda: datetime(2026, 12, 23, 19, tzinfo=bot.BEIJING))
    for leg, held in record["products"].items():
        prior = old_fixture._signal(leg, state._decode_anchor(held), previous)
        prior.update(signal_complete=True, persistence_eligible=True, signal_generated_at="2026-12-22T17:00:00+08:00")
        complete_quantities(prior)
        bot.v14_policy.attach_core_calibration(prior)
        record["signals"][leg] = state._jsonable(prior)
    record["digest"] = state._digest(record)
    anchor = state.anchors_from_record(record)["IC"]
    close = old_fixture._signal("IC", anchor, day, momentum=True, extra=dict(
        put_target_core_qty=0, put_target_total_qty=3, core_put_target_delta=0.,
        total_put_target_delta=.125, v14_core_put_qty=0, v14_core_put_mark=1.3,
    ))
    close["v14_core_put_current_contract"] = anchor["v14_core_put_contract"]
    assert close["v14_settlement_pending"] is True
    assert close["put_target_core_qty"] == 14
    assert close["v14_ordinary_put_pending"]["legs"]["momentum"]["changed"] is True
    assert close["v14_ordinary_put_pending"]["legs"]["core"]["changed"] is False
    pair = paired_signals(record, "IC", close)
    for signal in pair.values():
        complete_quantities(signal)
    assert state.derive_next_anchors(record, pair)["IC"]["v14_core_put_qty"] == 14
    forged = deepcopy(pair)
    forged["IC"]["v14_core_put_entry_premium"] = 1.
    with pytest.raises(RuntimeError, match="结算待证"):
        state.derive_next_anchors(record, forged)


def test_seller_and_profit_roll_lock_separate_plans_and_require_both_prices(monkeypatch):
    from datetime import datetime
    import ic_im_put_execution_v1 as execution

    monkeypatch.setattr(bot.fear_grid, "EFFECTIVE_SIGNAL_DATE", date(2100, 1, 1))
    day = NEXT
    execution_day = date(2026, 12, 7)
    record = repair_record(day, "IM", **confirmed_im_seller_anchor())
    record["products"]["IM"].update(v14_core_put_entry_premium=400., v14_core_put_profit3x_eligible=True)
    record["digest"] = state._digest(record)
    anchor = state.anchors_from_record(record)["IM"]
    signal = im_close(anchor, day, core_put_current_contract="MO2612-P-7200",
                      v14_short_put_mark=20., v14_core_put_mark=1200.)
    replacement = {**seller(), "contract": "MO2702-P-6500", "expiry": date(2027, 2, 19)}
    mark_row = pd.DataFrame([dict(instrument=anchor["v14_short_put_contract"], lastprice=20.)])
    mark_row.attrs.update(source="controlled_close", source_date=day)
    monkeypatch.setitem(bot.LIVE_CONTINUATION_ANCHOR, "IM", anchor)
    monkeypatch.setattr(bot, "_v14_im_short_put_candidate", lambda *args, **kwargs: replacement)
    monkeypatch.setattr(bot, "_v14_option_mark", lambda *args: (1200., None))
    monkeypatch.setattr(bot, "select_im_put_for_reset", lambda *args: {"instrument": "MO2612-P-7000"})
    signal["put_reference_price"] = 7500.
    close = bot._apply_v14_live_policy("IM", signal, mo_quotes=mark_row)
    assert close["v14_action"] == "ROLL_SHORT_PUT"
    assert close["v14_short_put_open_pending"]["new_contract"] == "MO2702-P-6500"
    assert close["v14_profit_reentry_status"] == "scheduled_t_plus_1_open"
    assert close["v14_profit_old_qty"] == close["v14_profit_reentry_qty"] == 1.5
    full = old_fixture._signal("IM", anchor, day, candidate=replacement, extra=dict(
        momentum_120=.1, valuation_puts_per_full_core=1,
        v14_short_put_mark=20., v14_core_put_mark=1200.,
        v14_profit_plan_qty=2., v14_profit_plan_contract="MO2612-P-7000",
        v13_parent_puts_per_full_core=4, core_put_target_qty_normalized=2.,
    ))
    pair = paired_signals(record, "IM", full)
    for fields in ({"v14_profit_reentry_contract": "MO2612-P-6800"},
                   {"v14_core_put_mark": 1199.}, {"v14_core_put_mark": None}):
        modified = deepcopy(pair)
        modified["IM"].update(fields)
        with pytest.raises(RuntimeError, match="收盘预选|收盘价|未达到3倍"):
            state.derive_next_anchors(record, modified)
    held = state.derive_next_anchors(record, pair)["IM"]
    assert held["post_core_put_contract"] == "MO2612-P-7200"
    assert held["v14_profit_pending"] and held["v14_short_put_open_pending"]
    monkeypatch.setitem(bot.LIVE_CONTINUATION_ANCHOR, "IM", held)
    monkeypatch.setattr(bot, "_v14_committed_open_prices", lambda product, plan, day, *args:
                        [{**row, "price_day": day, "openprice": 80. if "action" in plan else 90.,
                          "source": "controlled_open"} for row in plan["required_quotes"]])
    clock = datetime(2026, 12, 7, 18, tzinfo=bot.BEIJING)
    events = bot._v14_project_committed_opens("IM", execution_day, clock, {})
    assert [event["kind"] for event in events] == ["short_put", "profit3x"]
    with pytest.raises(RuntimeError, match="profit3x plan is still due"):
        execution.require_due_openings("IM", held, {"v14_opening_events": events[:1]}, execution_day, False)
    opened = bot.LIVE_CONTINUATION_ANCHOR["IM"]
    assert opened["v14_short_put_entry_premium"] == 80.
    assert opened["v14_core_put_entry_premium"] == 90.
    assert opened["verified_parent_puts"] == 4
    assert not opened["v14_profit_pending"]

    pending = deepcopy(record)
    pending["verified_day"] = day.isoformat()
    pending["products"] = state._jsonable(state.derive_next_anchors(record, pair))
    pending["digest"] = state._digest(pending)
    end = old_fixture._signal("IM", opened, execution_day, extra=dict(
        momentum_120=.1, valuation_puts_per_full_core=1, v13_parent_puts_per_full_core=4,
        core_put_target_qty_normalized=2., v14_opening_events=events,
    ))
    pair = paired_signals(pending, "IM", end)
    assert state.derive_next_anchors(pending, pair)["IM"]["v14_core_put_entry_premium"] == 90.
    for fields in ({"v14_core_put_entry_premium": 999.}, {"v14_core_put_profit3x_eligible": False}):
        modified = deepcopy(pair)
        modified["IM"].update(fields)
        with pytest.raises(RuntimeError, match="核心Put成本"):
            state.derive_next_anchors(pending, modified)


def test_d_decimal_boundary_and_display_match_confirmed_state():
    volumes = pd.Series([10_800_000.21] + [8_000_000.16] * 155 + [6_400_000.13] * 3 + [10_000_000.2])
    raw = volumes / volumes.rolling(160).mean()
    raw.iloc[-1] = 1.2499999999999998
    fixed = bot._im_volume_confirmation_ratios(volumes, raw, 160, .85)
    assert fixed.iloc[-1] == 1.25
    for quantity, expected_side in ((10_000_000.199999, -1), (10_000_000.200001, 1)):
        volumes.iloc[-1] = quantity
        raw = volumes / volumes.rolling(160).mean()
        observed = bot._im_volume_confirmation_ratios(volumes, raw, 160, .85).iloc[-1]
        assert (observed - 1.25) * expected_side > 0.
    low_active = bot._im_volume_status_text(dict(market_date=DAY, momentum_volume_ratio=.84, momentum_volume_pass=True))
    high_closed = bot._im_volume_status_text(dict(market_date=DAY, momentum_volume_ratio=.90, momentum_volume_pass=False))
    assert "0.840，D 成交量门禁放行" in low_active
    assert "0.900，D 成交量门禁关闭" in high_closed
    intraday = bot._im_volume_status_text(dict(market_date=DAY, momentum_volume_placeholder=True,
                                               momentum_volume_pass=False))
    assert "未计入 D 确认天数" in intraday and "D 成交量门禁关闭" in intraday




@pytest.mark.parametrize("coexpiry,confirmed,quote_conflict", [
    (False, False, False), (False, True, False), (True, False, False),
    (True, True, False), (False, True, True),
])
def test_ic_late_settlement_uses_expired_seller_ledger_identity(monkeypatch, coexpiry, confirmed, quote_conflict):
    day = date(2026, 12, 24)
    expiry = date(2026, 12, 23)
    anchor = state._decode_anchor(old_fixture._record()["products"]["IC"])
    anchor.update(v14_route_state="short_put", v14_cycle_id="short", v14_last_event_id="expiry-pending",
                  v14_settlement_pending=True, v14_settlement_trigger_day=expiry,
                  v14_short_put_contract="510500P2612M06500", v14_short_put_security_id="10011800",
                  v14_short_put_expiry=expiry, v14_short_put_qty_normalized=8.,
                  v14_short_put_entry_premium=.4, v14_short_put_entry_price_day=DAY,
                  v14_short_put_cost_basis="confirmed_dated_open",
                  v14_core_put_contract="510500P2612M07500" if coexpiry else "510500P2702M07500")
    monkeypatch.setitem(bot.LIVE_CONTINUATION_ANCHOR, "IC", anchor)

    def unexpected(*args):
        pytest.fail(f"Expired seller must not be requested from today's quotes: {args}")

    monkeypatch.setattr(bot, "_v14_require_held_ic_short_identity", unexpected)
    monkeypatch.setattr(bot, "fetch_option_closes", unexpected)
    def core_overlay(*args):
        if quote_conflict:
            raise RuntimeError("独立长腿证券ID冲突")

    monkeypatch.setattr(bot, "_v14_ic_core_overlay", core_overlay)
    monkeypatch.setattr(bot, "_v14_option_mark", lambda *args: (.6, None))
    signal = dict(product="IC", market_date=day, next_trade_date=date(2026, 12, 25), close_confirmed=True,
                  put_target_core_qty=14, put_target_momentum_qty=0, core_put_target_delta=.25,
                  momentum_put_target_delta=0., v14_core_put_contract=anchor["v14_core_put_contract"],
                  v14_core_put_security_id=anchor["v14_core_put_security_id"])
    if confirmed:
        signal.update(v14_model_settlement_confirmed=True, v14_model_settlement_outcome="assigned",
                      v14_recovery_net_pnl_mark=-.1)
    result = bot._apply_v14_live_policy("IC", signal)
    if coexpiry:
        assert result["v14_action"] == "HOLD_FAIL_CLOSED"
        assert "已持保护Put到期" in result["v14_action_reason"]
    elif quote_conflict:
        assert result["v14_action"] == "HOLD_FAIL_CLOSED"
        assert result["v14_held_put_identity_status"] == "unverified"
        assert result["v14_settlement_pending"] is True
    elif confirmed:
        assert result["v14_action"] == "SHORT_PUT_ASSIGNED"
        assert result["v14_route_state"] == "assigned_etf"
        assert result["put_target_core_qty"] == 14
        assert result["v14_lifecycle_evidence_status"] == "model_settlement_reference_confirmed"
    else:
        assert result["v14_action"] == "PUBLISH_SHORT_PUT_EXPIRY_BRANCHES"
        assert result["put_target_core_qty"] == 14


def test_ic_monthly_preview_defers_core_three_x_to_monthly_close():
    day = date(2026, 12, 17)
    anchor = state._decode_anchor(old_fixture._record()["products"]["IC"])
    signal = dict(product="IC", market_date=day, next_trade_date=date(2026, 12, 18), close_confirmed=True,
                  option_monthly_reset_due=False, option_monthly_reset_preview=True,
                  put_target_core_qty=14, v14_core_put_qty=14, v14_core_put_mark=1.3,
                  v14_core_put_contract=anchor["v14_core_put_contract"],
                  v14_core_put_security_id=anchor["v14_core_put_security_id"],
                  v14_profit_plan_contract="510500P2702M07000",
                  v14_profit_plan_security_id="10012100", v14_profit_plan_qty=8)
    result = policy.apply_policy("IC", signal, anchor, candidate=None)
    assert result["v14_profit_pending"] is False


@pytest.mark.parametrize("day", [date(2026, 12, 4), date(2026, 12, 18)])
def test_im_zero_monthly_target_clears_previous_core_cost_basis_at_execution(day):
    anchor = confirmed_im_seller_anchor()
    anchor.update(v14_core_put_profit3x_eligible=True, v14_core_put_entry_premium=400.)
    close = policy.apply_policy("IM", im_close(anchor, day, option_monthly_reset_due=True,
        core_put_target_qty_normalized=0., v13_parent_puts_per_full_core=0, v14_short_put_mark=70.,
        v14_short_put_mark_day=day, v14_short_put_mark_contract=anchor["v14_short_put_contract"]),
        anchor, candidate=None)
    assert close["core_put_target_qty_normalized"] == 0.
    if day < date(2026, 12, 18):
        assert close["v14_core_put_entry_premium"] is None
        assert close["v14_core_put_profit3x_eligible"] is False
    else:
        assert close["v14_core_put_entry_premium"] == 400.
        assert close["v14_core_put_profit3x_eligible"] is True



def test_im_monthly_preview_allows_short_roll_without_locking_three_x():
    day = date(2026, 12, 17)
    anchor = confirmed_im_seller_anchor()
    anchor.update(post_core_put_contract="MO2703-P-7200", verified_core_put_qty_normalized=1.5,
                  v14_core_put_profit3x_eligible=True, v14_core_put_entry_premium=400.)
    replacement = {**seller(), "contract": "MO2702-P-6500", "expiry": date(2027, 2, 19)}
    result = policy.apply_policy("IM", im_close(anchor, day, option_monthly_reset_preview=False,
        put_monthly_reset_preview=True, v14_short_put_mark=20., v14_short_put_mark_day=day,
        v14_short_put_mark_contract=anchor["v14_short_put_contract"], v14_core_put_mark=1200.,
        v14_profit_plan_contract="MO2703-P-7000", v14_profit_plan_qty=2.),
        anchor, candidate=None, roll_candidate=replacement)
    assert result["v14_action"] == "ROLL_SHORT_PUT"
    assert result["v14_short_put_open_pending"]["execution_day"] == date(2026, 12, 18)
    assert result["v14_profit_pending"] is False




def test_monthly_put_seller_transition(monkeypatch, tmp_path):
    """A controlled two-session seller entry with a new monthly long strike."""
    import ic_im_put_execution_v1 as execution

    day, next_day = date(2026, 12, 18), date(2026, 12, 21)

    class Clock(datetime):
        session = day

        @classmethod
        def now(cls, tz=None):
            now = datetime.combine(cls.session, time(18), tzinfo=bot.BEIJING)
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(state, "datetime", Clock)
    monkeypatch.setattr(bot.fear_grid, "EFFECTIVE_SIGNAL_DATE", date(2100, 1, 1))
    monkeypatch.setattr(bot, "_OFFICIAL_EXCHANGE_CALENDAR_YEARS", frozenset({2026, 2027}))
    roll_state = bot.quarter_roll.roll_state

    def listing(product, held, listed, *args):
        # Advance the older fixture's two quarterly futures by one quarter.
        if listed == [product + "2612", product + "2703"]:
            listed = [product + "2703", product + "2706"]
        return roll_state(product, held, listed, *args)

    monkeypatch.setattr(bot.quarter_roll, "roll_state", listing)
    before = old_fixture._record()
    previous = "2026-12-17"
    before["verified_day"] = previous
    for product, anchor in before["products"].items():
        anchor.update(last_verified_day=previous, post_core_contract=product + "2703")
    before["products"]["IM"].update(
        post_put_contract="MO2703-P-7100", post_core_put_contract="MO2703-P-7100",
        verified_parent_puts=4, verified_core_put_qty_normalized=2.,
        verified_put_qty_normalized=2., verified_total_put_qty_normalized=2.,
        post_core_put_equivalent_units=1., post_put_equivalent_units=1.)
    before["digest"] = state._digest(before)
    store = state.StateStore(tmp_path)
    store._atomic_write(store.latest_path, before)
    store._atomic_write(store.journal_dir / f"000000-{previous}.json", before)
    anchors = state.anchors_from_record(store.load_latest())
    signals = {}
    for product, anchor in anchors.items():
        extra = dict(option_monthly_reset_due=True, option_monthly_reset_execution_date=day,
                     put_monthly_reset_execution_date=day)
        if product == "IM":
            extra.update(momentum_120=.1, valuation_puts_per_full_core=1,
                         core_put_action="RESIZE_OR_ROLL", core_put_target_contract="MO2703-P-7200",
                         put_target_contract="MO2703-P-7200")
        signal = old_fixture._signal(product, anchor, day, candidate=seller() if product == "IM" else None, extra=extra)
        signal.update(v14_opening_events=[], monthly_put_plan=execution.monthly_plan(product, anchor, signal))
        bot.v14_policy.attach_core_calibration(signal)
        signals[product] = signal
    record = store.append_confirmed_signals(before, signals)
    held = state.anchors_from_record(state.StateStore(tmp_path).load_latest())
    assert held["IM"]["verified_core_put_qty_normalized"] == 2.
    assert held["IM"]["post_core_put_contract"] == "MO2703-P-7100"
    assert not held["IM"]["v14_ordinary_put_pending"]
    plan = held["IM"]["v14_short_put_open_pending"]
    assert plan["monthly_cap_open_qty"] == 1.5
    assert {r["contract"] for r in plan["required_quotes"]} == {"MO2703-P-7100", "IM2703", "MO2701-P-6500"}
    short = dict(kind="short_put", plan=plan, status="confirmed_open_research_price",
                 prices=[dict(**r, price_day=next_day, openprice=90., source="中金所官方")
                         for r in plan["required_quotes"]])
    with pytest.raises(RuntimeError):
        execution.project_short_open("IM", held["IM"], dict(short, prices=short["prices"][:-1]), next_day)
    for patch in (dict(openprice=True), dict(source=1)):
        bad = deepcopy(short)
        bad["prices"][-1].update(patch)
        with pytest.raises(RuntimeError):
            execution.project_short_open("IM", held["IM"], bad, next_day)
    held["IM"] = execution.project_short_open("IM", held["IM"], short, next_day)
    assert held["IM"]["verified_core_put_qty_normalized"] == 1.5
    assert held["IM"]["post_core_put_contract"] == "MO2703-P-7100"
    assert held["IM"]["v14_core_put_entry_premium"] == 400.
    Clock.session = next_day
    for product, anchor in held.items():
        plan = anchor["monthly_put_pending"]["plan"]
        event = dict(phase="close", plan=plan, prices=[
            dict(contract=c, security_id=i, day=str(next_day), source="上交所行情接口" if product == "IC" else "中金所官方日行情", close=.3 if product == "IC" else 300.)
            for c, i in execution.monthly_symbols(plan)])
        opened = execution.project_monthly(product, anchor, event, next_day)
        signal = old_fixture._signal(product, opened, next_day)
        complete_quantities(signal)
        if product == "IC":
            signal["v14_core_put_current_contract"] = opened["v14_core_put_contract"]
        monkeypatch.setattr(bot.fear_grid, "_validation_clock", lambda: Clock.now(bot.BEIJING))
        signal.update(signal_generated_at="2026-12-21T17:30:00+08:00",
                      signal_complete=True, persistence_eligible=True, v14_opening_events=[short] if product == "IM" else [], monthly_put_close_event=event,
                      v14_core_put_mark=execution.monthly_core_mark(event) if plan["new"]["core"]["qty"] else None)
        bot.v14_policy.attach_core_calibration(signal)
        signals[product] = signal
    for key, val in (("v14_route_state", "cash_wait"), ("v14_core_put_qty", 50), ("verified_total_put_delta", .9)):
        bad = deepcopy(record)
        bad["products"]["IC"]["monthly_put_pending"]["positions"][key] = val
        bad["digest"] = state._digest(bad)
        with pytest.raises(RuntimeError, match="冻结仓位"):
            state.anchors_from_record(bad)
    for key, val in (("v14_core_put_mark", 1000.), ("v14_core_put_profit3x_eligible", False)):
        bad = deepcopy(signals)
        bad["IM"][key] = val
        with pytest.raises(RuntimeError, match="月度Put"):
            state.derive_next_anchors(record, bad)
    stored = store.append_confirmed_signals(record, signals)
    for attack in ("missing", "different", "wrong_cost", "wrong_price"):
        invalid = deepcopy(stored)
        saved = invalid["signals"]["IM"]
        if attack == "missing":
            del saved["monthly_put_close_event"]
        elif attack == "different":
            saved["monthly_put_close_event"]["plan"]["old"]["core"]["qty"] = 900
        elif attack == "wrong_cost":
            invalid["products"]["IM"]["v14_core_put_entry_premium"] = 505
        else:
            for row in saved["monthly_put_close_event"]["prices"]:
                row["close"] = 505
        invalid["digest"] = state._digest(invalid)
        with pytest.raises(RuntimeError):
            state._validate_monthly_successor(record, invalid)
    final = state.anchors_from_record(state.StateStore(tmp_path).load_latest())
    assert final["IM"]["verified_core_put_qty_normalized"] == 1.5
    assert final["IM"]["post_core_put_contract"] == "MO2703-P-7200"
    assert final["IM"]["v14_core_put_entry_premium"] == 300.
    assert final["IC"]["v14_core_put_entry_premium"] == .4  # unchanged contract, no cost reset
    assert not any(row.get("monthly_put_pending") for row in final.values())


@pytest.mark.parametrize("product", ["IM", "IC"])
def test_continuous_core_basis_dated_open_and_restore(product):
    """Controlled fills never replace the official opening clock or a real ledger."""
    day = date(2026, 12, 22)
    previous = date(2026, 12, 21)
    ic = product == "IC"
    held = "510500P2703M06250" if ic else "MO2703-P-6200"
    security = "10012284" if ic else None
    anchor = policy.default_extension(product)
    anchor.update(v14_core_put_entry_premium=10., v14_core_put_profit3x_eligible=True,
                  post_core_put_contract=held, verified_core_put_qty_normalized=1.,
                  verified_momentum_put_qty_normalized=0., verified_parent_puts=2)
    if ic:
        anchor.update(verified_core_put_qty=1, verified_momentum_put_qty=0,
                      v14_core_put_contract=held, v14_core_put_security_id=security,
                      v14_core_put_qty=1)
    core = dict(old_qty=1., new_qty=2., old_contract=held, new_contract=held,
                old_security_id=security, new_security_id=security, changed=True)
    mom = dict(old_qty=0., new_qty=0., old_contract=None, new_contract=None,
               old_security_id=None, new_security_id=None, changed=False)
    plan = dict(product=product, signal_day=previous, execution_day=day, legs=dict(core=core, momentum=mom),
                parent_puts=4, core_delta=.25, momentum_delta=0., core_driver="test", momentum_driver="test")
    anchor["v14_ordinary_put_pending"] = plan
    prices = [dict(contract=held, security_id=security, price_day=day, source="Sina:dated_open" if ic else "中金所官方", openprice=30.)]
    result = policy.project_ordinary_open(product, anchor, plan, prices)
    assert result["v14_core_put_entry_premium"] == 20.
    assert anchor["v14_core_put_entry_premium"] == 10.
    signal = dict(v14_ordinary_put_open_status="confirmed_open_research_price",
                  v14_ordinary_put_open_plan=plan, v14_ordinary_put_open_prices=prices)
    state._validate_core_basis_successor(product, anchor, result, signal, day)
    with pytest.raises(RuntimeError, match="加权成本"):
        state._validate_core_basis_successor(product, anchor, dict(result, v14_core_put_entry_premium=30.), signal, day)
    for bad in (dict(price_day=previous), dict(openprice=True), dict(source="")):
        with pytest.raises(RuntimeError):
            policy.project_ordinary_open(product, anchor, plan, [dict(prices[0], **bad)])
    plan["legs"]["core"] = dict(core, old_qty=2., new_qty=1.)
    plan["parent_puts"] = 2
    reduced = policy.project_ordinary_open(product, result, plan, prices)
    assert reduced["v14_core_put_entry_premium"] == 20.
    plan["legs"]["core"] = dict(core, new_qty=0., new_contract=None, new_security_id=None)
    plan["parent_puts"] = 0
    empty = policy.project_ordinary_open(product, reduced, plan, prices)
    assert empty["v14_core_put_entry_premium"] is None and not empty["v14_core_put_profit3x_eligible"]
    plan["legs"]["core"] = dict(core, old_qty=0., old_contract=None, old_security_id=None)
    plan["parent_puts"] = 4
    assert policy.project_ordinary_open(product, empty, plan, prices)["v14_core_put_entry_premium"] == 30.


def test_continuous_core_basis_mark_and_identity():
    import ic_im_put_execution_v1 as execution
    day = date(2026, 12, 21)
    old = dict(qty=2., contract="510500P2703M06250", security_id="10012284")
    anchor = dict(v14_core_put_entry_premium=.1, v14_core_put_profit3x_eligible=True)
    assert execution.core_basis(anchor, old, old, .3) == .1
    assert execution.core_basis(anchor, old, dict(old, qty=4.), .3) == .2
    assert execution.core_basis(anchor, old, dict(old, qty=1.), .3) == .1
    assert execution.core_basis(anchor, old, dict(old, security_id="10012285"), .3) == .3
    assert policy.profit_threshold_met(day, .3, .1)
    assert not policy.profit_threshold_met(day, .2999, .1)
    with pytest.raises(RuntimeError):
        execution.core_basis({}, old, old, .3)
