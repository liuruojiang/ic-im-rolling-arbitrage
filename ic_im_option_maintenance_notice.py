"""Read-only monthly Put calendar reminders; never selects contracts or records fills."""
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
        else:
            action = "收盘执行，选约日不换仓"
        return (f"**{title} · {d} 收盘已锁定，{e} {action}。**\n\n"
                f"原仓为{_leg_text(product, plan['old'])}。锁定目标为{_leg_text(product, plan['new'])}。"
                "执行日不重新选约。仅为模型记录，不代表账户成交。")
    if not node or node < MONTHLY_FROM or not _valid_maintenance_day(node, is_session):
        return ""
    if confirmed and preview and day < node and node == _day(signal.get("next_trade_date")):
        return f"**{title} · {node} 收盘锁定合约和数量，下一共同交易日收盘执行。**"
    if day != node:
        return ""
    if confirmed:
        return f"**{title} · 收盘锁定计划待核验。**"
    target = _leg_text(product, signal.get("monthly_put_reference"))
    e = _day(signal.get("next_trade_date"))
    when = str(e) if e and e > day else "下一共同交易日"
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
    if day >= MONTHLY_FROM or (execution and execution >= MONTHLY_FROM):
        return _deferred(product, signal, day, execution, preview, historical, is_session)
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
