"""FIX12 regression probes; controlled transition quotes are fixture data."""
from copy import deepcopy
from datetime import date, timedelta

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

