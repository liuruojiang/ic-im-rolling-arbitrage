"""Causal opening projections; no filesystem, network or account execution."""
from __future__ import annotations

import math
import re
from copy import deepcopy
from datetime import date
from typing import Any

import ic_im_option_maintenance_notice as maintenance

REVISION = "put_execution_order_and_short_basis_20261016_v1"
EFFECTIVE_DATE = date(2026, 10, 16)
OPEN_EVIDENCE_REVISION = "put_open_evidence_retry_20261021_v1"
OPEN_EVIDENCE_EFFECTIVE_DATE = date(2026, 10, 21)
RETRY_OPEN_STATUS = "awaiting_retry_open_evidence"


def require_resolved_held_identity(product: str, value: dict) -> None:
    """A known failed holding-identity check cannot become a new target/write."""
    if product == "IC" and value.get("v14_held_put_identity_status") == "unverified":
        raise RuntimeError("unresolved held Put identity; preserve anchor and retry verified evidence")


def require_supported_ic_contracts(product: str, value: dict) -> None:
    """Do not infer adjusted strike/contract unit from a trading-code suffix.

    Standard new openings remain supported. A holdings need official dated
    contract master data before the current M-only sizing engine can use them.
    Frozen records remain readable; this gate is only for new calculations.
    """
    if product != "IC":
        return
    for key in ("v14_core_put_contract", "post_put_contract", "put_current_contract",
                "put_target_contract", "v14_short_put_contract", "v14_profit_old_contract",
                "v14_profit_reentry_contract"):
        if re.fullmatch(r"510500P\d{4}A\d{5}", str(value.get(key) or "")):
            raise RuntimeError("IC adjusted contract master and multiplier unavailable; preserve held A identity")
    for name in ("v14_ordinary_put_pending", "v14_short_put_open_pending"):
        plan = value.get(name)
        if not isinstance(plan, dict):
            continue
        contracts = [plan.get("new_contract")]
        for leg in (plan.get("legs") or {}).values():
            contracts.extend([leg.get("old_contract"), leg.get("new_contract")])
        contracts.extend(row.get("contract") for row in plan.get("required_quotes") or [])
        if any(re.fullmatch(r"510500P\d{4}A\d{5}", str(c or "")) for c in contracts):
            raise RuntimeError("IC adjusted contract master and multiplier unavailable; preserve original plan")


def require_resolved_opening_evidence(signal: dict) -> None:
    """Unverified inputs cannot become new targets or a persisted close.

    This guard concerns new computation, not reading frozen ledger records.
    A transient failure is not an authoritative no-fill decision.
    """
    statuses = [signal.get("v14_ordinary_put_open_status")]
    for event in signal.get("v14_opening_events") or []:
        statuses.append(event.get("status"))
    if RETRY_OPEN_STATUS in statuses:
        raise RuntimeError("unresolved opening evidence: preserve the exact original plan and retry")


def require_due_openings(product: str, anchor: dict, signal: dict, day: date,
                         monthly_priority: bool) -> None:
    """Independent new-write check, including omitted/forged closed outcomes."""
    require_resolved_opening_evidence(signal)
    if day < OPEN_EVIDENCE_EFFECTIVE_DATE:
        return
    ordinary = anchor.get("v14_ordinary_put_pending")
    if (ordinary and as_day(ordinary["execution_day"]) <= day
            and (not monthly_priority or ordinary.get("seller_cap_before_monthly") is True)):
        if (signal.get("v14_ordinary_put_open_status") != "confirmed_open_research_price"
                or not same_plan(signal.get("v14_ordinary_put_open_plan"), ordinary)):
            raise RuntimeError(f"{product} unresolved opening evidence: ordinary Put plan is still due")
    due = {}
    if (anchor.get("v14_profit_pending") and anchor.get("v14_profit_execution_day")
            and as_day(anchor["v14_profit_execution_day"]) < day):
        raise RuntimeError(f"{product} unresolved opening evidence: replay the original 3x execution day")
    short = anchor.get("v14_short_put_open_pending")
    if short and as_day(short["execution_day"]) <= day:
        due["short_put"] = short
    profit = profit_plan(product, anchor, day)
    if profit and not monthly_priority:
        due["profit3x"] = profit
    events = signal.get("v14_opening_events") or []
    for kind, plan in due.items():
        matches = [event for event in events if event.get("kind") == kind]
        if (len(matches) != 1 or matches[0].get("status") != "confirmed_open_research_price"
                or not same_plan(matches[0].get("plan"), plan)):
            raise RuntimeError(f"{product} unresolved opening evidence: {kind} plan is still due")


def as_day(value: Any) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def same_plan(left: Any, right: Any) -> bool:
    def normalize(value):
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, dict):
            return {k: normalize(v) for k, v in value.items()}
        if isinstance(value, list):
            return [normalize(v) for v in value]
        return value
    return normalize(left) == normalize(right)


def active(day: Any) -> bool:
    return as_day(day) >= EFFECTIVE_DATE


def checked_prices(plan: dict, prices: list[dict], day: date) -> dict[tuple, float]:
    if as_day(plan["execution_day"]) != day:
        raise RuntimeError("Put opening evidence is not on the committed execution day")
    expected = {(r["contract"], r.get("security_id"), r.get("kind", "option"))
                for r in plan["required_quotes"]}
    result = {}
    for row in prices:
        if day >= maintenance.PRICE_EVIDENCE_FROM and not maintenance.valid_open_evidence(row, day):
            raise RuntimeError("Put opening price or dated source is invalid")
        key = (row["contract"], row.get("security_id"), row.get("kind", "option"))
        if "monthly_cap_open_qty" in plan and (
                isinstance(row.get("openprice"), bool) or not isinstance(row.get("openprice"), (int, float))
                or not isinstance(row.get("source"), str)):
            raise RuntimeError("Monthly seller cap opening requires numeric prices and source labels")
        price = float(row["openprice"])
        if (key in result or as_day(row["price_day"]) != day
                or not math.isfinite(price) or price <= 0
                or not str(row.get("source") or "").strip()):
            raise RuntimeError("Put opening evidence is duplicate, undated or invalid")
        result[key] = price
    if set(result) != expected:
        raise RuntimeError("Put opening evidence does not match every committed leg")
    return result


def short_plan(product: str, signal: dict, anchor: dict, target: dict, action: str) -> dict:
    contract = target["v14_short_put_contract"]
    # A calendar roll completed at T close changes the future exited at T+1
    # open. Keep the pre-close snapshot intact for independent ledger binding.
    close_core = signal.get("core_eod_contract") or anchor.get("post_core_contract") or signal.get("core_current")
    required = [dict(contract=contract, security_id=target.get("v14_short_put_security_id"), kind="option")]
    cap_open = None
    if action == "ROLL_SHORT_PUT":
        required.append(dict(contract=anchor["v14_short_put_contract"],
                             security_id=anchor.get("v14_short_put_security_id"), kind="option"))
    else:
        # The fixed future and its protective Put leave together with entry.
        future = close_core
        if not future:
            raise RuntimeError("Short-Put opening plan lacks the held fixed future")
        required.append(dict(contract=future, security_id=None, kind="future"))
        qty = float(anchor.get("v14_core_put_qty", 0) if product == "IC" else
                    anchor.get("verified_core_put_qty_normalized", 0))
        core = anchor.get("v14_core_put_contract") if product == "IC" else anchor.get("post_core_put_contract")
        # FIX12 tracks any core-Put resize as an independent ordinary plan.
        # Both plans still need their own verified prices on the same opening.
        import ic_im_v1_4_policy as policy

        if (product == "IM" and as_day(signal["market_date"]) >= MONTHLY_FROM
                and signal.get("option_monthly_reset_due") is True
                and qty > float(target["v14_short_put_qty_normalized"])):
            # The Friday selection does not replace the old hedge until Monday
            # close. Only the excess on the old contract exits with seller entry.
            cap_open = float(target["v14_short_put_qty_normalized"])
        if cap_open is not None or (qty > 0 and not policy.fix12_active(signal["market_date"])):
            if not core:
                raise RuntimeError("Short-Put plan lacks the protective core identity")
            required.append(dict(contract=core, security_id=anchor.get("v14_core_put_security_id")
                                 if product == "IC" else None, kind="option"))
    required = list({(r["contract"], r["security_id"], r["kind"]): r for r in required}.values())
    previous = deepcopy(anchor)
    previous["v14_short_put_open_pending"] = None
    ordinary = previous.get("v14_ordinary_put_pending")
    if ordinary and as_day(ordinary["execution_day"]) <= as_day(signal["market_date"]):
        previous["v14_ordinary_put_pending"] = None
    return dict(product=product, signal_day=signal["market_date"], execution_day=signal["next_trade_date"],
                core_eod_contract=close_core,
                action=action, new_contract=contract, new_security_id=target.get("v14_short_put_security_id"),
                new_qty=float(target["v14_short_put_qty_normalized"]),
                signal_premium=float(target["v14_short_put_entry_premium"]),
                required_quotes=required, previous_anchor=previous, execution_revision=REVISION,
                **({"monthly_cap_open_qty": cap_open} if cap_open is not None else {}))


def project_short_open(product: str, anchor: dict, event: dict, day: date) -> dict:
    plan = anchor.get("v14_short_put_open_pending")
    if not plan or not same_plan(event.get("plan"), plan) or plan.get("product") != product:
        raise RuntimeError("Short-Put opening event differs from the persisted plan")
    if event["status"] == RETRY_OPEN_STATUS:
        if day < as_day(plan["execution_day"]):
            raise RuntimeError("Pending opening evidence has the wrong execution day")
        return deepcopy(anchor)
    if event["status"] == "awaiting_execution_day":
        if day >= as_day(plan["execution_day"]):
            raise RuntimeError("An opening due today cannot be marked as awaiting a future day")
        return deepcopy(anchor)
    if event["status"] != "confirmed_open_research_price":
        if event["status"] not in {"closed_missing_open_price", "closed_missed_execution_day"}:
            raise RuntimeError("Unknown short-Put opening outcome")
        if ((event["status"] == "closed_missing_open_price" and day != as_day(plan["execution_day"]))
                or (event["status"] == "closed_missed_execution_day" and day <= as_day(plan["execution_day"]))):
            raise RuntimeError("Short-Put closed opening status has the wrong day")
        result = deepcopy(plan["previous_anchor"])
        # Preserve an independently confirmed ordinary momentum opening.
        for key in anchor:
            if (("momentum" in key or "grid" in key) and not key.startswith("v14_")) or key in {"last_verified_day", "post_core_contract"}:
                result[key] = deepcopy(anchor[key])
        result["v14_short_put_open_pending"] = None
        for key, value in list(result.items()):
            if (key.endswith("_day") or key.endswith("_expiry")) and isinstance(value, str) and value:
                result[key] = as_day(value)
        if product == "IC":
            total = float(result.get("verified_core_put_qty", 0)) + float(result.get("verified_momentum_put_qty", 0))
            result.update(post_put_qty=total, verified_put_qty_normalized=total,
                          verified_total_put_delta=float(result.get("verified_core_put_delta", 0))+
                          float(result.get("verified_momentum_put_delta", 0)))
        else:
            total = float(result.get("verified_core_put_qty_normalized", 0)) + float(result.get("verified_momentum_put_qty_normalized", 0))
            result.update(verified_total_put_qty_normalized=total, verified_put_qty_normalized=total,
                          post_put_equivalent_units=.5*total)
        return result
    prices = checked_prices(plan, event["prices"], day)
    result = deepcopy(anchor)
    if product == "IM":
        import ic_im_v1_4_policy as policy

        if (policy.fix12_active(plan["signal_day"])
                and float(anchor.get("verified_core_put_qty_normalized", 0.)) > float(plan["new_qty"])):
            frozen = (anchor.get("monthly_put_pending") or {}).get("plan") or {}
            qty = float(plan["new_qty"])
            old = anchor.get("post_core_put_contract")
            if (plan.get("monthly_cap_open_qty") != qty or plan["action"] != "ENTER_SHORT_PUT"
                    or (old, None, "option") not in prices or frozen.get("execution") != str(day)
                    or frozen.get("decision") != str(plan["signal_day"])
                    or frozen.get("old") != monthly_legs("IM", anchor)
                    or frozen["new"]["core"]["qty"] > qty):
                raise RuntimeError("Short-Put opening requires its synchronized core-Put cap reduction")
            total = qty + float(anchor["verified_momentum_put_qty_normalized"])
            result.update(verified_core_put_qty_normalized=qty, post_core_put_equivalent_units=.5 * qty,
                          verified_total_put_qty_normalized=total, verified_put_qty_normalized=total,
                          post_put_equivalent_units=.5 * total)
    result["v14_short_put_entry_premium"] = prices[(plan["new_contract"], plan.get("new_security_id"), "option")]
    result["v14_short_put_entry_price_day"] = day
    result["v14_short_put_cost_basis"] = "confirmed_dated_open"
    result["v14_short_put_open_pending"] = None
    return result


def profit_plan(product: str, anchor: dict, day: date) -> dict | None:
    if not anchor.get("v14_profit_pending") or not anchor.get("v14_profit_execution_day"):
        return None
    if as_day(anchor["v14_profit_execution_day"]) != day:
        return None
    trigger = as_day(anchor["v14_profit_trigger_day"])
    if trigger < date(2026, 9, 28):
        return None
    required = [dict(contract=anchor[f"v14_profit_{side}_contract"],
                     security_id=anchor.get(f"v14_profit_{side}_security_id") if product == "IC" else None,
                     kind="option") for side in ("old", "reentry")]
    required = list({(r["contract"], r["security_id"], r["kind"]): r for r in required}.values())
    plan = dict(product=product, signal_day=trigger, execution_day=day,
                old_contract=anchor["v14_profit_old_contract"], old_qty=float(anchor["v14_profit_old_qty"]),
                new_contract=anchor["v14_profit_reentry_contract"],
                new_security_id=anchor.get("v14_profit_reentry_security_id") if product == "IC" else None,
                old_security_id=anchor.get("v14_profit_old_security_id") if product == "IC" else None,
                new_qty=float(anchor["v14_profit_reentry_qty"]), required_quotes=required)
    if product == "IM":
        import ic_im_v1_4_policy as policy

        if policy.IM_PROFIT_REENTRY_PARENT in anchor:
            plan["parent_puts"] = anchor[policy.IM_PROFIT_REENTRY_PARENT]
    return plan


def project_profit_open(product: str, anchor: dict, event: dict, day: date) -> dict:
    plan = profit_plan(product, anchor, day)
    if plan is None or not same_plan(plan, event.get("plan")) or event.get("status") != "confirmed_open_research_price":
        raise RuntimeError("3x opening event is not the prior close's committed plan")
    import ic_im_v1_4_policy as policy

    if policy.fix12_active(plan["signal_day"]):
        held_contract, held_security, held_qty = policy.profit_core_reference(product, anchor, anchor)
        if (held_contract != plan["old_contract"] or held_security != plan["old_security_id"]
                or not math.isclose(held_qty, plan["old_qty"], rel_tol=0., abs_tol=1e-12)):
            raise RuntimeError("3x opening plan does not match the verified held core Put")
    prices = checked_prices(plan, event["prices"], day)
    result = deepcopy(anchor)
    qty = plan["new_qty"]
    if not math.isfinite(qty) or qty <= 0 or (product == "IC" and not qty.is_integer()):
        raise RuntimeError("3x committed quantity is invalid")
    if product == "IC":
        mom = float(result.get("verified_momentum_put_qty", 0))
        result.update(v14_core_put_contract=plan["new_contract"],
                      v14_core_put_security_id=plan["new_security_id"], v14_core_put_qty=int(qty),
                      verified_core_put_qty=int(qty), post_put_qty=qty+mom, verified_put_qty_normalized=qty+mom)
    else:
        mom = float(result.get("verified_momentum_put_qty_normalized", 0))
        result.update(post_put_contract=plan["new_contract"], post_core_put_contract=plan["new_contract"],
                      verified_core_put_qty_normalized=qty, verified_put_qty_normalized=qty+mom,
                      verified_total_put_qty_normalized=qty+mom, verified_parent_puts=int(2*qty),
                      post_core_put_equivalent_units=.5*qty, post_put_equivalent_units=.5*(qty+mom))
    if product == "IM" and policy.fix12_active(plan["signal_day"]):
        if anchor.get("v14_route_state") == "short_put" and qty > float(anchor["v14_short_put_qty_normalized"]):
            raise RuntimeError("3x core Put exceeds the confirmed short-Put position")
        result["verified_parent_puts"] = plan.get("parent_puts", anchor["verified_parent_puts"])
        result.pop(policy.IM_PROFIT_REENTRY_PARENT, None)
    result["v14_core_put_entry_premium"] = prices[(plan["new_contract"], plan.get("new_security_id"), "option")]
    result["v14_core_put_profit3x_eligible"] = True
    result["v14_profit_pending"] = False
    for key in ("v14_profit_trigger_day", "v14_profit_execution_day", "v14_profit_old_contract",
                "v14_profit_old_security_id", "v14_profit_reentry_contract", "v14_profit_reentry_security_id"):
        result[key] = None
    result["v14_profit_old_qty"] = result["v14_profit_reentry_qty"] = 0.0
    return result


WEIGHTED_CORE_FROM = date(2026, 12, 21)


def core_basis(anchor, old, new, price):
    """One verified long-core transition. Full sale/re-entry is projected separately."""
    previous, target = old["qty"], new["qty"]
    if any(isinstance(q, bool) or not math.isfinite(q) or q < 0 for q in (previous, target)):
        raise RuntimeError("核心Put数量非法")
    if not target:
        return None
    if isinstance(price, bool) or not isinstance(price, (float, int)) or not math.isfinite(price) or price <= 0:
        raise RuntimeError("核心Put成交价格非法")
    if not previous or (old["contract"], old["security_id"]) != (new["contract"], new["security_id"]):
        return price
    basis = anchor.get("v14_core_put_entry_premium")
    if (anchor.get("v14_core_put_profit3x_eligible") is not True or isinstance(basis, bool)
            or not isinstance(basis, (float, int)) or not math.isfinite(basis) or basis <= 0):
        raise RuntimeError("连续持仓核心Put缺少已核验成本")
    if target <= previous:
        return basis
    return (previous * basis + (target - previous) * price) / target


def monthly_core_mark(event):
    """The confirmed close is not necessarily the position's moving average."""
    core = event["plan"]["new"]["core"]
    matches = [r["close"] for r in event["prices"]
               if (r["contract"], r.get("security_id")) == (core["contract"], core["security_id"])]
    if len(matches) != 1:
        raise RuntimeError("月度Put核心收盘报价不唯一")
    return matches[0]


MONTHLY_FROM = date(2026, 12, 18)
MONTHLY_REVISION = "monthly_put_next_close_20261218_v1"


def monthly_holdings(product, anchor):
    keys = ("verified_put_qty_normalized", "post_put_contract", "v14_core_put_entry_premium",
            "v14_core_put_profit3x_eligible", "verified_put_monthly_reset_date")
    if product == "IC":
        keys += ("post_put_security_id", "post_put_qty", "verified_core_put_qty", "verified_momentum_put_qty",
                 "verified_core_put_delta", "verified_momentum_put_delta", "verified_total_put_delta",
                 "verified_core_put_driver", "verified_momentum_put_driver", "v14_core_put_contract",
                 "v14_core_put_security_id", "v14_core_put_qty")
    else:
        keys += ("post_core_put_contract", "post_momentum_put_contract", "post_put_equivalent_units",
                 "post_core_put_equivalent_units", "post_momentum_put_equivalent_units",
                 "verified_core_put_qty_normalized", "verified_momentum_put_qty_normalized",
                 "verified_total_put_qty_normalized", "verified_parent_puts")
    return {k: deepcopy(anchor[k]) for k in keys if k in anchor}


def monthly_legs(product, obj, *, target=False):
    legs = {}
    for leg in ("core", "momentum"):
        if product == "IC":
            qty = obj[f"put_target_{leg}_qty" if target else f"verified_{leg}_put_qty"]
            held_core = leg == "core" and (not target or obj.get("v14_settlement_pending"))
            prefix = "v14_core_put" if held_core else ("put_target" if target else "post_put")
            contract, sid = obj.get(prefix+"_contract"), obj.get(prefix+"_security_id")
        else:
            qty = obj[f"{leg}_put_target_qty_normalized" if target else f"verified_{leg}_put_qty_normalized"]
            contract, sid = obj.get(f"{leg}_put_target_contract" if target else f"post_{leg}_put_contract"), None
        if isinstance(qty, bool) or not math.isfinite(float(qty)) or float(qty) < 0:
            raise RuntimeError("月度Put数量非法")
        if product == "IC" and not float(qty).is_integer():
            raise RuntimeError("IC月度Put张数非法")
        if qty:
            if product == "IC" and (not re.fullmatch(r"510500P\d{4}M\d{5}", str(contract))
                                    or not re.fullmatch(r"\d{8}", str(sid))):
                raise RuntimeError("月度510500 Put合约或证券身份缺失")
            if product == "IM" and not re.fullmatch(r"MO\d{4}-P-\d+", str(contract)):
                raise RuntimeError("月度MO Put合约非法")
        legs[leg] = dict(contract=contract if qty else None, security_id=str(sid) if qty and sid else None, qty=float(qty))
    return legs


def monthly_plan(product, anchor, signal):
    day, execution = as_day(signal["market_date"]), as_day(signal["next_trade_date"])
    if (day < MONTHLY_FROM or execution <= day or signal.get("close_confirmed") is not True
            or signal.get("option_monthly_reset_due") is not True or signal.get("v14_ordinary_put_pending")
            or signal.get("v14_profit_pending") or anchor.get("monthly_put_pending")):
        raise RuntimeError("月度Put收盘计划时点或优先级非法")
    return dict(revision=MONTHLY_REVISION, product=product, decision=day.isoformat(), execution=execution.isoformat(),
                old=monthly_legs(product, anchor), new=monthly_legs(product, signal, target=True))


def monthly_symbols(plan):
    return sorted({(row["contract"], row["security_id"]) for side in ("old", "new")
                   for row in plan[side].values() if row["qty"] > 0})


def project_monthly(product, anchor, event, day):
    pending = anchor["monthly_put_pending"]
    plan = pending["plan"]
    expected_old = deepcopy(plan["old"])
    if (product == "IM" and anchor.get("v14_route_state") == "short_put"
            and anchor.get("v14_short_put_cost_basis") == "confirmed_dated_open"
            and str(anchor.get("v14_short_put_entry_price_day")) == str(day)):
        expected_old["core"]["qty"] = min(expected_old["core"]["qty"], float(anchor["v14_short_put_qty_normalized"]))
    if (plan["product"] != product or plan["revision"] != MONTHLY_REVISION or plan["execution"] != str(day)
            or plan["decision"] != str(anchor["last_verified_day"]) or event.get("phase") != "close"
            or not same_plan(plan, event.get("plan")) or monthly_legs(product, anchor) != expected_old):
        raise RuntimeError("月度Put收盘证据与已锁定计划不符")
    prices = {}
    for row in event["prices"]:
        key = row["contract"], row.get("security_id")
        if key in prices or row.get("day") != str(day) or not maintenance.valid_monthly_quote(product, row, day):
            raise RuntimeError("月度Put收盘价格缺失、重复、错日或来源不符")
        prices[key] = float(row["close"])
    if set(prices) != set(monthly_symbols(plan)):
        raise RuntimeError("月度Put旧新腿报价不完整")
    result = deepcopy(anchor)
    result.pop("monthly_put_pending")
    positions = pending["positions"]
    if (monthly_holdings(product, positions) != positions
            or {"verified_put_monthly_reset_date", "v14_core_put_entry_premium",
                "v14_core_put_profit3x_eligible"} & positions.keys()):
        raise RuntimeError("月度Put计划不得覆盖独立路线或成本")
    result.update(deepcopy(positions))
    if monthly_legs(product, result) != plan["new"]:
        raise RuntimeError("月度Put仓位与锁定数量不符")
    core = plan["new"]["core"]
    import ic_im_v1_4_policy as policy
    if core["qty"] and not policy.core_protection_allowed(product, day, anchor):
        raise RuntimeError("月度Put与现行保护路线冲突")
    if (product == "IM" and anchor.get("v14_route_state") == "short_put"
            and core["qty"] > float(anchor["v14_short_put_qty_normalized"])):
        raise RuntimeError("月度Put超过已确认卖方上限")
    if policy.retain_ic_core_pending_settlement(product, day, anchor):
        if core != plan["old"]["core"]:
            raise RuntimeError("结算待证时不得替换IC核心保护")
        result["monthly_put_completed_on"] = str(day)
        return result
    premium = prices.get((core["contract"], core["security_id"]))
    if day >= WEIGHTED_CORE_FROM:
        premium = core_basis(anchor, expected_old["core"], core, premium)
    result.update(v14_core_put_entry_premium=premium,
                  v14_core_put_profit3x_eligible=core["qty"] > 0,
                  verified_put_monthly_reset_date=plan["decision"],
                  monthly_put_completed_on=str(day))
    return result
