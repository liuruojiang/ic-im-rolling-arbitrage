"""Read-only monthly Put calendar reminders; never selects contracts or records fills."""
import math
import re
from datetime import date, datetime, timedelta
from collections.abc import Callable
from typing import Any

REVISION = "monthly_put_notice_20261016_v2"


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _valid_maintenance_day(execution: date, is_session: Callable[[date], bool] | None) -> bool:
    """Independently verify the monthly node using an explicit session calendar.

    Without a calendar we accept only the unadjusted third Friday. A supplied
    official calendar, rather than a weekday guess, must justify any holiday
    postponement. Calendar failures never produce a maintenance instruction.
    """
    first = execution.replace(day=1)
    candidate = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
    if is_session is None:
        return execution == candidate
    try:
        for _ in range(32):
            if is_session(candidate) is True:
                return execution == candidate
            candidate += timedelta(days=1)
    except Exception:  # A display reminder must fail closed on calendar errors.
        return False
    return False


MONTHLY_FROM = date(2026, 12, 18)
PRICE_EVIDENCE_FROM = date(2026, 12, 21)

# Labels produced by the dated quote readers. A daily-series fallback must
# identify both the chain used for identity and the series used for pricing.
_IC_CHAINS = frozenset((
    "上交所行情接口", "新浪财经期权详报价（上交所回退）",
    "新浪财经期权详报价（收盘合约身份与上交所验证）",
))
_IC_DAILY = frozenset(("Sina", "Eastmoney"))
_CLOSE_SOURCES = {
    "IC": _IC_CHAINS | _IC_DAILY | {
        f"{chain}核验身份、{series}日收盘" for chain in _IC_CHAINS for series in _IC_DAILY
    },
    "IM": frozenset(("中金所官方日行情", "中金所官方", "东方财富")),
}
_OPEN_SOURCES = {
    "510500": frozenset(("Sina:dated_open", "Eastmoney:dated_open")),
    "MO": frozenset(("中金所官方", "中金所官方日行情", "东方财富（新浪逐合约开盘价复核）")),
    "future": frozenset(("中金所官方", "中金所官方日行情", "东方财富", "新浪财经")),
}


def valid_open_evidence(row, day):
    """Validate the serialized print, in addition to native raw-row checks."""
    code = row.get("contract")
    if not isinstance(code, str) or type(row.get("openprice")) not in (int, float):
        return False
    if row.get("kind", "option") == "future" and re.fullmatch(r"(IC|IM)[0-9]{4}", code):
        key = "future"
    elif row.get("kind", "option") == "option" and re.fullmatch(r"(?:510500P[0-9]{4}M[0-9]{5}|MO[0-9]{4}-P-[0-9]+)", code):
        key = "MO" if code.startswith("MO") else "510500"
    else:
        return False
    price, source = row["openprice"], row.get("source")
    return (str(row.get("price_day")) == day.isoformat()
            and isinstance(source, str) and source in _OPEN_SOURCES[key]
            and math.isfinite(price) and price > 0
            and set(row) <= {"contract", "security_id", "kind", "price_day", "openprice", "source"})


def valid_monthly_quote(product, row, day):
    price, source = row.get("close"), row.get("source")
    if (not isinstance(source, str) or not source.strip()
            or type(price) not in (int, float) or not math.isfinite(price) or price <= 0):
        return False
    if day < PRICE_EVIDENCE_FROM:
        return _day(row.get("day")) == day
    return (row.get("day") == day.isoformat() and source in _CLOSE_SOURCES[product]
            and set(row) == {"contract", "security_id", "day", "source", "close"})


def _next_session(day, is_session):
    for offset in range(1, 33):
        candidate = day + timedelta(days=offset)
        if (is_session(candidate) is True if is_session else candidate.weekday() < 5):
            return candidate
    raise ValueError("月度Put缺少下一交易日")


def _check_legs(product, legs, signal=None):
    if not isinstance(legs, dict) or set(legs) != {"core", "momentum"}:
        raise ValueError("月度Put核心或动量信息缺失")
    for name, leg in legs.items():
        qty, code, sid = leg["qty"], leg["contract"], leg.get("security_id")
        if (type(qty) not in (int, float) or not math.isfinite(qty) or qty < 0
                or (product == "IC" and int(qty) != qty)):
            raise ValueError("月度Put数量非法")
        if qty:
            if product == "IC":
                if not re.fullmatch(r"510500P[0-9]{4}M[0-9]{5}", str(code)) or not re.fullmatch(r"[0-9]{8}", str(sid)):
                    raise ValueError("月度Put证券身份非法")
            elif not re.fullmatch(r"MO[0-9]{4}-P-[0-9]+", str(code)) or sid is not None:
                raise ValueError("月度Put合约非法")
        if signal is not None:
            if product == "IC":
                field = "v14_core_put" if name == "core" and signal.get("v14_settlement_pending") else "put_target"
                target = signal[f"put_target_{name}_qty"]
                identity = (signal.get(field + "_contract"), str(signal.get(field + "_security_id")))
            else:
                target = signal[f"{name}_put_target_qty_normalized"]
                identity = (signal.get(f"{name}_put_target_contract"), None)
            if target != qty or (qty and identity != (code, sid)):
                raise ValueError("月度Put合约或数量与选约目标不符")


def _check_plan(product, signal, day, is_session, *, strict):
    event = signal.get("monthly_put_close_event")
    locked = signal.get("monthly_put_locked")
    plan = signal.get("monthly_put_plan")
    reference = signal.get("monthly_put_reference")
    fields = sum(x is not None for x in (event, locked, plan, reference))
    decision = _valid_maintenance_day(day, is_session)
    confirmed = signal.get("close_confirmed")
    if fields == 0:
        if strict:
            previous = day - timedelta(days=1)
            while previous >= MONTHLY_FROM and not is_session(previous):
                previous -= timedelta(days=1)
            if (decision or signal.get("option_monthly_reset_due")
                    or previous >= MONTHLY_FROM and _valid_maintenance_day(previous, is_session)):
                raise ValueError("缺少月度Put参考或锁定证据")
        return
    if fields != 1:
        raise ValueError("月度Put阶段冲突")
    if not decision and signal.get("option_monthly_reset_due"):
        raise ValueError("非选约日出现月度Put重置")
    if decision:
        node = signal.get("option_monthly_reset_execution_date" if product == "IC" else "put_monthly_reset_execution_date")
        if _day(node) != day or (strict and signal.get("option_monthly_reset_due") is not True):
            raise ValueError("月度Put选约日不符")
        if _day(signal.get("next_trade_date")) != _next_session(day, is_session):
            raise ValueError("月度Put执行日错误")
        if confirmed is False and reference is not None:
            _check_legs(product, reference, signal)
            return
        if confirmed is not True or plan is None:
            raise ValueError("月度Put未在收盘锁定")
    else:
        if (event is not None and confirmed is not True) or (locked is not None and confirmed is True):
            raise ValueError("月度Put执行阶段错误")
        plan = event["plan"] if event is not None else locked
    if not isinstance(plan, dict) or plan.get("revision") != "monthly_put_next_close_20261218_v1":
        raise ValueError("月度Put版本不符")
    d, e = _day(plan["decision"]), _day(plan["execution"])
    if (not d or d < MONTHLY_FROM or plan["product"] != product or not _valid_maintenance_day(d, is_session)
            or e != _next_session(d, is_session) or day != (d if decision else e)):
        raise ValueError("月度Put锁定日或执行日不符")
    if any(leg["qty"] == 0 and (leg.get("contract") or leg.get("security_id"))
           for side in ("old", "new") for leg in plan[side].values()):
        raise ValueError("月度Put零仓位残留合约")
    _check_legs(product, plan["old"])
    _check_legs(product, plan["new"], signal if decision else None)
    if strict:
        held = plan["new" if event is not None else "old"]
        for leg, row in held.items():
            if product == "IC":
                name = "v14_core_put_current_contract" if leg == "core" else "put_current_contract"
                qty = f"put_current_{leg}_qty"
            else:
                name = f"{leg}_put_current_contract"
                qty = f"{leg}_put_current_qty_normalized"
            expected_qty = row["qty"]
            if locked and product == "IM" and leg == "core":
                for opening in signal.get("v14_opening_events", []):
                    if opening.get("kind") == "short_put" and opening.get("status") == "confirmed_open_research_price":
                        expected_qty = opening["plan"].get("monthly_cap_open_qty", expected_qty)
            if qty in signal and (signal[qty] != expected_qty or expected_qty and signal.get(name) != row["contract"]):
                raise ValueError("月度Put当期持仓与计划不一致")
    if event is not None:
        expected = {(leg["contract"], leg.get("security_id")) for side in ("old", "new")
                    for leg in plan[side].values() if leg["qty"] > 0}
        if event.get("phase") != "close" or not isinstance(event.get("prices"), list):
            raise ValueError("月度Put无收盘证据")
        for row in event["prices"]:
            key = row["contract"], row.get("security_id")
            if key not in expected or not valid_monthly_quote(product, row, day):
                raise ValueError("月度Put收盘报价错误")
            expected.remove(key)
        if expected:
            raise ValueError("月度Put收盘报价缺失")


def validate_monthly(product, signal, is_session):
    day = _day(signal.get("market_date"))
    if day and day >= MONTHLY_FROM:
        try:
            _check_plan(product, signal, day, is_session, strict=True)
        except (KeyError, TypeError, AttributeError, OverflowError) as exc:
            raise ValueError("月度Put证据非法") from exc


def _leg_text(product, legs):
    if not isinstance(legs, dict):
        return "合约及数量待核验"
    parts = []
    for key, label in (("core", "核心"), ("momentum", "动量")):
        item = legs.get(key) or {}
        qty = item.get("qty")
        if qty == 0:
            parts.append(f"{label} 0 张")
        elif item.get("contract") and isinstance(qty, (int, float)) and qty > 0:
            sid = f"（{item['security_id']}）" if item.get("security_id") else ""
            parts.append(f"{label} {item['contract']}{sid} × {qty:g} 张")
        else:
            parts.append(f"{label}待核验")
    return ("规范化口径，" if product == "IM" else "") + "，".join(parts)


def _deferred(product, signal, day, node, preview, historical, is_session):
    event = signal.get("monthly_put_close_event") or {}
    plan = event.get("plan") or signal.get("monthly_put_locked") or signal.get("monthly_put_plan")
    confirmed = signal.get("close_confirmed")
    title = ("历史模型补录，" if historical else "") + product + " 月度Put"
    if plan:
        d, e = _day(plan.get("decision")), _day(plan.get("execution"))
        if not d or not e or d < MONTHLY_FROM or d >= e or day not in (d, e) or plan.get("product") != product:
            return ""
        if not _valid_maintenance_day(d, is_session):
            return ""
        if day == e:
            action = "收盘已按锁定计划完成模型换仓" if event and confirmed else "收盘执行，执行前保留原仓"
            if event and confirmed and plan["old"] == plan["new"]:
                action = "收盘已完成月度模型核验，合约和数量未变"
        else:
            action = "收盘执行，选约日不换仓"
        cap = (signal.get("v14_short_put_open_pending") or {}).get("monthly_cap_open_qty")
        for opening in (signal.get("v14_opening_events") or []):
            if opening.get("kind") == "short_put":
                cap = opening["plan"].get("monthly_cap_open_qty", cap)
        note = ""
        if cap is not None and product == "IM":
            note = (f"{e} 卖Put开盘事件须先按上限将原核心保护减至规范化 {cap:g} 张，再按收盘计划处理。")
            if day == e and not event:
                action = "收盘执行"
        if day == e and not event:
            note += "本日盘中表格的下一交易日预估仍按换仓前持仓计算，不能替代本日收盘锁定目标。"
        return (f"**{title} · {d} 收盘已锁定，{e} {action}。**\n\n"
                f"{note}选约时原仓为{_leg_text(product, plan['old'])}。锁定目标为{_leg_text(product, plan['new'])}。"
                "执行日不重新选约。仅为模型记录，不代表账户成交。")
    if node and node >= MONTHLY_FROM and day > node and _valid_maintenance_day(node, is_session) and day == _next_session(node, is_session):
        return f"**{title} · 执行日缺少可核验的锁定计划或收盘记录，换仓状态待核验。**"
    if not node or node < MONTHLY_FROM or not _valid_maintenance_day(node, is_session):
        return ""
    if confirmed and preview and node == _next_session(day, is_session) == _day(signal.get("next_trade_date")):
        return f"**{title} · {node} 收盘锁定合约和数量，下一共同交易日收盘执行。**"
    if day != node:
        return ""
    if confirmed:
        return f"**{title} · 收盘锁定计划待核验。**"
    if not signal.get("monthly_put_reference"):
        return f"**{title} · 盘中参考合约及数量待核验，未锁定。**"
    target = _leg_text(product, signal.get("monthly_put_reference"))
    e = _day(signal.get("next_trade_date"))
    when = str(e) if e and e == _next_session(day, is_session) else "下一共同交易日"
    return (f"**{title} · 盘中参考换仓合约（未锁定）**　{target}。"
            f"{day} 收盘确定合约和数量，当日不换仓。{when} 收盘执行，执行前保留原仓。")


def reminder(product: str, signal: dict[str, Any], *, signal_day: Any = None,
             is_session: Callable[[date], bool] | None = None,
             historical: bool = False) -> str:
    """Use the producer's actual maintenance/next-session dates, not weekday guesses.

    A calendar reminder survives HOLD/zero targets or partial grid publication.
    It applies to monthly bought-Put maintenance, not short-Put decay/settlement.
    """
    if product not in {"IC", "IM"}:
        return ""
    day = _day(signal.get("market_date", signal_day))
    if signal_day is not None and day != _day(signal_day):
        return ""
    execution = _day(signal.get("put_monthly_reset_execution_date") if product == "IM"
                     else signal.get("option_monthly_reset_execution_date"))
    if day is None:
        return ""
    preview = signal.get("put_monthly_reset_preview") if product == "IM" else signal.get("option_monthly_reset_preview")
    historical = historical is True or signal.get("signal_generation_timing") == "retrospective_replay"
    if day >= MONTHLY_FROM:
        try:
            _check_plan(product, signal, day, is_session, strict=False)
            return _deferred(product, signal, day, execution, preview, historical, is_session)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            return ""
    if execution is None or not _valid_maintenance_day(execution, is_session):
        return ""
    if (signal.get("close_confirmed") is True and preview is True
            and execution == _day(signal.get("next_trade_date"))) and execution > day:
        relative = "明日" if execution == day + timedelta(days=1) else "下一交易日"
        when = f"信号日下一交易日（{execution}）" if historical else f"{relative}（{execution}）"
    elif execution == day and signal.get("close_confirmed") is False:
        when = f"信号日当日（{execution}）" if historical else f"今日（{execution}）"
    else:
        return ""
    prefix = "历史日历复核，非原日已发布提醒：" if historical else ""
    return (
        f"**⚠️ {prefix}{product} 月度Put展期换仓提醒：{when}为维护日，"
        f"需在 {execution} 当天收盘完成换仓，不顺延至下一交易日开盘。**\n\n"
        "具体换仓合约及数量需由用户在维护日盘尾按当时行情和策略配置自行计算判断；"
        "本提醒不提前锁定新合约，盘中候选仍须盘尾复核。"
        "对应Put配置为零时核对无需换仓，不因日历提醒新增仓位。"
        "即使常规仓位显示HOLD，也须单独核对这项月度维护。"
        "这是研究规则的日历提醒，不代表已换仓或账户成交。"
    )


def reminders(signals: dict[str, Any], *, signal_day: Any = None,
              is_session: Callable[[date], bool] | None = None,
              historical: bool = False) -> list[str]:
    return [notice for product in ("IC", "IM")
            if (notice := reminder(product, signals.get(product, {}), signal_day=signal_day,
                                   is_session=is_session, historical=historical))]
