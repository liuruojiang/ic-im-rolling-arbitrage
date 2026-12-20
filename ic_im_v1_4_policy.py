"""Pure policy/state contract for the IC/IM v1.4 research signal.

This module contains no network or filesystem access. The live producer supplies
validated candidates when the policy can consume them, plus required held-leg
marks. The durable ledger independently checks complete confirmed signals.
"""
from __future__ import annotations

import math
from copy import deepcopy
from datetime import date
from typing import Any

import ic_im_put_execution_v1 as put_execution


BUILD_ID = "v1.4-20261203-r1-im-volume-seller-hedge-tight-grid-fix12"
RULE_REVISION = "ic_im_v1_4_im_volume_d_seller_hedge_tight_grid_20261203_v1"
FIX12_EFFECTIVE_SIGNAL_DATE = date(2026, 12, 3)
IM_PROFIT_REENTRY_PARENT = "v14_profit_reentry_parent_puts"
IM_VOLUME_D_REVISION = "im_volume_ma160_085_exit2_entry5_fast125_20261203_v1"
FIX11_BUILD_ID = "v1.4-20261008-r1-ic-csi500-abs40-fix11"
FIX11_RULE_REVISION = "ic_im_v1_4_ic_csi500_ma105_w16_abs40_static_20261008_v1"
FIX10_BUILD_ID = "v1.4-20261008-r1-fear-grid25-50-fix10"
FIX10_RULE_REVISION = "ic_im_v1_4_fear_grid25_50_20261008_v1"
FIX9_BUILD_ID = "v1.4-20260929-r1-ordinaryput-open-ic-seller-mom120-fix9"
FIX9_RULE_REVISION = "ic_im_v1_4_ordinaryput_open_ic_seller_mom120_20260929_v1"
FIX8_BUILD_ID = "v1.4-20260929-r1-ordinaryput-open-fix8"
FIX8_RULE_REVISION = "ic_im_v1_4_ordinary_put_t1_open_20260929_v1"
FIX7_BUILD_ID = "v1.4-20260928-r1-coreput3x-open-fix7-nocall-repeatroll-iciv30-qdelta05"
FIX7_RULE_REVISION = "ic_im_v1_4_coreput3x_t1_open_20260928_v1"
EFFECTIVE_SIGNAL_DATE = date(2026, 9, 18)
# The r1 ledger is append-only. Each producer/rule change is forward-only;
# September 25 and earlier signals retain their original producer identity.
BUILD_EFFECTIVE_SIGNAL_DATE = date(2026, 9, 29)
FEAR_GRID_EFFECTIVE_SIGNAL_DATE = date(2026, 10, 8)
IC_CSI500_EFFECTIVE_SIGNAL_DATE = date(2026, 10, 8)
IC_SELLER_MOM120_EFFECTIVE_SIGNAL_DATE = BUILD_EFFECTIVE_SIGNAL_DATE
ORDINARY_PUT_OPEN_EFFECTIVE_SIGNAL_DATE = BUILD_EFFECTIVE_SIGNAL_DATE
PROFIT_OPEN_EFFECTIVE_SIGNAL_DATE = date(2026, 9, 28)
FIX6_BUILD_EFFECTIVE_SIGNAL_DATE = date(2026, 9, 26)
FIX6_BUILD_ID = "v1.4-20260926-r1-coreput3x-fixedshort95-fix6-nocall-repeatroll-iciv30-qdelta05"
FIX6_RULE_REVISION = "ic_im_v1_4_no_im_call_repeat_short_put_roll_20260926_v1"
REPEAT_ROLL_EFFECTIVE_SIGNAL_DATE = FIX6_BUILD_EFFECTIVE_SIGNAL_DATE
NO_CALL_EFFECTIVE_SIGNAL_DATE = FIX6_BUILD_EFFECTIVE_SIGNAL_DATE
FIX4_BUILD_EFFECTIVE_SIGNAL_DATE = date(2026, 9, 24)
FIX4_BUILD_ID = "v1.4-20260924-r1-coreput3x-fixedshort95-fix4-integrated-iciv30-qdelta05"
FIX4_RULE_REVISION = "ic_im_v1_4_iciv30_qdelta05_20260918_v1"
FIX3_BUILD_ID = "v1.4-20260918-r1-coreput3x-fixedshort95-fix3-iciv30-qdelta05"
FIX3_RULE_REVISION = FIX4_RULE_REVISION
PREVIOUS_BUILD_ID = "v1.4-20260917-r1-coreput3x-fixedshort95-fix2"
PREVIOUS_RULE_REVISION = "ic_im_v1_4_coreput3x_fixed_short95_20260917_v1"
PROFIT_MULTIPLE = 3.0
VALID_STATES = {
    "future",
    "short_put",
    "assigned_etf",
    "cash_wait",
    "recovery_future",
}


def identity_for_signal_day(value: date | str) -> tuple[str, str]:
    """Return the producer identity that was in force on the signal date."""
    day = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    if day < EFFECTIVE_SIGNAL_DATE:
        return PREVIOUS_BUILD_ID, PREVIOUS_RULE_REVISION
    if day < FIX4_BUILD_EFFECTIVE_SIGNAL_DATE:
        return FIX3_BUILD_ID, FIX3_RULE_REVISION
    if day < PROFIT_OPEN_EFFECTIVE_SIGNAL_DATE:
        if day >= FIX6_BUILD_EFFECTIVE_SIGNAL_DATE:
            return FIX6_BUILD_ID, FIX6_RULE_REVISION
        return FIX4_BUILD_ID, FIX4_RULE_REVISION
    if day < BUILD_EFFECTIVE_SIGNAL_DATE:
        return FIX7_BUILD_ID, FIX7_RULE_REVISION
    if day < FEAR_GRID_EFFECTIVE_SIGNAL_DATE:
        return FIX9_BUILD_ID, FIX9_RULE_REVISION
    if day < IC_CSI500_EFFECTIVE_SIGNAL_DATE:
        return FIX10_BUILD_ID, FIX10_RULE_REVISION
    if day < FIX12_EFFECTIVE_SIGNAL_DATE:
        return FIX11_BUILD_ID, FIX11_RULE_REVISION
    return BUILD_ID, RULE_REVISION

def fix12_active(value: date | str | None) -> bool:
    return value is not None and put_execution.as_day(value) >= FIX12_EFFECTIVE_SIGNAL_DATE


def confirmed_model_settlement_outcome(signal: dict[str, Any]) -> str | None:
    outcome = signal.get("v14_model_settlement_outcome", signal.get("v14_settlement_outcome"))
    confirmed = signal.get("v14_model_settlement_confirmed", signal.get("v14_settlement_confirmed"))
    if confirmed and outcome in ("expired_worthless", "assigned"):
        return outcome
    return None


def retain_ic_core_pending_settlement(product: str, day: date | str, state: dict[str, Any]) -> bool:
    return (product == "IC" and fix12_active(day)
            and state.get("v14_route_state") == "short_put"
            and bool(state.get("v14_settlement_pending")))


def core_protection_allowed(product: str, day: date | str, state: dict[str, Any]) -> bool:
    route = state.get("v14_route_state", "future")
    if route == "future":
        return True
    if not fix12_active(day):
        return False
    if route == "short_put":
        return not state.get("v14_settlement_pending") or retain_ic_core_pending_settlement(product, day, state)
    return route == "recovery_future" or (product == "IC" and route == "assigned_etf")


def im_core_protection_target(day: date | str, parent_qty: int, state: dict[str, Any]) -> float:
    if not core_protection_allowed("IM", day, state):
        return 0.
    ordinary = .5 * parent_qty
    if state.get("v14_route_state") == "short_put":
        return min(ordinary, float(state["v14_short_put_qty_normalized"]))
    return ordinary


def im_seller_open_needs_cap_resize(signal: dict[str, Any], held_quantity: float) -> bool:
    short_plan = signal.get("v14_short_put_open_pending")
    return (fix12_active(signal.get("market_date")) and short_plan is not None
            and held_quantity > float(short_plan["new_qty"]))


def im_ordinary_plan_parent(anchor: dict[str, Any], signal: dict[str, Any],
                            profit_core: tuple[Any, Any, float] | None) -> int:
    if profit_core is None:
        return int(signal["v13_parent_puts_per_full_core"])
    if not fix12_active(signal.get("market_date")):
        return int(2 * profit_core[2])
    if signal.get("v14_action") == "EXECUTE_CORE_PUT_PROFIT3X_REENTER":
        return int(signal["v13_parent_puts_per_full_core"])
    return int(anchor["verified_parent_puts"])


def profit_threshold_met(day, mark, entry):
    multiple = PROFIT_MULTIPLE * float(entry)
    return float(mark) >= multiple or (
        put_execution.as_day(day) >= put_execution.WEIGHTED_CORE_FROM
        and math.isclose(float(mark), multiple, rel_tol=1e-14))


def preserve_im_cap_basis(anchor: dict[str, Any], signal: dict[str, Any], core: dict[str, Any]) -> bool:
    """An unchanged ordinary selection keeps its entry price when only the cap moves."""
    return (
        fix12_active(signal.get("market_date"))
        and "short_put" in (anchor.get("v14_route_state"), signal.get("v14_route_state"))
        and anchor.get("verified_parent_puts") == signal.get("v13_parent_puts_per_full_core")
        and core["old_contract"] == core["new_contract"]
        and min(core["old_qty"], core["new_qty"]) > 0
        and not math.isclose(core["old_qty"], core["new_qty"], abs_tol=1e-12)
        and (put_execution.as_day(signal["market_date"]) < put_execution.WEIGHTED_CORE_FROM
             or core["new_qty"] < core["old_qty"])
        and bool(anchor.get("v14_core_put_profit3x_eligible"))
    )


PRODUCT_RULES = {
    "IC": {
        "iv_threshold": 0.30,
        "premium_decay": 0.50,
        "quantity": "q_delta05",
        "seller_mom120": True,
    },
    "IM": {
        "iv_threshold": 0.35,
        "premium_decay": 0.60,
        "quantity": "q3_delta05",
        "seller_mom120": True,
    },
}


def default_extension(product: str) -> dict[str, Any]:
    if product not in PRODUCT_RULES:
        raise ValueError(f"unsupported product: {product}")
    return {
        "v14_route_state": "future",
        "v14_cycle_id": None,
        "v14_short_put_contract": None,
        "v14_short_put_security_id": None,
        "v14_short_put_qty_normalized": 0.0,
        "v14_short_put_entry_premium": None,
        "v14_short_put_open_pending": None,
        "v14_short_put_entry_price_day": None,
        "v14_short_put_cost_basis": None,
        "v14_short_put_expiry": None,
        "v14_settlement_pending": False,
        "v14_settlement_trigger_day": None,
        "v14_early_roll_used": False,
        "v14_roll_pending": False,
        "v14_roll_trigger_day": None,
        "v14_roll_wait_reason": None,
        "v14_recovery_net_pnl": 0.0,
        "v14_core_put_entry_premium": None,
        "v14_core_put_contract": None,
        "v14_core_put_security_id": None,
        "v14_core_put_qty": 0.0,
        "v14_core_put_profit3x_eligible": False,
        "v14_profit_pending": False,
        "v14_profit_trigger_day": None,
        "v14_profit_execution_day": None,
        "v14_profit_old_contract": None,
        "v14_profit_old_security_id": None,
        "v14_profit_old_qty": 0.0,
        "v14_profit_reentry_contract": None,
        "v14_profit_reentry_security_id": None,
        "v14_profit_reentry_qty": 0.0,
        "v14_ordinary_put_pending": None,
        "v14_last_event_id": None,
    }


def migrated_extension(product: str) -> dict[str, Any]:
    """Existing v1.3 Put lacks a reconstructible entry premium.

    It becomes 3x-eligible only after the next ordinary monthly reset records a
    fresh price.  This prevents the migration date mark from masquerading as
    the historical cost basis.
    """
    return default_extension(product)


def validate_extension(product: str, state: dict[str, Any]) -> None:
    if product not in PRODUCT_RULES:
        raise RuntimeError("v1.4 product is invalid")
    route = state.get("v14_route_state")
    if route not in VALID_STATES:
        raise RuntimeError(f"{product} v1.4 route state is invalid")
    qty = float(state.get("v14_short_put_qty_normalized", math.nan))
    if not math.isfinite(qty) or qty < 0:
        raise RuntimeError(f"{product} v1.4 short-Put quantity is invalid")
    contract = state.get("v14_short_put_contract")
    premium = state.get("v14_short_put_entry_premium")
    short_open = state.get("v14_short_put_open_pending")
    cost_basis = state.get("v14_short_put_cost_basis")
    if cost_basis not in {None, "pending_dated_open", "confirmed_dated_open"}:
        raise RuntimeError(f"{product} short-Put cost basis is unknown")
    if cost_basis == "confirmed_dated_open":
        if route != "short_put" or short_open is not None or state.get("v14_short_put_entry_price_day") is None:
            raise RuntimeError(f"{product} confirmed short-Put cost lacks its held leg or price day")
        put_execution.as_day(state["v14_short_put_entry_price_day"])
    if route == "short_put":
        pending_basis = short_open is not None and premium is None
        if not contract or qty <= 0 or (not pending_basis and (premium is None or not math.isfinite(float(premium)) or float(premium) <= 0)):
            raise RuntimeError(f"{product} active short-Put state is incomplete")
        if product == "IC" and not state.get("v14_short_put_security_id"):
            raise RuntimeError("IC active short-Put state lacks security id")
    elif contract not in (None, "") or qty != 0.0:
        raise RuntimeError(f"{product} inactive short-Put state retains a position")
    if short_open is not None:
        if (not isinstance(short_open, dict) or route != "short_put"
                or short_open.get("product") != product or short_open.get("new_contract") != contract
                or short_open.get("execution_revision") != put_execution.REVISION
                or short_open.get("action") not in {"ENTER_SHORT_PUT", "ROLL_SHORT_PUT"}
                or not math.isclose(float(short_open.get("new_qty", math.nan)), qty, rel_tol=0, abs_tol=1e-12)
                or not isinstance(short_open.get("previous_anchor"), dict)
                or not short_open.get("required_quotes")
                or put_execution.as_day(short_open["execution_day"]) <= put_execution.as_day(short_open["signal_day"])):
            raise RuntimeError(f"{product} short-Put opening plan is invalid")
        if (premium is not None or state.get("v14_short_put_entry_price_day") is not None
                or state.get("v14_short_put_cost_basis") != "pending_dated_open"):
            raise RuntimeError(f"{product} short-Put candidate quote cannot be an executed cost")
        previous = short_open["previous_anchor"]
        if previous.get("v14_short_put_open_pending") is not None:
            raise RuntimeError("Short-Put opening plans cannot contain another pending plan")
        validate_extension(product, previous)
        expected_route = "future" if short_open["action"] == "ENTER_SHORT_PUT" else "short_put"
        if previous.get("v14_route_state") != expected_route:
            raise RuntimeError("Short-Put pending plan has the wrong previous route")
        reference_price = float(short_open.get("signal_premium", math.nan))
        if not math.isfinite(reference_price) or reference_price <= 0:
            raise RuntimeError("Short-Put pending plan lacks a positive decision quote")
        known_close_core = state.get("core_eod_contract")
        if known_close_core is not None and short_open.get("core_eod_contract") != known_close_core:
            raise RuntimeError("Short-Put opening plan differs from the known close future")
        expected = put_execution.short_plan(product,
            dict(market_date=short_open["signal_day"], next_trade_date=short_open["execution_day"],
                 option_monthly_reset_due="monthly_cap_open_qty" in short_open,
                 core_eod_contract=known_close_core or short_open.get("core_eod_contract")),
            previous, {**state, "v14_short_put_entry_premium": reference_price}, short_open["action"])
        if (not put_execution.same_plan(expected["required_quotes"], short_open["required_quotes"])
                or expected.get("monthly_cap_open_qty") != short_open.get("monthly_cap_open_qty")):
            raise RuntimeError("Short-Put pending plan omitted or changed a synchronized opening leg")
    if bool(state.get("v14_roll_pending")):
        if route != "short_put" or not state.get("v14_roll_trigger_day"):
            raise RuntimeError(f"{product} pending roll lacks a persistent trigger")
    if bool(state.get("v14_settlement_pending")):
        if route != "short_put" or not state.get("v14_settlement_trigger_day"):
            raise RuntimeError(f"{product} pending settlement lacks a persistent trigger")
    if route == "short_put" and product == "IM" and not math.isclose(qty, 1.5, abs_tol=1e-12):
        raise RuntimeError("IM active short-Put quantity must equal q3 delta05 (1.5)")
    if bool(state.get("v14_profit_pending")) and not state.get("v14_profit_trigger_day"):
        raise RuntimeError(f"{product} profit pending lacks a trigger day")
    plan = state.get("v14_ordinary_put_pending")
    if plan is not None:
        if not isinstance(plan, dict) or plan.get("product") != product or not isinstance(plan.get("legs"), dict):
            raise RuntimeError(f"{product} ordinary Put plan is malformed")
        trigger = date.fromisoformat(str(plan.get("signal_day"))[:10])
        execution = date.fromisoformat(str(plan.get("execution_day"))[:10])
        if trigger < ORDINARY_PUT_OPEN_EFFECTIVE_SIGNAL_DATE or execution <= trigger:
            raise RuntimeError(f"{product} ordinary Put plan date is invalid")
        if state.get("v14_profit_pending") and not core_protection_allowed(product, trigger, state):
            raise RuntimeError(f"{product} ordinary Put plan conflicts with 3x plan on an unprotected route")
        for name in ("core", "momentum"):
            leg = plan["legs"].get(name)
            if not isinstance(leg, dict):
                raise RuntimeError(f"{product} ordinary {name} Put leg is missing")
            expected_change = (leg.get("old_contract") != leg.get("new_contract") or
                               not math.isclose(float(leg.get("old_qty", math.nan)),
                                                float(leg.get("new_qty", math.nan)), abs_tol=1e-12))
            if type(leg.get("changed")) is not bool or leg["changed"] != expected_change:
                raise RuntimeError(f"{product} ordinary {name} Put change flag is invalid")
            for prefix in ("old", "new"):
                qty = float(leg.get(f"{prefix}_qty", math.nan))
                if not math.isfinite(qty) or qty < 0 or (qty > 0 and not leg.get(f"{prefix}_contract")):
                    raise RuntimeError(f"{product} ordinary {name} Put {prefix} identity is invalid")
                if product == "IC" and qty > 0 and not leg.get(f"{prefix}_security_id"):
                    raise RuntimeError("IC ordinary Put plan lacks security id")
            if not fix12_active(trigger) and route != "future" and name == "core" and (
                float(leg["old_qty"]) != 0.0 or float(leg["new_qty"]) != 0.0
                or any(leg.get(f"{side}_{field}") not in (None, "")
                       for side in ("old", "new") for field in ("contract", "security_id"))
            ):
                raise RuntimeError(f"{product} non-future ordinary plan may only change momentum Put")
        if not core_protection_allowed(product, trigger, state) and product == "IC" and float(plan.get("core_delta", 0.0)) != 0.0:
            raise RuntimeError("IC non-future ordinary plan must not retain core protection Delta")
        if bool(state.get("v14_profit_pending")):
            core = plan["legs"]["core"]
            if core["changed"]:
                raise RuntimeError(f"{product} ordinary core Put conflicts with 3x plan")
            if state.get("v14_profit_old_contract"):
                for side in ("old", "new"):
                    if (core.get(f"{side}_contract") != state["v14_profit_old_contract"]
                            or core.get(f"{side}_security_id") != state.get("v14_profit_old_security_id")
                            or not math.isclose(float(core[f"{side}_qty"]),
                                                float(state["v14_profit_old_qty"]), rel_tol=0.0, abs_tol=1e-12)):
                        raise RuntimeError(f"{product} ordinary core identity conflicts with committed 3x plan")
    if state.get("v14_profit_execution_day") is not None:
        trigger = state.get("v14_profit_trigger_day")
        if not state.get("v14_profit_pending") or trigger is None:
            raise RuntimeError(f"{product} profit execution date lacks a pending trigger")
        if date.fromisoformat(str(state["v14_profit_execution_day"])[:10]) <= date.fromisoformat(str(trigger)[:10]):
            raise RuntimeError(f"{product} profit execution must follow trigger day")
        trigger_day = date.fromisoformat(str(trigger)[:10])
        if trigger_day >= PROFIT_OPEN_EFFECTIVE_SIGNAL_DATE:
            if not state.get("v14_profit_old_contract") or not state.get("v14_profit_reentry_contract"):
                raise RuntimeError(f"{product} open profit plan lacks old/new contracts")
            quantities = (
                float(state.get("v14_profit_old_qty") or 0),
                float(state.get("v14_profit_reentry_qty") or 0),
            )
            if not all(math.isfinite(qty) and qty > 0 for qty in quantities):
                raise RuntimeError(f"{product} open profit plan lacks old/new quantities")
            if product == "IC" and (not state.get("v14_profit_old_security_id") or not state.get("v14_profit_reentry_security_id")):
                raise RuntimeError("IC open profit plan lacks old/new security ids")
    if IM_PROFIT_REENTRY_PARENT in state:
        parent = state[IM_PROFIT_REENTRY_PARENT]
        if (product != "IM" or type(parent) is not int or not 1 <= parent <= 4
                or not state.get("v14_profit_pending")
                or not fix12_active(state.get("v14_profit_trigger_day"))
                or not math.isclose(float(state["v14_profit_reentry_qty"]),
                                    im_core_protection_target(state["v14_profit_trigger_day"], parent, state),
                                    rel_tol=0., abs_tol=1e-12)):
            raise RuntimeError("IM 3x plan has an inconsistent ordinary parent tier")
    entry = state.get("v14_core_put_entry_premium")
    core_qty = float(state.get("v14_core_put_qty", 0.0))
    if not math.isfinite(core_qty) or core_qty < 0:
        raise RuntimeError(f"{product} v1.4 core-Put quantity is invalid")
    eligible = bool(state.get("v14_core_put_profit3x_eligible"))
    if eligible and (entry is None or not math.isfinite(float(entry)) or float(entry) <= 0):
        raise RuntimeError(f"{product} 3x eligibility lacks an entry premium")


def project_ordinary_open(product: str, anchor: dict[str, Any], plan: dict[str, Any],
                          prices: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Project a verified opening plan into a transient continuation anchor."""
    result = deepcopy(anchor)
    core, momentum = plan["legs"]["core"], plan["legs"]["momentum"]
    core_qty, momentum_qty = float(core["new_qty"]), float(momentum["new_qty"])
    signal_day = plan["signal_day"]
    if fix12_active(signal_day) and product == "IM" and anchor.get("v14_route_state") != "future":
        if core["changed"]:
            expected = im_core_protection_target(signal_day, plan["parent_puts"], anchor)
            if not math.isclose(core_qty, expected, abs_tol=1e-12):
                raise RuntimeError("ordinary core Put violates the current route or short-Put cap")
        elif (core["new_contract"] != anchor.get("post_core_put_contract")
              or not math.isclose(core_qty, float(anchor["verified_core_put_qty_normalized"]), abs_tol=1e-12)):
            raise RuntimeError("momentum Put opening cannot change the held core")
    if product == "IC":
        result.update(
            post_put_contract=momentum["new_contract"] or result.get("post_put_contract"),
            post_put_security_id=momentum["new_security_id"] or result.get("post_put_security_id"),
            post_put_qty=core_qty + momentum_qty,
            verified_put_qty_normalized=core_qty + momentum_qty,
            verified_core_put_qty=int(core_qty),
            verified_momentum_put_qty=int(momentum_qty),
            verified_core_put_delta=float(plan["core_delta"]),
            verified_momentum_put_delta=float(plan["momentum_delta"]),
            verified_total_put_delta=float(plan["core_delta"]) + float(plan["momentum_delta"]),
            verified_core_put_driver=plan["core_driver"],
            verified_momentum_put_driver=plan["momentum_driver"],
            v14_core_put_contract=core["new_contract"],
            v14_core_put_security_id=core["new_security_id"],
            v14_core_put_qty=int(core_qty),
        )
    else:
        result.update(
            post_put_contract=core["new_contract"],
            post_core_put_contract=core["new_contract"],
            post_momentum_put_contract=momentum["new_contract"],
            post_put_equivalent_units=0.5 * (core_qty + momentum_qty),
            post_core_put_equivalent_units=0.5 * core_qty,
            post_momentum_put_equivalent_units=0.5 * momentum_qty,
            verified_put_qty_normalized=core_qty + momentum_qty,
            verified_core_put_qty_normalized=core_qty,
            verified_momentum_put_qty_normalized=momentum_qty,
            verified_total_put_qty_normalized=core_qty + momentum_qty,
            verified_parent_puts=int(plan["parent_puts"]),
        )
    execution_day = put_execution.as_day(plan.get("execution_day", signal_day))
    if execution_day >= put_execution.WEIGHTED_CORE_FROM:
        required = {(leg[side+"_contract"], leg.get(side+"_security_id"))
                    for leg in plan["legs"].values() if leg["changed"]
                    for side in ("old", "new") if leg[side+"_qty"] > 0}
        confirmed = {}
        for row in prices or ():
            key = row["contract"], row.get("security_id")
            value = row["openprice"]
            if (key in confirmed or not isinstance(row.get("source"), str) or not row["source"].strip()
                    or str(row.get("price_day")) != str(execution_day) or isinstance(value, bool)
                    or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0):
                raise RuntimeError("普通Put开盘价格缺失、重复、无来源或错日")
            confirmed[key] = value
        if set(confirmed) != required:
            raise RuntimeError("普通Put开盘证据与锁定腿不符")
        old = put_execution.monthly_legs(product, anchor)["core"]
        if (old["qty"] != core["old_qty"] or (old["qty"] and
                (old["contract"], old["security_id"]) != (core["old_contract"], core.get("old_security_id")))):
            raise RuntimeError("普通Put核心旧腿与已核验持仓不符")
        new = put_execution.monthly_legs(product, result)["core"]
        if core["changed"]:
            premium = confirmed.get((new["contract"], new["security_id"]))
            result["v14_core_put_entry_premium"] = put_execution.core_basis(anchor, old, new, premium)
            result["v14_core_put_profit3x_eligible"] = core_qty > 0
        elif new != old:
            raise RuntimeError("普通Put未变更核心腿却更换持仓")
    elif core.get("changed") and not (product == "IM" and fix12_active(plan["signal_day"])
                                    and plan.get("preserve_core_entry_basis") is True):
        if core_qty > 0:
            matches = [item for item in (prices or [])
                       if item.get("contract") == core["new_contract"]
                       and item.get("security_id") == core.get("new_security_id")]
            if len(matches) != 1:
                raise RuntimeError(f"{product} confirmed ordinary core open lacks unique entry-price evidence")
            premium = float(matches[0]["openprice"])
            if not math.isfinite(premium) or premium <= 0:
                raise RuntimeError(f"{product} confirmed ordinary core entry premium is invalid")
            result["v14_core_put_entry_premium"] = premium
            result["v14_core_put_profit3x_eligible"] = True
        else:
            result["v14_core_put_entry_premium"] = None
            result["v14_core_put_profit3x_eligible"] = False
    return result


def profit_core_reference(product: str, anchor: dict[str, Any],
                          signal: dict[str, Any]) -> tuple[Any, Any, float] | None:
    """Core held before/after 3x execution; ordinary plans may change only momentum."""
    executed = signal.get("v14_action") == "EXECUTE_CORE_PUT_PROFIT3X_REENTER"
    if not (signal.get("v14_profit_pending") or executed
            or signal.get("v14_action") == "CORE_PUT_PROFIT3X_REENTER"):
        return None
    source = signal if executed else anchor
    if product == "IC":
        return (source.get("v14_core_put_contract"), source.get("v14_core_put_security_id"),
                float(source.get("v14_core_put_qty", 0.0)))
    return (source.get("core_put_target_contract" if executed else "post_core_put_contract"), None,
            float(source.get("core_put_target_qty_normalized" if executed else "verified_core_put_qty_normalized", 0.0)))


def seller_prerequisites(product: str, signal: dict[str, Any]) -> tuple[bool, str]:
    """Admission facts that do not consume a candidate quote or expiry.

    The adapter uses the same checks as the policy before looking up an M+1
    chain. A failed prerequisite proves that no quote can admit a new seller
    route; it does not assert that the target month is unlisted.
    """
    if product not in PRODUCT_RULES:
        raise ValueError(f"unsupported product: {product}")
    if not bool(signal.get("close_confirmed")):
        return False, "close_not_confirmed"
    if product == "IC":
        tier = signal.get("valuation_tier")
        if tier is None or not math.isfinite(float(tier)) or float(tier) not in (0.0, 1.0):
            return False, "valuation_not_0_or_1"
        day = date.fromisoformat(str(signal["market_date"])[:10])
        if day >= IC_SELLER_MOM120_EFFECTIVE_SIGNAL_DATE:
            momentum = signal.get("momentum_120")
            if momentum is None or not math.isfinite(float(momentum)):
                return False, "mom120_unavailable"
            if float(momentum) < 0.0:
                return False, "mom120_negative"
        else:
            # Historical signals retain their original execution-momentum permit.
            momentum = signal.get("momentum_next_weight")
            if momentum is None or not math.isfinite(float(momentum)) or float(momentum) <= 0.0:
                return False, "ic_execution_momentum_not_permitted"
    else:
        tier = signal.get("valuation_puts_per_full_core")
        if tier is None or not math.isfinite(float(tier)) or float(tier) not in (0.0, 1.0):
            return False, "valuation_not_0_or_1"
        momentum = signal.get("momentum_120")
        if momentum is None or not math.isfinite(float(momentum)) or float(momentum) < 0.0:
            return False, "mom120_negative"
    return True, "allowed"


def seller_permission(product: str, signal: dict[str, Any], candidate: dict[str, Any]) -> tuple[bool, str]:
    if not bool(signal.get("close_confirmed")):
        return False, "close_not_confirmed"
    if not bool(candidate.get("tradable")):
        return False, "candidate_untradable"
    iv = candidate.get("iv")
    if iv is None or not math.isfinite(float(iv)):
        return False, "candidate_iv_unavailable"
    if float(iv) <= float(PRODUCT_RULES[product]["iv_threshold"]):
        return False, "candidate_iv_below_threshold"
    return seller_prerequisites(product, signal)


def _profit_open_due(signal: dict[str, Any], state: dict[str, Any], day: date) -> bool:
    trigger = state.get("v14_profit_trigger_day")
    trigger_day = date.fromisoformat(str(trigger)[:10]) if trigger else None
    return bool(
        state.get("v14_profit_pending")
        and trigger_day is not None
        and trigger_day >= PROFIT_OPEN_EFFECTIVE_SIGNAL_DATE
        and str(state.get("v14_profit_execution_day"))[:10] == day.isoformat()
        and not signal.get("option_monthly_reset_due")
    )


def short_put_mark_required(product: str, signal: dict[str, Any], state: dict[str, Any]) -> bool:
    """Whether today's fresh decay decision consumes the held short's mark."""
    day = date.fromisoformat(str(signal["market_date"])[:10])
    expiry = state.get("v14_short_put_expiry")
    return bool(
        day >= EFFECTIVE_SIGNAL_DATE and signal.get("close_confirmed")
        and state.get("v14_route_state") == "short_put"
        and state.get("v14_short_put_contract")
        and (expiry is None or day < date.fromisoformat(str(expiry)[:10]))
        and (not put_execution.active(day)
             or (state.get("v14_short_put_cost_basis") == "confirmed_dated_open"
                 and not state.get("v14_short_put_open_pending")))
        and not state.get("v14_roll_pending")
        and (day >= REPEAT_ROLL_EFFECTIVE_SIGNAL_DATE or not state.get("v14_early_roll_used"))
    )


def require_short_put_mark(product: str, signal: dict[str, Any], state: dict[str, Any],
                           *, require_binding: bool = False) -> None:
    """Unknown decay evidence cannot mean an observed, unchanged short route.

    Pure policy callers supply a mark for the signal day by contract. Adapters
    and new ledger writes additionally bind that observation to day and leg.
    Historical records are not revalidated under this new-write requirement.
    """
    if not short_put_mark_required(product, signal, state):
        return
    mark = signal.get("v14_short_put_mark")
    try:
        valid = not isinstance(mark, bool) and mark is not None and math.isfinite(float(mark)) and float(mark) > 0
    except (TypeError, ValueError, OverflowError):
        valid = False
    if not valid:
        raise RuntimeError(f"{product} held short Put lacks a finite positive current-day mark")
    mark_day = signal.get("v14_short_put_mark_day")
    mark_contract = signal.get("v14_short_put_mark_contract")
    if ((require_binding or mark_day is not None)
            and str(mark_day) != str(signal["market_date"])):
        raise RuntimeError(f"{product} held short Put mark is not bound to the signal day")
    if ((require_binding or mark_contract is not None)
            and mark_contract != state.get("v14_short_put_contract")):
        raise RuntimeError(f"{product} held short Put mark is not bound to the held contract")


def _short_roll_due(product: str, signal: dict[str, Any], state: dict[str, Any], day: date) -> bool:
    require_short_put_mark(product, signal, state)
    cost_verified = not put_execution.active(day) or state.get("v14_short_put_cost_basis") == "confirmed_dated_open"
    mark = signal.get("v14_short_put_mark")
    entry = state.get("v14_short_put_entry_premium")
    decay_hit = (cost_verified and mark is not None and entry is not None
                 and math.isfinite(float(mark))
                 and float(mark) <= float(entry) * (1.0 - float(PRODUCT_RULES[product]["premium_decay"])))
    return bool(cost_verified and (decay_hit or bool(state.get("v14_roll_pending")))
                and (day >= REPEAT_ROLL_EFFECTIVE_SIGNAL_DATE or not bool(state.get("v14_early_roll_used"))))


def short_put_candidate_requirements(
    product: str, signal: dict[str, Any], anchor: dict[str, Any]
) -> dict[str, Any]:
    """Identify quotes the next policy call can actually consume.

    Required held-leg evidence must already be prepared. This is only a fetch
    plan; candidates which are required but unavailable remain unresolved at
    the producer boundary rather than becoming an authoritative not-listed fact.
    """
    day = date.fromisoformat(str(signal["market_date"])[:10])
    state = {**default_extension(product), **{
        key: value for key, value in anchor.items() if key.startswith("v14_")
    }}
    validate_extension(product, state)
    result = {"entry": False, "roll": False, "reason": "route_does_not_consume_candidate"}
    if day < EFFECTIVE_SIGNAL_DATE:
        return {**result, "reason": "before_effective_signal_date"}
    require_short_put_mark(product, signal, state)
    ready, reason = seller_prerequisites(product, signal)
    if not ready:
        return {**result, "reason": reason}
    if put_execution.active(day) and state.get("v14_short_put_open_pending"):
        return {**result, "reason": "opening_evidence_not_confirmed"}
    route = state["v14_route_state"]
    if route == "future":
        if _profit_open_due(signal, state, day):
            return {**result, "reason": "committed_profit_open_has_priority"}
        return {**result, "entry": True, "reason": "entry_candidate_required"}
    if route == "short_put":
        expiry = state.get("v14_short_put_expiry")
        if expiry is not None and day >= date.fromisoformat(str(expiry)[:10]):
            return {**result, "reason": "settlement_has_priority"}
        if _short_roll_due(product, signal, state, day):
            return {**result, "roll": True, "reason": "roll_candidate_required"}
    return result


def _event_id(product: str, signal: dict[str, Any], action: str, contract: Any) -> str:
    return f"{product}:{signal['market_date']}:{signal['next_trade_date']}:{action}:{contract or '-'}"


def apply_policy(
    product: str,
    signal: dict[str, Any],
    anchor: dict[str, Any],
    *,
    candidate: dict[str, Any] | None,
    roll_candidate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a v1.4 signal without mutating the v1.3 input or ledger anchor."""
    put_execution.require_resolved_opening_evidence(signal)
    put_execution.require_resolved_held_identity(product, signal)
    put_execution.require_supported_ic_contracts(product, anchor)
    put_execution.require_supported_ic_contracts(product, signal)
    out = deepcopy(signal)
    state = {**default_extension(product), **{
        key: deepcopy(value) for key, value in anchor.items() if key.startswith("v14_")
    }}
    validate_extension(product, state)
    day = signal["market_date"]
    if not isinstance(day, date):
        day = date.fromisoformat(str(day)[:10])
    execution_fixed = put_execution.active(day)
    if execution_fixed:
        out["v14_execution_revision"] = put_execution.REVISION
    build_id, rule_revision = identity_for_signal_day(day)
    if product == "IM" and fix12_active(day):
        out["im_volume_policy_revision"] = IM_VOLUME_D_REVISION
    out.update(
        strategy_version="1.4",
        strategy_revision="r1",
        v14_build_id=build_id,
        v14_rule_revision=rule_revision,
        v14_effective_signal_date=EFFECTIVE_SIGNAL_DATE,
    )
    if day < EFFECTIVE_SIGNAL_DATE:
        out.update(state)
        out["v14_action"] = "LEGACY_V13_FORWARD_ONLY"
        out["v14_action_reason"] = "before_effective_signal_date"
        return out

    action, reason = "HOLD", "state_unchanged"
    target = deepcopy(state)
    candidate = candidate or {"tradable": False}
    allowed, permission_reason = seller_permission(product, signal, candidate)
    route = state["v14_route_state"]
    close_confirmed = bool(signal.get("close_confirmed"))
    pending_open_due = _profit_open_due(signal, state, day)

    # The prior close's committed open plan precedes a new route signal that
    # can only be confirmed at today's close. Earlier versions keep priority.
    expiry = state.get("v14_short_put_expiry")
    expiry_day = date.fromisoformat(str(expiry)[:10]) if expiry else None
    if execution_fixed and state.get("v14_short_put_open_pending"):
        # The adapter must resolve the previously committed opening first.
        out.update(state)
        out.update(v14_action="WAIT_SHORT_PUT_OPEN", v14_action_reason="opening_evidence_not_confirmed",
                   v14_signal_scope="research_model_signal_only", v14_account_execution_status="not_observed_out_of_scope")
        return out
    if not close_confirmed:
        reason = "close_not_confirmed"
    elif route == "short_put" and expiry_day is not None and day >= expiry_day:
        # This ledger is a research-model ledger, not a broker/account ledger.
        # Prefer explicit model-reference fields; retain the fix1 names only as
        # backward-compatible inputs for an already prepared signal artifact.
        outcome = confirmed_model_settlement_outcome(signal)
        if outcome == "expired_worthless":
            action, reason = "SHORT_PUT_EXPIRE_WORTHLESS", "settlement_confirmed"
            target.update(default_extension(product))
        elif outcome == "assigned":
            action, reason = "SHORT_PUT_ASSIGNED", "settlement_confirmed"
            cycle_id = state.get("v14_cycle_id")
            recovery_pnl = signal.get("v14_recovery_net_pnl_mark")
            if recovery_pnl is None or not math.isfinite(float(recovery_pnl)):
                raise RuntimeError(f"{product} assignment lacks finite cycle net PnL")
            target.update(default_extension(product))
            target["v14_route_state"] = "assigned_etf" if product == "IC" else "cash_wait"
            target["v14_cycle_id"] = cycle_id
            target["v14_recovery_net_pnl"] = float(recovery_pnl)
        else:
            action, reason = "PUBLISH_SHORT_PUT_EXPIRY_BRANCHES", "model_settlement_reference_not_available"
            target["v14_settlement_pending"] = True
            target["v14_settlement_trigger_day"] = state.get("v14_settlement_trigger_day") or day
    elif route == "short_put":
        cost_verified = not execution_fixed or state.get("v14_short_put_cost_basis") == "confirmed_dated_open"
        repeat_roll_enabled = day >= REPEAT_ROLL_EFFECTIVE_SIGNAL_DATE
        if not cost_verified:
            reason = "legacy_entry_cost_unverified"
        if _short_roll_due(product, signal, state, day):
            replacement = roll_candidate or candidate
            roll_allowed, roll_reason = seller_permission(product, signal, replacement)
            if roll_allowed:
                action, reason = "ROLL_SHORT_PUT", "premium_decay_and_reentry_passed"
                target.update(
                    v14_short_put_contract=replacement["contract"],
                    v14_short_put_security_id=replacement.get("security_id"),
                    v14_short_put_qty_normalized=float(replacement["qty_normalized"]),
                    v14_short_put_entry_premium=float(replacement["premium"]),
                    v14_short_put_expiry=replacement["expiry"],
                    # In the new forward rule the next leg has its own entry
                    # premium and may roll again when it independently qualifies.
                    # Retain the old one-roll flag on historical signal dates.
                    v14_early_roll_used=not repeat_roll_enabled,
                    v14_roll_pending=False,
                    v14_roll_trigger_day=None,
                    v14_roll_wait_reason=None,
                )
            else:
                action, reason = "WAIT_SHORT_PUT_ROLL", roll_reason
                target["v14_roll_pending"] = True
                target["v14_roll_trigger_day"] = state.get("v14_roll_trigger_day") or day
                target["v14_roll_wait_reason"] = roll_reason
    elif route == "future" and allowed and not pending_open_due:
        action, reason = "ENTER_SHORT_PUT", "high_iv_fixed_core_route"
        target.update(
            v14_route_state="short_put",
            v14_cycle_id=f"{product}-{signal['next_trade_date']}-{candidate['contract']}",
            v14_short_put_contract=candidate["contract"],
            v14_short_put_security_id=candidate.get("security_id"),
            v14_short_put_qty_normalized=float(candidate["qty_normalized"]),
            v14_short_put_entry_premium=float(candidate["premium"]),
            v14_short_put_expiry=candidate["expiry"],
            v14_early_roll_used=False,
            v14_roll_pending=False,
            v14_roll_trigger_day=None,
            v14_roll_wait_reason=None,
        )
    elif route in {"assigned_etf", "cash_wait", "recovery_future"}:
        recovery_mark = signal.get("v14_recovery_net_pnl_mark")
        if recovery_mark is not None:
            if not math.isfinite(float(recovery_mark)):
                raise RuntimeError(f"{product} recovery PnL mark is not finite")
            target["v14_recovery_net_pnl"] = float(recovery_mark)
        recovery_reference_confirmed = bool(
            signal.get(
                "v14_model_recovery_future_confirmed",
                signal.get("v14_recovery_future_confirmed"),
            )
        )
        if route in {"assigned_etf", "cash_wait"} and recovery_reference_confirmed:
            action, reason = "ENTER_RECOVERY_FUTURE", "model_execution_reference_confirmed"
            target["v14_route_state"] = "recovery_future"
        elif float(target.get("v14_recovery_net_pnl", 0.0)) >= 0.0 and route == "recovery_future":
            action, reason = "EXIT_RECOVERY_AT_BREAKEVEN", "cycle_net_pnl_nonnegative"
            target.update(default_extension(product))
        else:
            action, reason = "HOLD_RECOVERY", route
    else:
        reason = permission_reason

    protection_target_allowed = core_protection_allowed(product, day, target)
    if fix12_active(day) and protection_target_allowed and target["v14_route_state"] != route:
        for key in ("v14_core_put_entry_premium", "v14_core_put_profit3x_eligible"):
            target[key] = deepcopy(state[key])
    if product == "IM" and fix12_active(day) and protection_target_allowed and target["v14_route_state"] == "short_put":
        qty = min(float(signal.get("core_put_target_qty_normalized", 0.0)),
                  float(target["v14_short_put_qty_normalized"]))
        out["core_put_target_qty_normalized"] = qty
        out["total_put_target_qty_normalized"] = qty + float(signal.get("momentum_put_target_qty_normalized", 0.0))
        if not math.isclose(qty, float(signal.get("core_put_current_qty_normalized", 0.0)), abs_tol=1e-12):
            out.update(core_put_action="RESIZE_OR_ROLL", put_action="RESIZE_OR_ROLL")

    pending_ic_settlement = retain_ic_core_pending_settlement(product, day, target)
    if pending_ic_settlement:
        for key in ("v14_core_put_contract", "v14_core_put_security_id", "v14_core_put_qty"):
            target[key] = deepcopy(state[key])
        qty = int(state["v14_core_put_qty"])
        delta = float(anchor.get("verified_core_put_delta", 0.0))
        out.update(put_target_core_qty=qty, core_put_target_delta=delta,
                   put_target_total_qty=qty + int(out.get("put_target_momentum_qty", 0)),
                   total_put_target_delta=delta + float(out.get("momentum_put_target_delta", 0.0)),
                   core_put_driver=anchor.get("verified_core_put_driver", out.get("core_put_driver")))

    if (close_confirmed and not pending_ic_settlement
            and (route == "future" or (fix12_active(day) and protection_target_allowed))):
        # The adapter owns the independently selected core leg.  Absorb its
        # identity before evaluating 3x so a zero core target cannot trigger
        # on a momentum-leg mark or on stale core cost basis.
        for key in ("v14_core_put_contract", "v14_core_put_security_id", "v14_core_put_qty"):
            if key in signal:
                target[key] = deepcopy(signal[key])
        if ("v14_core_put_qty" in signal and float(target.get("v14_core_put_qty", 0.0)) == 0.0
                and not (execution_fixed and pending_open_due)):
            target["v14_core_put_entry_premium"] = None
            target["v14_core_put_profit3x_eligible"] = False
            target["v14_profit_pending"] = False
            target["v14_profit_trigger_day"] = None
            target["v14_profit_execution_day"] = None
            for key in ("v14_profit_old_contract", "v14_profit_old_security_id", "v14_profit_reentry_contract", "v14_profit_reentry_security_id"):
                target[key] = None
            target["v14_profit_old_qty"] = target["v14_profit_reentry_qty"] = 0.0

    monthly_priority = bool(signal.get("option_monthly_reset_due"))
    monthly_preview = bool(signal.get("option_monthly_reset_preview") or signal.get("put_monthly_reset_preview"))
    if (day >= PROFIT_OPEN_EFFECTIVE_SIGNAL_DATE and bool(target.get("v14_profit_pending"))
            and not (execution_fixed and pending_open_due)):
        core_target = (signal.get("put_target_core_qty") if product == "IC"
                       else signal.get("core_put_target_qty_normalized"))
        if core_target is not None and float(core_target) <= 0:
            target["v14_profit_pending"] = False
            target["v14_profit_trigger_day"] = None
            target["v14_profit_execution_day"] = None
            for key in ("v14_profit_old_contract", "v14_profit_old_security_id", "v14_profit_reentry_contract", "v14_profit_reentry_security_id"):
                target[key] = None
            target["v14_profit_old_qty"] = target["v14_profit_reentry_qty"] = 0.0
    mark = signal.get("v14_core_put_mark")
    entry = target.get("v14_core_put_entry_premium")
    ordinary_core_target = out.get("put_target_core_qty" if product == "IC" else "core_put_target_qty_normalized")
    profit_hit = (
        core_protection_allowed(product, day, state)
        and protection_target_allowed
        and not pending_ic_settlement
        and (not fix12_active(day) or (ordinary_core_target is not None and float(ordinary_core_target) > 0))
        and close_confirmed
        and bool(target.get("v14_core_put_profit3x_eligible"))
        and entry is not None and mark is not None
        and math.isfinite(float(mark))
        and profit_threshold_met(day, mark, entry)
    )
    concurrent_roll = fix12_active(day) and action == "ROLL_SHORT_PUT"
    profit_action_allowed = action == "HOLD" or concurrent_roll or (
        fix12_active(day) and action in {"WAIT_SHORT_PUT_ROLL", "HOLD_RECOVERY"}
    )
    if profit_action_allowed and close_confirmed and not monthly_priority and bool(target.get("v14_profit_pending")):
        reentry_premium = signal.get("v14_profit_reentry_entry_premium")
        execution_value = state.get("v14_profit_execution_day")
        execution_day = date.fromisoformat(str(execution_value)[:10]) if execution_value else None
        trigger_value = state.get("v14_profit_trigger_day")
        trigger_day = date.fromisoformat(str(trigger_value)[:10]) if trigger_value else None
        opening_rule = trigger_day is not None and trigger_day >= PROFIT_OPEN_EFFECTIVE_SIGNAL_DATE
        open_confirmed = (
            signal.get("v14_profit_reentry_status") == "confirmed_open_research_price"
            and signal.get("v14_profit_reentry_contract") == state.get("v14_profit_reentry_contract")
            and signal.get("v14_profit_open_price_day") == day
            and math.isclose(float(signal.get("v14_profit_open_executed_qty") or 0.0),
                             float(state.get("v14_profit_reentry_qty") or 0.0), abs_tol=1e-12)
            and signal.get("v14_profit_exit_open_price") is not None
            and math.isfinite(float(signal["v14_profit_exit_open_price"]))
            and float(signal["v14_profit_exit_open_price"]) > 0
        ) if opening_rule else True
        if execution_day == day and open_confirmed and reentry_premium is not None and math.isfinite(float(reentry_premium)) and float(reentry_premium) > 0:
            if not concurrent_roll:
                action, reason = "EXECUTE_CORE_PUT_PROFIT3X_REENTER", "confirmed_reentry_premium"
            target["v14_core_put_entry_premium"] = float(reentry_premium)
            target["v14_core_put_profit3x_eligible"] = True
            target["v14_profit_pending"] = False
            target["v14_profit_trigger_day"] = None
            target["v14_profit_execution_day"] = None
            for key in ("v14_profit_old_contract", "v14_profit_old_security_id", "v14_profit_reentry_contract", "v14_profit_reentry_security_id"):
                target[key] = None
            target["v14_profit_old_qty"] = target["v14_profit_reentry_qty"] = 0.0
        elif not concurrent_roll:
            action, reason = "WAIT_CORE_PUT_PROFIT3X_REENTER", "reentry_not_confirmed"
    elif (profit_action_allowed and profit_hit and not monthly_priority
          and not (fix12_active(day) and monthly_preview)):
        opening_rule = day >= PROFIT_OPEN_EFFECTIVE_SIGNAL_DATE
        selected = signal.get("v14_profit_plan_contract")
        selected_qty = signal.get("v14_profit_plan_qty")
        if selected_qty is not None and product == "IM" and fix12_active(day) and target["v14_route_state"] == "short_put":
            selected_qty = min(float(selected_qty), float(target["v14_short_put_qty_normalized"]))
        if product == "IC":
            held = anchor if fix12_active(day) else signal
            old_contract = held.get("v14_core_put_contract")
            old_security_id = held.get("v14_core_put_security_id")
            old_qty = held.get("v14_core_put_qty")
        else:
            old_contract = (anchor.get("post_core_put_contract") if fix12_active(day)
                            else signal.get("core_put_current_contract"))
            old_security_id = None
            old_qty = (anchor.get("verified_core_put_qty_normalized") if fix12_active(day)
                       else signal.get("core_put_current_qty_normalized"))
        ready = (not opening_rule or (selected and selected_qty is not None and float(selected_qty) > 0
                 and old_contract and old_qty is not None and float(old_qty) > 0
                 and (product != "IC" or (signal.get("v14_profit_plan_security_id") and old_security_id))))
        if ready:
            if not concurrent_roll:
                action, reason = "CORE_PUT_PROFIT3X_REENTER", "three_times_entry_premium"
            target["v14_profit_pending"] = True
            target["v14_profit_trigger_day"] = day
            target["v14_profit_execution_day"] = signal["next_trade_date"]
            if opening_rule:
                target.update(v14_profit_old_contract=old_contract,
                              v14_profit_old_security_id=old_security_id,
                              v14_profit_old_qty=float(old_qty),
                              v14_profit_reentry_contract=str(selected),
                              v14_profit_reentry_security_id=signal.get("v14_profit_plan_security_id") if product == "IC" else None,
                              v14_profit_reentry_qty=float(selected_qty))
                if product == "IM" and fix12_active(day):
                    target[IM_PROFIT_REENTRY_PARENT] = out["v13_parent_puts_per_full_core"]
                out["v14_profit_reentry_status"] = "scheduled_t_plus_1_open"
        elif concurrent_roll:
            out.setdefault("v14_profit_reentry_status", "t_close_preselection_required")
        else:
            reason = "profit3x_t_close_preselection_unavailable"
    monthly_core_exit = (fix12_active(day) and product == "IM" and ordinary_core_target == 0)
    if (close_confirmed and monthly_priority and protection_target_allowed and not pending_ic_settlement
            and (monthly_core_exit or signal.get("v14_core_put_target_entry_premium"))):
        if day < put_execution.MONTHLY_FROM:
            target["v14_core_put_entry_premium"] = (
                None if monthly_core_exit else float(signal["v14_core_put_target_entry_premium"])
            )
            target["v14_core_put_profit3x_eligible"] = not monthly_core_exit
        target["v14_profit_pending"] = False
        target["v14_profit_trigger_day"] = None
        target["v14_profit_execution_day"] = None
        for key in ("v14_profit_old_contract", "v14_profit_old_security_id", "v14_profit_reentry_contract", "v14_profit_reentry_security_id"):
            target[key] = None
        target["v14_profit_old_qty"] = target["v14_profit_reentry_qty"] = 0.0

    if action == "ENTER_SHORT_PUT" or (action == "ROLL_SHORT_PUT" and not fix12_active(day)):
        target["v14_profit_pending"] = False
        target["v14_profit_trigger_day"] = None
        target["v14_profit_execution_day"] = None
        for key in ("v14_profit_old_contract", "v14_profit_old_security_id", "v14_profit_reentry_contract", "v14_profit_reentry_security_id"):
            target[key] = None
        target["v14_profit_old_qty"] = target["v14_profit_reentry_qty"] = 0.0
    if not protection_target_allowed:
        if day >= PROFIT_OPEN_EFFECTIVE_SIGNAL_DATE:
            target["v14_profit_pending"] = False
            target["v14_profit_trigger_day"] = None
            target["v14_profit_execution_day"] = None
            for key in ("v14_profit_old_contract", "v14_profit_old_security_id", "v14_profit_reentry_contract", "v14_profit_reentry_security_id"):
                target[key] = None
            target["v14_profit_old_qty"] = target["v14_profit_reentry_qty"] = 0.0
        target.update(v14_core_put_contract=None, v14_core_put_security_id=None, v14_core_put_qty=0.0)
    if not protection_target_allowed or target.get("v14_profit_pending"):
        target["v14_ordinary_put_pending"] = None
    event_id = _event_id(product, signal, action, target.get("v14_short_put_contract"))
    if action not in {"HOLD", "WAIT_SHORT_PUT_ROLL", "HOLD_RECOVERY"}:
        if event_id == state.get("v14_last_event_id"):
            raise RuntimeError(f"{product} duplicate v1.4 event: {event_id}")
        target["v14_last_event_id"] = event_id

    if route not in {"future", "recovery_future"}:
        out["core_units_current"] = 0.0
        out["total_units_current"] = max(
            0.0, float(out.get("total_units_current", 0.0)) - 0.5
        )
    if target["v14_route_state"] != "future":
        recovery_future = target["v14_route_state"] == "recovery_future"
        out["core_units_target"] = 0.5 if recovery_future else 0.0
        if not recovery_future:
            out["total_units_target"] = max(
                0.0, float(out.get("total_units_target", 0.0)) - 0.5
            )
    if not protection_target_allowed:
        if product == "IC":
            out.update(
                core_put_target_delta=0.0,
                total_put_target_delta=float(out.get("momentum_put_target_delta", 0.0)),
                put_target_core_qty=0,
                put_target_total_qty=int(out.get("put_target_momentum_qty", 0)),
            )
            if out["total_put_target_delta"] == 0.0:
                out["put_target_contract"] = None
                out["put_target_security_id"] = None
            out["put_action"] = (
                "HOLD" if math.isclose(float(out.get("total_put_current_delta", 0.0)), out["total_put_target_delta"], abs_tol=1e-12)
                and out.get("put_current_contract") == out.get("put_target_contract")
                and not (monthly_priority and out["total_put_target_delta"] > 0.0)
                else "RESIZE_OR_ROLL"
            )
        else:
            momentum_qty = float(out.get("momentum_put_target_qty_normalized", 0.0))
            out.update(
                core_put_target_qty_normalized=0.0,
                core_put_target_contract=None,
                put_target_contract=None,
                total_put_target_qty_normalized=momentum_qty,
                call_target_qty_normalized=0.0,
                call_target_contract=None,
                call_target_expiry=None,
                call_target_strike=None,
                call_action="CLOSE_CALL" if out.get("call_current_contract") else "HOLD",
            )
            out["core_put_action"] = (
                "RESIZE_OR_ROLL" if float(out.get("core_put_current_qty_normalized", 0.0)) > 0.0 or out.get("core_put_current_contract")
                else "HOLD"
            )
            out["put_action"] = (
                "HOLD" if out["core_put_action"] == "HOLD" and out.get("momentum_put_action", "HOLD") == "HOLD"
                else "RESIZE_OR_ROLL"
            )
    out["total_units_change"] = (
        float(out.get("total_units_target", 0.0))
        - float(out.get("total_units_current", 0.0))
    )
    if product == "IM" and day >= NO_CALL_EFFECTIVE_SIGNAL_DATE:
        has_call = bool(out.get("call_current_contract")) and bool(out.get("call_has_position", True))
        out.update(
            call_target_qty_normalized=0.0,
            call_target_contract=None,
            call_target_expiry=None,
            call_target_strike=None,
            call_target_threat_roll_count=0,
            call_action="CLOSE_CALL" if has_call else "HOLD",
            call_target="目标空仓（fix6停止卖Call）",
        )
    if execution_fixed and pending_open_due and action == "WAIT_CORE_PUT_PROFIT3X_REENTER":
        # Missing opening evidence cannot erase the old held core using the
        # later close's zero/resize target. Independent momentum remains live.
        if product == "IC":
            for key in ("v14_core_put_contract", "v14_core_put_security_id", "v14_core_put_qty"):
                target[key] = deepcopy(state[key])
            qty = int(state.get("v14_core_put_qty", 0))
            delta = float(anchor.get("verified_core_put_delta", 0.0))
            out.update(put_target_core_qty=qty, core_put_target_delta=delta,
                       put_target_total_qty=qty+int(out.get("put_target_momentum_qty", 0)),
                       total_put_target_delta=delta+float(out.get("momentum_put_target_delta", 0.0)))
        else:
            qty = float(anchor.get("verified_core_put_qty_normalized", 0.0))
            contract = anchor.get("post_core_put_contract")
            out.update(core_put_target_qty_normalized=qty, core_put_target_contract=contract,
                       put_target_contract=contract,
                       v13_parent_puts_per_full_core=(anchor["verified_parent_puts"] if fix12_active(day) else int(2*qty)),
                       total_put_target_qty_normalized=qty+float(out.get("momentum_put_target_qty_normalized", 0.0)))
    if close_confirmed and monthly_priority and day >= put_execution.MONTHLY_FROM:
        # Route changes and even a zero target do not reset the old hedge at D.
        for key in ("v14_core_put_entry_premium", "v14_core_put_profit3x_eligible"):
            target[key] = state[key]
    if not target.get("v14_profit_pending"):
        target.pop(IM_PROFIT_REENTRY_PARENT, None)
    out.update(target)
    out["v14_action"] = action
    out["v14_action_reason"] = reason
    out["v14_signal_scope"] = "research_model_signal_only"
    out["v14_account_execution_status"] = "not_observed_out_of_scope"
    if action == "PUBLISH_SHORT_PUT_EXPIRY_BRANCHES":
        assigned_route = "model_assigned_etf" if product == "IC" else "model_cash_settlement_recovery"
        out["v14_expiry_conditional_signal"] = {
            "expired_worthless": "end_short_put_cycle_and_return_to_future_route",
            "assigned_or_cash_settled_itm": assigned_route,
            "basis": "apply_the_branch_supported_by_the_verified_model_settlement_reference",
        }
    out["v14_seller_permission"] = allowed
    out["v14_seller_permission_reason"] = permission_reason
    out["v14_short_put_candidate"] = candidate
    if execution_fixed and action in {"ENTER_SHORT_PUT", "ROLL_SHORT_PUT"}:
        plan = put_execution.short_plan(product, signal, anchor, target, action)
        target.update(v14_short_put_open_pending=plan, v14_short_put_entry_premium=None,
                      v14_short_put_entry_price_day=None, v14_short_put_cost_basis="pending_dated_open")
        for key in ("v14_short_put_open_pending", "v14_short_put_entry_premium",
                    "v14_short_put_entry_price_day", "v14_short_put_cost_basis"):
            out[key] = target[key]
        out["v14_short_put_open_status"] = "scheduled_t_plus_1_open"
    validate_extension(product, target)
    put_execution.require_supported_ic_contracts(product, out)
    return out


CORE_BAND_FROM = date(2026, 12, 21)
CORE_BAND_REVISION = "icim_ordinary_band_20261221_v1"


def ordinary_lots(lots, equity, close):
    """Only for an independently verified, stable ordinary futures sleeve."""
    if (type(lots) is not int or lots <= 0 or any(type(x) not in (int, float)
            or not math.isfinite(x) or x <= 0 for x in (equity, close))):
        raise ValueError("普通底仓需正整数手、分账净权益及期货收盘价")
    from decimal import Decimal
    capital, unit = Decimal(str(equity)), Decimal(str(close))*200
    def inside(n):
        return 45*capital <= unit*n*100 <= 55*capital
    if inside(lots):
        return "inside", lots
    target = int((capital + unit) // (2*unit))
    return ("resize", target) if inside(target) else ("no_integer", lots)


def core_calibration(signal):
    """Normalized account. Never infer economic lots from a 0.5x policy weight."""
    route = signal.get("v14_route_state")
    if route not in {"future", "recovery_future", "cash_wait", "assigned_etf", "short_put"}:
        raise RuntimeError("未核实核心路线")
    target = signal["core_units_target"]
    if isinstance(target, bool) or target != (.5 if route in {"future", "recovery_future"} else 0.):
        raise RuntimeError("底仓目标与路线不符")
    if route != "future" or signal.get("core_units_current") != .5 or signal.get("v14_action") == "EXIT_RECOVERY_AT_BREAKEVEN":
        status, result = "not_ordinary", "本期非连续普通底仓，按原路线处理，不另作校准"
    elif signal.get("roll_confirmed") or signal.get("core_current") != signal.get("core_target"):
        status, result = "contract_transition", "按换约计划处理，不重复校准"
    else:
        status, result = "missing_economic_account", "缺分账净权益或实际底仓手数，实盘偏离与调量未判定"
    info = dict(revision=CORE_BAND_REVISION, status=status, lower=.45, upper=.55,
                target_weight=.5, target_lots=None, model_target=target)
    text = ("普通底仓校准：收盘低于45%或高于55%时，次日开盘调向50%，边界不动，无整数解保留。"
            f"模型核心目标 {target:g} 倍。{result}。不联动保护张数。")
    return info, text


def attach_core_calibration(signal):
    if put_execution.as_day(signal["market_date"]) >= CORE_BAND_FROM:
        signal["core_calibration"], signal["core_calibration_text"] = core_calibration(signal)


def validate_core_calibration(signal):
    if put_execution.as_day(signal["market_date"]) >= CORE_BAND_FROM:
        expected, text = core_calibration(signal)
        if (not put_execution.same_plan(expected, signal.get("core_calibration"))
                or signal.get("core_calibration_text") != text):
            raise RuntimeError("底仓校准证据、模型目标或展示不符")
