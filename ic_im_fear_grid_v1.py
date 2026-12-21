"""Source-paired IC/IM grid rule and public Fear/Greed data provenance."""

from __future__ import annotations

import csv
import copy
import contextvars
from contextlib import contextmanager
import hashlib
import io
import json
import math
import re
from datetime import date, datetime, time, timedelta
from html.parser import HTMLParser
from typing import Any
from zoneinfo import ZoneInfo

import requests


VALUATION_ONLY_FROM = date(2026, 12, 21)
VALUATION_ONLY_REVISION = "icim_valuation_only_20261221_v1"
VALUATION_GRID_NOTE = ("2026-12-21信号日起，IC估值≤0.5进、≥1.0出，IM估值≤0.9进、≥1.7出，"
                       "各0.5倍，区间内保持。收盘确认，下一交易日开盘执行，网格不单独买Put。")
EFFECTIVE_SIGNAL_DATE = date(2026, 10, 8)
INTRADAY_FALLBACK_EFFECTIVE_DATE = date(2026, 10, 14)
INTRADAY_POLICY_REVISION = "ic_im_intraday_fear_previous_session_20261014_v1"
INTRADAY_FALLBACK_STATUS = "intraday_previous_session"
CLOSE_FALLBACK_EFFECTIVE_DATE = date(2026, 10, 14)
CLOSE_POLICY_REVISION = "ic_im_close_fear_previous_session_20261015_v1"
CLOSE_FALLBACK_STATUS = "close_previous_session"
SAME_DAY_REQUIRED_FROM = date(2026, 12, 2)
# Intraday estimates only. Preserve prior policy epochs and all close gates.
INTRADAY_CARRY_FROM = date(2026, 12, 15)
CONFIRMED_PREOPEN = "confirmed_preopen"
EXPIRED_PREOPEN = "expired_preopen_no_trade"
ENTRY_MAX = 25.0
EXIT_MIN = 50.0
GRID_UNITS = 0.5
SOURCE_NONE = "none"
SOURCES = frozenset({SOURCE_NONE, "valuation_only", "fear_only", "both"})
CSV_URL = "https://baifenwei.com/data/fear-greed/fear-greed-full.csv"
PAGE_URL = "https://baifenwei.com/indicator/fear-greed/"
BEIJING = ZoneInfo("Asia/Shanghai")
RULES = {
    "IC": {"entry": 0.5, "exit": 1.0},
    "IM": {"entry": 1.6, "exit": 2.0},
}


def source_for_legacy_units(units: float) -> str:
    """Existing nonzero grid positions were entered by valuation only."""
    if units == 0.0:
        return SOURCE_NONE
    if units == GRID_UNITS:
        return "valuation_only"
    raise ValueError(f"legacy grid units outside fix9 domain: {units}")


def transition(
    product: str, current_units: float, current_source: str,
    valuation_score: float, fear_score: float | None,
    *, rule: dict[str, float] | None = None,
) -> tuple[float, str, str]:
    """Return next-open units, frozen entry source, and transition reason."""
    if product not in RULES:
        raise ValueError(f"unsupported grid product: {product}")
    if current_units not in {0.0, GRID_UNITS} or current_source not in SOURCES:
        raise ValueError("invalid grid holding/source")
    if (current_units == 0.0) != (current_source == SOURCE_NONE):
        raise ValueError("grid units and frozen entry source disagree")
    valuation = float(valuation_score)
    if not math.isfinite(valuation):
        raise ValueError("nonfinite valuation score")
    fear = None if fear_score is None else float(fear_score)
    if fear is not None and (not math.isfinite(fear) or not 0.0 <= fear <= 100.0):
        raise ValueError("invalid Fear/Greed score")

    rule = rule if rule is not None else RULES[product]
    if current_units == 0.0:
        valuation_entry = valuation <= rule["entry"]
        fear_entry = fear is not None and fear <= rule.get("fear_entry", ENTRY_MAX)
        if valuation_entry or fear_entry:
            source = ("both" if valuation_entry and fear_entry else
                      "valuation_only" if valuation_entry else "fear_only")
            return GRID_UNITS, source, f"enter_{source}"
        return 0.0, SOURCE_NONE, "hold_flat"

    valuation_exit = current_source in {"valuation_only", "both"} and valuation >= rule["exit"]
    fear_exit = current_source in {"fear_only", "both"} and fear is not None and fear >= rule.get("fear_exit", EXIT_MIN)
    if valuation_exit or fear_exit:
        reason = "both" if valuation_exit and fear_exit else "valuation" if valuation_exit else "fear"
        return 0.0, SOURCE_NONE, f"exit_{reason}"
    return GRID_UNITS, current_source, "hold_grid"


def valuation_rule(product: str) -> dict[str, float]:
    entry, exit_score = {"IC": (.5, 1.), "IM": (.9, 1.7)}[product]
    return {"entry": entry, "exit": exit_score, "units": GRID_UNITS}


def valuation_transition(product: str, current: float, source: str, score: float) -> tuple[float, str, str]:
    if (isinstance(current, bool) or not isinstance(current, (int, float))
            or source != source_for_legacy_units(current)
            or isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score)):
        raise ValueError("纯估值网格缺少合法估值分或已核验持仓来源")
    rule = valuation_rule(product)
    if not current and score <= rule["entry"]:
        return GRID_UNITS, "valuation_only", "enter_valuation_only"
    if current and score >= rule["exit"]:
        return 0., SOURCE_NONE, "exit_valuation"
    return current, source, "hold_grid" if current else "hold_flat"


def validate_valuation_signal(signal: dict[str, Any], product: str) -> None:
    """Validate a post-cutover signal independently of legacy data feeds."""
    day = date.fromisoformat(str(signal["market_date"])[:10])
    if (day < VALUATION_ONLY_FROM or product not in ("IC", "IM") or signal.get("product") != product
            or signal.get("grid_policy_revision") != VALUATION_ONLY_REVISION
            or signal.get("grid_policy") != valuation_rule(product)
            or any(type(v) not in (int, float) for v in signal["grid_policy"].values())
            or any(k.startswith(("fear_", "jiu_", "pending_fear_", "grid_decision_", "grid_pending_",
                                 "reference_grid_", "reference_total_units_", "grid_unconfirmed_")) for k in signal)):
        raise RuntimeError(f"{product}纯估值网格规则或字段错误")
    # A missing list is normal. Explicit null/false or another empty container
    # cannot stand in for the producer's list of missing components.
    missing = signal.get("incomplete_components", [])
    if (signal.get("signal_complete") is not True
            or signal.get("persistence_eligible") is not signal.get("close_confirmed")
            or signal.get("total_units_target_confirmed", True) is not True
            or signal.get("signal_completeness", "complete") != "complete"
            or not isinstance(missing, list) or missing
            or signal.get("diagnostic_only", False) is not False
            or signal.get("calendar_provisional", False) is not False
            or signal.get("v14_action") == "HOLD_FAIL_CLOSED"
            or signal.get("input_evidence_status", "complete") != "complete"):
        raise RuntimeError(f"{product}纯估值信号或期货合计目标未完整确认")
    evidence = signal.get("valuation_provenance")
    if (not isinstance(evidence, dict) or evidence.get("market_date") != str(day)
            or evidence.get("revision") != "legulegu_daily_v1"
            or not isinstance(evidence.get("reason"), str) or not evidence["reason"].strip()
            or evidence.get("mode") not in ("vip_actual", "proxy")
            or (evidence["mode"] == "vip_actual" and (
                evidence.get("real_data_date") != str(day)
                or not isinstance(evidence.get("snapshot_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", evidence["snapshot_sha256"])))
            or (evidence["mode"] == "proxy" and (
                evidence.get("proxy_anchor_date") != "2026-08-14"
                or {"snapshot_sha256", "fetched_at"} & evidence.keys()))):
        raise RuntimeError(f"{product}纯估值网格缺少当日估值依据")
    try:
        current = signal.get("grid_current")
        target, source, reason = valuation_transition(
            product, current, signal.get("grid_entry_source_current"), signal.get("score"))
        start, end = (datetime.fromisoformat(str(signal.get(k))) for k in
                      ("signal_calculation_started_at", "signal_generated_at"))
    except (ValueError, TypeError, KeyError) as exc:
        raise RuntimeError(f"{product}纯估值网格或计算时钟非法") from exc
    action = "ADD_GRID" if target > current else "EXIT_GRID" if target < current else "HOLD"
    if (type(signal.get("grid_target")) not in (int, float) or signal["grid_target"] != target
            or signal.get("grid_entry_source_target") != source or signal.get("grid_action") != action
            or signal.get("grid_transition_reason") != reason
            or signal.get("grid_target_confirmed", True) is not True):
        raise RuntimeError(f"{product}纯估值网格与当日分数或仓位不符")
    if (not start.tzinfo or not end.tzinfo or not start <= end <= _validation_clock()
            or start.astimezone(BEIJING).date() < day or type(signal.get("close_confirmed")) is not bool):
        raise RuntimeError(f"{product}纯估值网格缺少有效的计算时钟")
    start, end = start.astimezone(BEIJING), end.astimezone(BEIJING)
    if evidence["mode"] == "vip_actual":
        try:
            fetched = datetime.fromisoformat(evidence["fetched_at"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("VIP估值缺少抓取时点") from exc
        # The producer serializes the calculation clock to seconds, the snapshot to microseconds.
        if (not signal["close_confirmed"] or fetched.utcoffset() is None
                or fetched < datetime.combine(day, time(15), BEIJING)
                or fetched.replace(microsecond=0) > start):
            raise RuntimeError("VIP估值必须在收盘后且不晚于信号计算时点")
    timing = signal.get("signal_generation_timing")
    if signal["close_confirmed"]:
        if (start < datetime.combine(day, time(15), BEIJING)
                or timing not in {"close_confirmed", "retrospective_replay"}
                or (end.date() > day and timing != "retrospective_replay")):
            raise RuntimeError("纯估值收盘与历史回放时钟不符")
    elif (timing != "intraday_hypothetical_if_now_close"
          or not all(_continuous_session(t, day) for t in (start, end))):
        raise RuntimeError("纯估值盘中时钟不符")


def previous_exchange_session(signal_day: date) -> date:
    """Reuse the formal calendar, including its fail-closed coverage boundary."""
    # The strategy imports this module; resolve its calendar only at call time.
    import poe_ic_im_mainline_v1_4_bot as strategy

    strategy._require_official_exchange_calendar(signal_day, "恐慌盘中沿用日历")
    if not strategy._is_exchange_trading_day(signal_day):
        raise RuntimeError("恐慌盘中沿用的信号日不是交易日")
    prior = signal_day - timedelta(days=1)
    strategy._require_official_exchange_calendar(prior, "恐慌上一交易日日历")
    return strategy._roll_backward_exchange_day(prior, require_official=True)


def _validation_clock() -> datetime:
    return datetime.now(BEIJING)


def next_open_cutoff(day: date) -> datetime:
    import poe_ic_im_mainline_v1_4_bot as strategy
    next_day = strategy._roll_forward_exchange_day(day + timedelta(days=1), require_official=True)
    return datetime.combine(next_day, time(9, 30), tzinfo=BEIJING)


def validate_grid_resolution(signal: dict[str, Any], checked: datetime | None = None) -> None:
    status = signal.get("grid_decision_status")
    if status is None:
        return
    day = date.fromisoformat(str(signal["market_date"]))
    cutoff = next_open_cutoff(day)
    recorded = datetime.fromisoformat(signal["grid_decision_recorded_at"])
    original_finished = datetime.fromisoformat(signal["signal_generated_at"])
    if (day < SAME_DAY_REQUIRED_FROM or signal.get("close_confirmed") is not True
            or signal.get("grid_decision_deadline") != cutoff.isoformat()
            or str(signal.get("next_trade_date")) != cutoff.date().isoformat()
            or not re.fullmatch(r"[0-9a-f]{64}", str(signal.get("grid_pending_digest")))
            or recorded.utcoffset() is None or original_finished.utcoffset() is None
            or original_finished.astimezone(BEIJING).date() != day
            or original_finished > recorded or recorded > (checked or _validation_clock())):
        raise RuntimeError("盘前网格决议缺少信号日收盘原件、截止或真实时钟证明")
    if status == EXPIRED_PREOPEN:
        if (recorded < cutoff or signal.get("fear_greed_index") is not None
                or signal.get("grid_target") != signal.get("grid_current")
                or signal.get("grid_entry_source_target") != signal.get("grid_entry_source_current")
                or signal.get("grid_action") != "HOLD" or signal.get("grid_transition_reason") != EXPIRED_PREOPEN):
            raise RuntimeError("错过开盘只允许保留原网格及其来源")
    elif status == CONFIRMED_PREOPEN:
        started = datetime.fromisoformat(signal["fear_fetch_started_at"])
        retrieved = datetime.fromisoformat(signal["fear_retrieved_at"])
        if (started.utcoffset() is None or retrieved.utcoffset() is None
                or started.astimezone(BEIJING).date() != cutoff.date()
                or not started <= retrieved <= recorded < cutoff
                or signal.get("fear_greed_index") is None or signal.get("fear_data_date") != str(day)):
            raise RuntimeError("盘前恐慌决议超时或非本交易日对应原始值")
    else:
        raise RuntimeError("未知网格盘前决议状态")


def validate_observation_clock(
    signal: dict[str, Any], *, validation_clock: datetime | None = None,
) -> None:
    """Bind new evidence to completed retrieval, never a frozen request clock."""
    if signal.get("fear_source_policy_revision") is not None and not flexible_source(signal):
        raise RuntimeError("恐贪取数修订身份无效")
    if flexible_source(signal):
        validate_source_evidence(signal, validation_clock=validation_clock)
        return
    day = date.fromisoformat(str(signal.get("market_date"))[:10])
    if day >= SAME_DAY_REQUIRED_FROM:
        raise RuntimeError("恐慌输入须按当前来源规则核验信号日原始读数")
    if day < INTRADAY_FALLBACK_EFFECTIVE_DATE:
        return
    status = signal.get("fear_data_status")
    carried = status in {INTRADAY_FALLBACK_STATUS, CLOSE_FALLBACK_STATUS}
    applied = signal.get("fear_fallback_applied")
    if applied is not None and type(applied) is not bool:
        raise RuntimeError("恐慌沿用标识必须是布尔值")
    if not carried and (applied is True or signal.get("fear_fallback_reason") is not None
                        or signal.get("fear_fallback_timing") is not None):
        raise RuntimeError("恐慌非沿用状态夹带矛盾的沿用证明")
    value = signal.get("fear_greed_index")
    if value is not None and (isinstance(value, bool) or not math.isfinite(float(value))
                              or not 0 <= float(value) <= 100):
        raise RuntimeError("恐慌读数不是合格的有限数值")
    stamps = {}
    fields = ["fear_retrieved_at", "fear_page_updated_at"]
    if carried or signal.get("fear_fetch_started_at") is not None:
        fields.append("fear_fetch_started_at")
    if signal.get("signal_generated_at") is not None:
        fields.append("signal_generated_at")
    for field in fields:
        stamp = datetime.fromisoformat(str(signal.get(field)))
        if stamp.tzinfo is None:
            raise RuntimeError("恐慌采集与生成时钟必须含时区")
        stamps[field] = stamp.astimezone(BEIJING)
    retrieved = stamps["fear_retrieved_at"]
    if stamps["fear_page_updated_at"] > retrieved:
        raise RuntimeError("恐慌页面更新晚于实际采集完成")
    checked = validation_clock or _validation_clock()
    if checked.tzinfo is None or retrieved > checked.astimezone(BEIJING):
        raise RuntimeError("恐慌采集时刻晚于独立校验时钟")
    if "fear_fetch_started_at" in stamps and stamps["fear_fetch_started_at"] > retrieved:
        raise RuntimeError("恐慌采集开始晚于实际完成")
    if signal.get("close_confirmed") is False and (
        retrieved.date() != day or retrieved.time() >= time(15)
    ):
        raise RuntimeError("恐慌盘中采集必须在信号日15:00前完成")
    generated = stamps.get("signal_generated_at")
    if generated is not None and not retrieved <= generated <= checked.astimezone(BEIJING):
        raise RuntimeError("恐慌生成时间不在实际采集至独立校验区间")
    if (retrieved.date() > day or (generated is not None and generated.date() > day)) and (generated is None
            or signal.get("signal_generation_timing") != "retrospective_replay"):
        raise RuntimeError("恐慌跨日补录必须保留真实生成时间和回放标识")


def validate_intraday_fallback(
    signal: dict[str, Any], *, validation_clock: datetime | None = None,
) -> None:
    """Independently bind an intraday carried value to the exact prior session."""
    if flexible_source(signal):
        validate_source_evidence(signal, validation_clock=validation_clock)
        if signal.get("fear_data_status") != INTRADAY_FALLBACK_STATUS or signal.get("close_confirmed") is not False:
            raise RuntimeError("盘中沿用状态非法")
        return
    day = date.fromisoformat(str(signal.get("market_date"))[:10])
    if day < INTRADAY_FALLBACK_EFFECTIVE_DATE or signal.get("close_confirmed") is not False:
        raise RuntimeError("恐慌上一交易日沿用仅限新授权后的盘中预估，不得确认收盘")
    validate_observation_clock(signal, validation_clock=validation_clock)
    prior = previous_exchange_session(day).isoformat()
    if (
        signal.get("fear_data_status") != INTRADAY_FALLBACK_STATUS
        or signal.get("fear_intraday_policy_revision") != INTRADAY_POLICY_REVISION
        or signal.get("fear_fallback_applied") is not True
        or signal.get("fear_fallback_reason") != "same_day_not_published"
        or any(str(signal.get(field))[:10] != prior for field in (
            "fear_data_date", "fear_previous_exchange_date",
            "fear_latest_available_date", "fear_page_data_date",
        ))
    ):
        raise RuntimeError("恐慌沿用值必须绑定正式日历上一交易日及来源日期/修订")
    value = signal.get("fear_greed_index")
    if isinstance(value, bool) or value is None or not math.isfinite(float(value)) or not 0 <= float(value) <= 100:
        raise RuntimeError("恐慌沿用值不是合格的有限读数")
    if signal.get("fear_source_url") != CSV_URL or re.fullmatch(
        r"[0-9a-f]{64}", str(signal.get("fear_csv_sha256", ""))
    ) is None:
        raise RuntimeError("恐慌沿用值缺少合格来源及哈希")
    stamps = {}
    for field in ("fear_retrieved_at", "fear_page_updated_at"):
        stamp = datetime.fromisoformat(str(signal.get(field)))
        if stamp.tzinfo is None:
            raise RuntimeError("恐慌沿用值采集/更新时间必须含时区")
        stamps[field] = stamp.astimezone(BEIJING)
    retrieved = stamps["fear_retrieved_at"]
    updated = stamps["fear_page_updated_at"]
    if (
        retrieved.date() != day or retrieved.time() >= time(15, 0)
        or updated > retrieved
        or updated <= datetime.combine(date.fromisoformat(prior), time(15, 0), tzinfo=BEIJING)
    ):
        raise RuntimeError("恐慌沿用值缺少本信号日15:00前的合格采集证据")


def validate_close_fallback(
    signal: dict[str, Any], *, validation_clock: datetime | None = None,
) -> None:
    """Verify the approved lagged close input without relabeling its data day."""
    if flexible_source(signal):
        validate_source_evidence(signal, validation_clock=validation_clock)
        if signal.get("fear_data_status") != CLOSE_FALLBACK_STATUS or signal.get("close_confirmed") is not True:
            raise RuntimeError("收盘沿用状态非法")
        return
    day = date.fromisoformat(str(signal.get("market_date"))[:10])
    if day < CLOSE_FALLBACK_EFFECTIVE_DATE or signal.get("close_confirmed") is not True:
        raise RuntimeError("恐慌收盘沿用仅限新授权后的收盘模型信号")
    validate_observation_clock(signal, validation_clock=validation_clock)
    prior = previous_exchange_session(day).isoformat()
    reason = signal.get("fear_fallback_reason")
    source_day = prior if reason == "same_day_not_published" else day.isoformat()
    if (
        signal.get("fear_data_status") != CLOSE_FALLBACK_STATUS
        or signal.get("fear_close_policy_revision") != CLOSE_POLICY_REVISION
        or signal.get("fear_fallback_applied") is not True
        or reason not in {"same_day_not_published", "same_day_not_close_confirmed"}
        or any(str(signal.get(field))[:10] != prior for field in (
            "fear_data_date", "fear_previous_exchange_date",
        ))
        or any(str(signal.get(field))[:10] != source_day for field in (
            "fear_latest_available_date", "fear_page_data_date",
        ))
    ):
        raise RuntimeError("恐慌收盘沿用必须绑定正式上一session及来源日期/修订")
    value = signal.get("fear_greed_index")
    if isinstance(value, bool) or value is None or not math.isfinite(float(value)) or not 0 <= float(value) <= 100:
        raise RuntimeError("恐慌收盘沿用值不是合格的有限读数")
    if signal.get("fear_source_url") != CSV_URL or re.fullmatch(
        r"[0-9a-f]{64}", str(signal.get("fear_csv_sha256", ""))
    ) is None:
        raise RuntimeError("恐慌收盘沿用值缺少合格来源及哈希")
    stamps = {}
    for field in ("fear_retrieved_at", "fear_page_updated_at"):
        stamp = datetime.fromisoformat(str(signal.get(field)))
        if stamp.tzinfo is None:
            raise RuntimeError("恐慌收盘沿用值时间必须含时区")
        stamps[field] = stamp.astimezone(BEIJING)
    retrieved, updated = stamps["fear_retrieved_at"], stamps["fear_page_updated_at"]
    if reason == "same_day_not_close_confirmed" and (updated.date() != day or updated > datetime.combine(day, time(15), tzinfo=BEIJING)):
        raise RuntimeError("恐慌已有同日收盘后更新，不得伪造未确认沿用原因")
    if (
        retrieved.date() < day or (retrieved.date() == day and retrieved.time() <= time(15, 0))
        or updated > retrieved
        or updated <= datetime.combine(date.fromisoformat(prior), time(15, 0), tzinfo=BEIJING)
    ):
        raise RuntimeError("恐慌收盘沿用缺少信号日收盘后的真实采集证据")
    expected_timing = "retrospective_replay" if retrieved.date() > day else "same_day_post_close"
    if signal.get("fear_fallback_timing") != expected_timing:
        raise RuntimeError("恐慌收盘沿用的真实采集/回放时点标识不一致")
    if expected_timing == "retrospective_replay":
        generated = datetime.fromisoformat(str(signal.get("signal_generated_at")))
        if generated.tzinfo is None or generated.astimezone(BEIJING) < retrieved or signal.get(
            "signal_generation_timing"
        ) != "retrospective_replay":
            raise RuntimeError("恐慌收盘沿用补录必须保留真实生成时间及retrospective_replay标记")


def finalize_signal_completeness(signal: dict[str, Any]) -> None:
    """Set the producer's final flags only after the grid decision validates."""
    if date.fromisoformat(str(signal["market_date"])[:10]) >= VALUATION_ONLY_FROM:
        if "signal_complete" in signal or "persistence_eligible" in signal:
            raise RuntimeError("纯估值信号已有完整性标记，禁止重新确认")
        flags = dict(signal_complete=True, persistence_eligible=signal.get("close_confirmed"))
        validate_valuation_signal({**signal, **flags}, signal["product"])
        signal.update(flags)
        return
    grid_ok = publication_view(signal).get("grid_target_confirmed", True) is True
    signal.update(signal_complete=grid_ok, persistence_eligible=bool(signal.get("close_confirmed")) and grid_ok)


def publication_view(signal: dict[str, Any]) -> dict[str, Any]:
    """Hide unconfirmed targets without changing the calculated model state."""
    view = dict(signal)
    day = signal.get("market_date")
    if day is None or date.fromisoformat(str(day)[:10]) < EFFECTIVE_SIGNAL_DATE:
        return view
    if date.fromisoformat(str(day)[:10]) >= VALUATION_ONLY_FROM:
        validate_valuation_signal(signal, signal.get("product"))
        return view
    status = signal.get("fear_data_status")
    try:
        validate_observation_clock(signal)
    except (TypeError, ValueError, RuntimeError):
        status = "invalid_observation_clock"
    if status != "invalid_observation_clock" and signal.get("grid_decision_status") == EXPIRED_PREOPEN:
        return view
    if flexible_source(signal) and status != "invalid_observation_clock" and signal.get("fear_greed_index") is not None:
        return view
    if status == INTRADAY_FALLBACK_STATUS:
        try:
            validate_intraday_fallback(signal)
            return view
        except (TypeError, ValueError, RuntimeError):
            pass
    if status == CLOSE_FALLBACK_STATUS:
        try:
            validate_close_fallback(signal)
            return view
        except (TypeError, ValueError, RuntimeError):
            pass
    # A proven hole in published history retains its existing policy semantics.
    if status == "missing_published_history":
        try:
            retrieved_day = date.fromisoformat(str(signal.get("fear_retrieved_at"))[:10])
            latest_day = date.fromisoformat(
                str(signal.get("fear_latest_available_date") or retrieved_day)[:10]
            )
            if date.fromisoformat(str(day)[:10]) < min(retrieved_day, latest_day):
                return view
        except (TypeError, ValueError):
            pass
    try:
        score = float(signal.get("fear_greed_index"))
        confirmed = (
            math.isfinite(score) and 0 <= score <= 100
            and str(signal.get("fear_data_date"))[:10] == str(day)[:10]
            and status in {
                "intraday_provisional", "same_day_post_close", "retrospective_replay"
            }
        )
    except (TypeError, ValueError):
        confirmed = False
    if confirmed:
        return view
    for key in (
        "grid_target", "grid_action", "grid_entry_source_target",
        "grid_transition_reason", "total_units_target", "total_units_change",
    ):
        view["reference_" + key] = view.get(key)
        view[key] = None
    view.update(
        grid_action="UNCONFIRMED",
        grid_target_confirmed=False,
        total_units_target_confirmed=False,
        signal_completeness="partial",
        incomplete_components=["grid", "total_futures"],
        grid_unconfirmed_reason=signal.get("fear_unavailable_reason") or (
            f"信号日 {str(day)[:10]} 的恐慌读数尚待核验，网格及合计目标待确认。"
            if date.fromisoformat(str(day)[:10]) >= SAME_DAY_REQUIRED_FROM else
            "当日恐慌读数及上一交易日沿用值未核验；网格及完整总期货目标未确认"
        ),
    )
    return view


def _bounded_get(url: str, maximum: int) -> bytes:
    response = requests.get(
        url, timeout=8,
        headers={"User-Agent": "ICIM-Fix10-Research-Signal/1.0"},
    )
    response.raise_for_status()
    data = response.content
    if url in (CSV_URL, PAGE_URL):
        # A byte range may end at a perfectly valid, but stale, CSV row.
        headers = getattr(response, "headers", {})
        if getattr(response, "status_code", 200) != 200 or "Content-Range" in headers:
            raise RuntimeError("恐贪来源返回局部或非完整响应")
        # requests transparently decompresses encoded bodies.
        if (headers.get("Content-Encoding", "identity").lower() == "identity"
                and "Content-Length" in headers and int(headers["Content-Length"]) != len(data)):
            raise RuntimeError("恐贪来源响应长度不一致")
    if not data or len(data) > maximum:
        raise RuntimeError(f"恐贪来源文件大小异常: {url}")
    return data


def _parse_page(page: bytes) -> tuple[date, float, datetime]:
    day, value, updated, _ = _parse_page_metrics(page)
    return day, value, updated


def _page_axes(page: bytes) -> dict[str, Any]:
    # Only the server-rendered summary cards are publication evidence; script
    # templates or provisional intraday labels cannot identify a formal day.
    html = page.decode("utf-8")
    offsets = [0] + [m.end() for m in re.finditer(r'\n', html)]

    class SummaryParser(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.nodes = []
            self.current = None
            self.ignored = []

        def absolute_offset(self):
            line, column = self.getpos()
            return offsets[line - 1] + column

        def handle_starttag(self, tag, attrs):
            if tag in {"script", "style", "template"}:
                if self.current is not None and not self.ignored:
                    self.current['plain'] = False
                self.ignored.append(tag)
            if self.ignored:
                return
            if tag == 'p':
                class_attrs = [value or '' for name, value in attrs if name == 'class']
                classes = set(token for value in class_attrs for token in value.split())
                roles = classes & {'fg-stat-label', 'fg-stat-value', 'fg-update'}
                relevant = bool(roles)
                if relevant and (len(class_attrs) > 1 or len(roles) != 1):
                    raise RuntimeError("恐贪指标卡 class 重复或角色冲突")
                if self.current is not None:
                    if relevant or self.current['relevant']:
                        raise RuntimeError("恐贪指标卡段落嵌套")
                self.current = dict(classes=classes, relevant=relevant, text=[],
                                    plain=True, start=self.absolute_offset())
            elif self.current is not None:
                self.current['plain'] = False

        def handle_data(self, data):
            if not self.ignored and self.current is not None:
                self.current['text'].append(data)

        def handle_comment(self, data):
            if not self.ignored and self.current is not None:
                self.current['plain'] = False

        def handle_endtag(self, tag):
            if self.ignored:
                if tag == self.ignored[-1]:
                    self.ignored.pop()
                return
            if tag == 'p' and self.current is not None:
                node = self.current
                self.current = None
                node['text'] = ''.join(node['text'])
                node['end'] = html.find('>', self.absolute_offset()) + 1
                self.nodes.append(node)
            elif self.current is not None:
                self.current['plain'] = False

    parser = SummaryParser()
    parser.feed(html)
    parser.close()
    if parser.current is not None and parser.current['relevant']:
        raise RuntimeError("恐贪指标卡段落未结束")
    nodes = parser.nodes

    def cards(label):
        matches = [i for i, node in enumerate(nodes)
                   if 'fg-stat-label' in node['classes'] and node['text'] == label]
        values = []
        for i in matches:
            node = nodes[i]
            if i + 1 == len(nodes) or not node['plain']:
                continue
            value = nodes[i + 1]
            if ('fg-stat-value' in value['classes'] and value['plain']
                    and not html[node['end']:value['start']].strip()):
                values.append(value['text'])
        return len(matches), values

    old_day_count, old_days = cards("最新日期")
    formal_day_count, formal_days = cards("最新正式日期")
    updates = [node for node in nodes if 'fg-update' in node['classes']]
    old_updates = [node for node in updates if node['text'].startswith("数据日 ")]
    formal_updates = [node for node in updates if node['text'].startswith("正式日终历史数据：")]
    formal = bool(formal_day_count)
    if (old_day_count + formal_day_count != 1 or len(old_updates) + len(formal_updates) != 1
            or bool(formal_updates) != formal):
        raise RuntimeError("恐贪指标页缺少唯一一致的数据日和更新时间")
    days = formal_days if formal else old_days
    update_node = (formal_updates if formal else old_updates)[0]
    update = re.fullmatch((r'正式日终历史数据：' if formal else '') +
                          r'数据日 (\d{4}-\d{2}-\d{2}) · 更新 (\d{4}-\d{2}-\d{2} \d{2}:\d{2})',
                          update_node['text'])
    if len(days) != 1 or not update_node['plain'] or update is None or days[0] != update.group(1):
        raise RuntimeError("恐贪指标页缺少唯一一致的数据日和更新时间")

    short = cards("短期市场情绪")
    formal_short = cards("短期市场情绪（正式日终）")
    main, old = cards("恐惧贪婪指数"), cards("最新指数值")
    # An old layout and the new formal-day layout must not be blended.
    if (formal and (short[0] or old[0])) or (not formal and formal_short[0]):
        raise RuntimeError("恐贪网页混合指标身份不明确")
    selected_short = formal_short if formal else short
    split = formal or bool(selected_short[0] or main[0])
    if split and old[0]:
        raise RuntimeError("恐贪网页混合指标身份不明确")

    def number(card, label):
        count, values = card
        try:
            if count != 1 or len(values) != 1: raise ValueError("缺少唯一指标卡")
            value = float(values[0])
            if not math.isfinite(value) or not 0 <= value <= 100: raise ValueError("读数非法")
            return value, None
        except (ValueError, TypeError) as exc:
            return None, label + ": " + str(exc)
    legacy, legacy_error = number(selected_short if split else old, "旧六项")
    composite, composite_error = number(main, "新增综合") if split else (None, None)
    return dict(day=date.fromisoformat(days[0]), updated=datetime.strptime(update.group(2), "%Y-%m-%d %H:%M").replace(tzinfo=BEIJING),
                legacy=legacy, composite=composite, legacy_error=legacy_error,
                composite_error=composite_error, split=split)


def _parse_page_metrics(page: bytes) -> tuple[date, float, datetime, float | None]:
    axes = _page_axes(page)
    if axes["legacy"] is None: raise RuntimeError(axes["legacy_error"])
    return axes["day"], axes["legacy"], axes["updated"], axes["composite"]




def _fetch_score_legacy(signal_day: date, mode: str, fetch_started: datetime | None = None) -> dict[str, Any]:
    """Prefer T; approved intraday/close policies may carry exactly T-1."""
    if mode not in {"intraday", "close"}:
        raise ValueError("unsupported Fear fetch mode")
    fetch_started = fetch_started or datetime.now(BEIJING)
    raw_csv = _bounded_get(CSV_URL, 1024 * 1024)
    rows = list(csv.DictReader(io.StringIO(raw_csv.decode("utf-8-sig"))))
    if not rows or set(rows[0]) != {"date", "fear_greed_index"}:
        raise RuntimeError("恐贪 CSV 字段不符")
    values: dict[date, float] = {}
    previous: date | None = None
    for row in rows:
        day = date.fromisoformat(row["date"])
        value = float(row["fear_greed_index"])
        if (previous is not None and day <= previous) or not math.isfinite(value) or not 0.0 <= value <= 100.0:
            raise RuntimeError("恐贪 CSV 日期顺序或读数非法")
        values[day] = value
        previous = day
    latest = previous
    if latest is None:
        raise RuntimeError("恐贪 CSV 为空")
    page_day, page_score, page_updated = _parse_page(_bounded_get(PAGE_URL, 512 * 1024))
    fetched = datetime.now(BEIJING)
    if fetched < fetch_started:
        raise RuntimeError("恐慌实际采集完成早于开始")
    if page_day != latest or not math.isclose(page_score, values[latest], abs_tol=0.005, rel_tol=0.0):
        raise RuntimeError("恐贪网页与 CSV 最新数据不一致，暂停确认信号")
    if latest > fetched.date() or page_updated > fetched or signal_day > fetched.date() or page_updated.date() < page_day:
        raise RuntimeError("恐贪来源出现未来日期或更新时间，暂停确认信号")

    value = values.get(signal_day)
    close_today_unconfirmed = (
        mode == "close" and signal_day >= CLOSE_FALLBACK_EFFECTIVE_DATE
        and value is not None and latest == signal_day
        and page_updated <= datetime.combine(signal_day, time(15), tzinfo=BEIJING)
    )
    if close_today_unconfirmed:
        value = None
    if signal_day > latest or close_today_unconfirmed:
        status = "close_unpublished" if mode == "close" else "intraday_unpublished"
    elif value is None:
        # A later published date proves this is an actual hole in the public series.
        status = "missing_published_history"
    elif signal_day < fetched.date() or signal_day < latest:
        status = "retrospective_replay"
    elif mode == "intraday":
        status = "intraday_provisional"
    else:
        if page_updated.date() != signal_day or page_updated.time() <= time(15, 0):
            raise RuntimeError(f"恐贪 {signal_day} 指标页尚无收盘后更新，暂停确认信号")
        status = "same_day_post_close"
    data_day = signal_day if value is not None else None
    fallback: dict[str, Any] = {}
    if (
        mode == "intraday" and signal_day >= INTRADAY_FALLBACK_EFFECTIVE_DATE
        and signal_day == fetched.date() and fetched.time() < time(15, 0)
    ):
        fallback.update(fear_intraday_policy_revision=INTRADAY_POLICY_REVISION,
                        fear_fallback_applied=False)
        if value is None:
            prior = previous_exchange_session(signal_day)
            fallback["fear_previous_exchange_date"] = prior.isoformat()
            if latest == prior and prior in values:
                value, data_day = values[prior], prior
                status = INTRADAY_FALLBACK_STATUS
                fallback.update(fear_fallback_applied=True,
                                fear_fallback_reason="same_day_not_published")
            else:
                fallback["fear_unavailable_reason"] = (
                    f"当日恐慌未发布；正式上一交易日{prior}无合格值，"
                    f"来源最新数据日为{latest}，禁止继续沿用更早值"
                )
    if mode == "close" and value is None and (signal_day > latest or close_today_unconfirmed):
        if signal_day >= CLOSE_FALLBACK_EFFECTIVE_DATE:
            prior = previous_exchange_session(signal_day)
            if (latest == prior or close_today_unconfirmed) and prior in values:
                value, data_day = values[prior], prior
                status = CLOSE_FALLBACK_STATUS
                fallback.update(
                    fear_close_policy_revision=CLOSE_POLICY_REVISION,
                    fear_fallback_applied=True, fear_fallback_reason=(
                        "same_day_not_close_confirmed" if close_today_unconfirmed else "same_day_not_published"),
                    fear_previous_exchange_date=prior.isoformat(),
                    fear_fallback_timing="retrospective_replay" if fetched.date() > signal_day else "same_day_post_close",
                )
        if value is None:
            raise RuntimeError(
                f"恐贪 {signal_day} 收盘数据尚未发布，且无合格上一实际交易日值，暂停确认信号"
            )
    evidence = {
        "fear_greed_index": value,
        "fear_data_date": data_day.isoformat() if data_day is not None else None,
        "fear_data_status": status,
        "fear_retrieved_at": fetched.isoformat(timespec="seconds"),
        "fear_fetch_started_at": fetch_started.isoformat(timespec="seconds"),
        "fear_page_updated_at": page_updated.isoformat(timespec="minutes"),
        "fear_csv_sha256": hashlib.sha256(raw_csv).hexdigest(),
        "fear_source_url": CSV_URL,
        "fear_latest_available_date": latest.isoformat(),
        "fear_page_data_date": page_day.isoformat(),
        **fallback,
    }
    if mode == "intraday" and signal_day >= INTRADAY_FALLBACK_EFFECTIVE_DATE and (
        fetched.date() != signal_day or fetched.time() >= time(15)
    ):
        evidence.update(fear_greed_index=None, fear_data_date=None,
                        fear_data_status="intraday_window_closed", fear_fallback_applied=False,
                        fear_unavailable_reason="真实采集完成不在信号日15:00前；盘中窗口已结束")
        return evidence
    if status == INTRADAY_FALLBACK_STATUS:
        validate_intraday_fallback({**evidence, "market_date": signal_day,
                                    "close_confirmed": False}, validation_clock=fetched)
    if status == CLOSE_FALLBACK_STATUS:
        validate_close_fallback({**evidence, "market_date": signal_day,
                                 "close_confirmed": True,
                                 "signal_generated_at": fetched.isoformat(timespec="seconds"),
                                 "signal_generation_timing": "retrospective_replay" if
                                 fetched.date() > signal_day else "close_confirmed"}, validation_clock=fetched)
    return evidence


SOURCE_POLICY_REVISION = "baifenwei_either_source_20261016_v1"
SOURCE_POLICY_DATE = date(2026, 10, 16)
_OBSERVATION_BATCH = contextvars.ContextVar("icim_fear_observation_batch", default=None)


@contextmanager
def observation_batch():
    """One immutable source snapshot per report, never a cross-report cache."""
    if _OBSERVATION_BATCH.get() is not None:
        yield
        return
    token = _OBSERVATION_BATCH.set({})
    try:
        yield
    finally:
        _OBSERVATION_BATCH.reset(token)


def _batch_observation(key, fetch):
    batch = _OBSERVATION_BATCH.get()
    if batch is None:
        return fetch()
    if key not in batch:
        batch[key] = copy.deepcopy(fetch())
    return copy.deepcopy(batch[key])


def observed_in_batch(source: str, signal_day: date, mode: str | None = None) -> dict[str, Any] | None:
    """Read already collected evidence without starting any fallback network IO."""
    key = ("baifenwei", signal_day, mode) if source == "baifenwei" else ("jiu", signal_day)
    batch = _OBSERVATION_BATCH.get()
    return copy.deepcopy(batch[key]) if batch is not None and key in batch else None

JIU_URL = "https://ai2.jiucaishuo.com/api/fear-greed"
JIU_PAGE_URL = "https://jiucaishuo.com/indicators?tab=fg"


def flexible_source(signal: dict[str, Any]) -> bool:
    return signal.get("fear_source_policy_revision") == SOURCE_POLICY_REVISION


def _parse_csv(raw: bytes) -> dict[date, float]:
    return _parse_csv_metrics(raw)[0]


def _csv_axes(raw: bytes) -> dict[str, Any]:
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    fields = reader.fieldnames or []
    rows = list(reader)
    old = {"date", "fear_greed_index"}
    split = set(fields) == old | {"short_term_sentiment"}
    if not rows or len(fields) != len(set(fields)) or set(fields) not in (old, old | {"short_term_sentiment"}):
        raise ValueError("恐贪CSV字段不符")
    values, composites, errors = {}, {}, {}
    previous = None
    for row in rows:
        if set(row) != set(fields) or any(v is None for v in row.values()): raise ValueError("恐贪CSV行字段不符")
        day = date.fromisoformat(row["date"])
        if previous is not None and day <= previous: raise ValueError("恐贪CSV日期顺序非法")
        previous = day
        axes = [("legacy", "short_term_sentiment" if split else "fear_greed_index", values)]
        if split: axes.append(("composite", "fear_greed_index", composites))
        for axis, column, target in axes:
            if axis == "composite" and not row[column] and day < date(2016, 1, 1): continue
            try:
                value = float(row[column])
                if not math.isfinite(value) or not 0 <= value <= 100: raise ValueError("读数非法")
                target[day] = value
            except (ValueError, TypeError) as exc:
                errors.setdefault(axis, f"{column} {day}: {exc}")
    return dict(values={} if "legacy" in errors else values, composites={} if "composite" in errors else composites,
                errors=errors, latest_date=previous, split=split)


def _parse_csv_metrics(raw: bytes) -> tuple[dict[date, float], dict[date, float]]:
    axes = _csv_axes(raw)
    if not axes["values"]: raise ValueError(axes["errors"].get("legacy", "旧六项缺失"))
    return axes["values"], axes["composites"]


def source_disclosure(signal: dict[str, Any]) -> str:
    return str(signal.get("fear_source_warning") or (
        "百分位CSV与网页读数一致，已完成双侧验证。"
        if signal.get("fear_cross_validation") == "matched" else
        "百分位来源验证状态以原始记录为准。"))


def reference_disclosure(signal: dict[str, Any]) -> str:
    value = signal.get("jiu_fear_greed_index")
    if value is None:
        return "9圈恐慌贪婪指数：暂未取得；仅供参考，不参与网格信号。"
    mismatch = "；与百分位数据日不同" if signal.get("jiu_data_date") != signal.get("fear_data_date") else ""
    return (f"9圈恐慌贪婪指数：{float(value):g}；数据日 {signal.get('jiu_data_date')}"
            f"；采集 {signal.get('jiu_retrieved_at')}{mismatch}；"
            f"仅供参考，不参与网格信号。官网：{JIU_PAGE_URL}")


def fetch_jiu_reference(signal_day: date) -> dict[str, Any]:
    return _batch_observation(("jiu", signal_day), lambda: _fetch_jiu_reference_uncached(signal_day))


def _fetch_jiu_reference_uncached(signal_day: date) -> dict[str, Any]:
    """Reference-only snapshot, never an input to transition or its entry source."""
    result = {"jiu_fear_greed_index": None, "jiu_data_date": None,
              "jiu_reference_only": True, "jiu_source_url": JIU_URL,
              "jiu_page_url": JIU_PAGE_URL, "jiu_sha256": None}
    try:
        raw = _bounded_get(JIU_URL, 2 * 1024 * 1024)
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("9圈响应必须为对象")
        rows = payload.get("history", [])
        if not isinstance(rows, list):
            raise ValueError("9圈历史字段异常")
        rows = [*rows, {"date": payload.get("date"), "value": payload.get("value")}]
        values = {}
        now = datetime.now(BEIJING)
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("9圈记录字段异常")
            day = date.fromisoformat(str(row.get("date")))
            value = row.get("value")
            if isinstance(value, bool) or value is None or not math.isfinite(float(value)) or not 0 <= float(value) <= 100 or day > now.date():
                raise ValueError("9圈日期或读数非法")
            if day in values and values[day] != float(value):
                raise ValueError("9圈同日记录冲突")
            values[day] = float(value)
        eligible = [d for d in values if d <= signal_day]
        if not eligible:
            raise ValueError("9圈无不晚于信号日的参考读数")
        latest = max(eligible)
        result.update(jiu_fear_greed_index=values[latest], jiu_data_date=latest.isoformat(),
                      jiu_sha256=hashlib.sha256(raw).hexdigest(), jiu_status="reference_only",
                      jiu_warning="数据日早于信号日" if latest < signal_day else "")
    except Exception as exc:
        result.update(jiu_status="unavailable", jiu_warning=f"9圈参考取数失败：{type(exc).__name__}: {exc}")
    result["jiu_retrieved_at"] = datetime.now(BEIJING).isoformat(timespec="seconds")
    return result


def _continuous_session(stamp: datetime, day: date) -> bool:
    # The exchange calendar is checked independently by previous_exchange_session.
    return stamp.date() == day and (
        time(9, 30) <= stamp.time() < time(11, 30) or time(13) <= stamp.time() < time(15)
    )


def validate_source_evidence(signal: dict[str, Any], *, validation_clock: datetime | None = None) -> None:
    """Independent consumer checks; missing page clocks are never fabricated."""
    if not flexible_source(signal):
        raise RuntimeError("恐贪取数修订身份无效")
    validate_grid_resolution(signal, validation_clock)
    if signal.get("grid_decision_status") == CONFIRMED_PREOPEN:
        signal = {**signal, "signal_generated_at": signal["grid_decision_recorded_at"],
                  "signal_generation_timing": "retrospective_replay"}
    day = date.fromisoformat(str(signal.get("market_date"))[:10])
    stamps = {}
    intraday_carry = (
        day >= INTRADAY_CARRY_FROM and signal.get("close_confirmed") is False
        and signal.get("fear_fallback_applied") is True
        and signal.get("fear_data_status") == INTRADAY_FALLBACK_STATUS
        and signal.get("fear_greed_index") is not None
        and signal.get("fear_fallback_reason") == "same_day_not_published"
    )
    if day >= SAME_DAY_REQUIRED_FROM and not intraday_carry and (
        signal.get("fear_fallback_applied") is not False
        or signal.get("fear_data_status") in {INTRADAY_FALLBACK_STATUS, CLOSE_FALLBACK_STATUS}
        or (signal.get("fear_greed_index") is not None and signal.get("fear_data_date") != day.isoformat())
    ):
        raise RuntimeError("恐慌输入必须属于信号日，上一交易日读数不得参与网格判断")
    for key in ("fear_fetch_started_at", "fear_retrieved_at", "fear_page_updated_at", "signal_generated_at"):
        value = signal.get(key)
        if value is None and key in {"fear_page_updated_at", "signal_generated_at"}:
            continue
        stamp = datetime.fromisoformat(str(value))
        if stamp.tzinfo is None:
            raise RuntimeError("恐贪证据时间必须含时区")
        stamps[key] = stamp.astimezone(BEIJING)
    retrieved = stamps["fear_retrieved_at"]
    checked = validation_clock or _validation_clock()
    if (retrieved.date() < SOURCE_POLICY_DATE or day > retrieved.date()
            or not stamps["fear_fetch_started_at"] <= retrieved <= checked.astimezone(BEIJING)
            or stamps.get("fear_page_updated_at", retrieved) > retrieved):
        raise RuntimeError("恐贪取数时间证据非法")
    generated = stamps.get("signal_generated_at")
    if generated is not None and not retrieved <= generated <= checked.astimezone(BEIJING):
        raise RuntimeError("恐贪生成时间不在采集与校验之间")
    if (retrieved.date() > day or (generated is not None and generated.date() > day)) and (generated is None or signal.get("signal_generation_timing") != "retrospective_replay"):
        raise RuntimeError("跨日补录必须标记真实生成时点与retrospective_replay")
    if signal.get("close_confirmed") is False and (retrieved.date() != day or retrieved.time() >= time(15)):
        raise RuntimeError("盘中采集窗口已结束")
    available = signal.get("fear_available_sources")
    if not isinstance(available, list) or len(set(available)) != len(available) or any(x not in {"csv", "page"} for x in available):
        raise RuntimeError("恐贪来源清单无效")
    if day >= date(2026, 12, 15) and signal.get("close_confirmed") is False:
        # A single source cannot silently discard contradictory evidence.
        for source, fields in (
                ("csv", ("fear_csv_latest_date", "fear_csv_latest_value", "fear_csv_observations", "fear_csv_sha256")),
                ("page", ("fear_page_updated_at", "fear_page_data_date", "fear_page_value", "fear_page_sha256"))):
            if source not in available and any(signal.get(field) is not None for field in fields):
                raise RuntimeError("盘中来源清单与留存的恐慌数据不一致")
    selected = signal.get("fear_selected_source")
    quality = signal.get("fear_cross_validation")
    if len(available) == 2:
        csv_day = date.fromisoformat(str(signal.get("fear_csv_latest_date")))
        page_day = date.fromisoformat(str(signal.get("fear_page_data_date")))
        csv_value, page_value = float(signal.get("fear_csv_latest_value")), float(signal.get("fear_page_value"))
        if (not all(math.isfinite(v) and 0 <= v <= 100 for v in (csv_value, page_value))
                or max(csv_day, page_day) > retrieved.date()):
            raise RuntimeError("双侧快照日期或读数非法")
        agrees = csv_day == page_day and math.isclose(csv_value, page_value, abs_tol=.005, rel_tol=0)
        if (quality == "matched") != agrees:
            raise RuntimeError("双侧验证标识与实际快照不符")
    expected = "unavailable" if not available else "single_source" if len(available) == 1 else None
    if (expected is not None and quality != expected) or (expected is None and quality not in {"matched", "mismatch"}):
        raise RuntimeError("恐贪双侧验证状态与来源数量不符")
    for source in available:
        digest = signal.get(f"fear_{source}_sha256")
        if re.fullmatch(r"[0-9a-f]{64}", str(digest)) is None:
            raise RuntimeError("恐贪可用来源缺少哈希")
    if "page" in available and ("fear_page_updated_at" not in stamps or signal.get("fear_page_data_date") is None):
        raise RuntimeError("网页来源缺少真实日期与更新时间")
    if "page" not in available and (signal.get("fear_page_updated_at") is not None or signal.get("fear_page_data_date") is not None):
        raise RuntimeError("不可虚构网页发布时间")
    observations = signal.get("fear_csv_observations")
    if "csv" in available:
        if not isinstance(observations, dict):
            raise RuntimeError("CSV缺少信号日/上一交易日读数快照")
        csv_day = date.fromisoformat(str(signal.get("fear_csv_latest_date")))
        csv_value = signal.get("fear_csv_latest_value")
        if (isinstance(csv_value, bool) or not math.isfinite(float(csv_value))
                or not 0 <= float(csv_value) <= 100 or csv_day > retrieved.date()):
            raise RuntimeError("CSV最新快照非法")
        for observed_day, observed_value in observations.items():
            if (date.fromisoformat(observed_day) > csv_day or isinstance(observed_value, bool)
                    or not math.isfinite(float(observed_value)) or not 0 <= float(observed_value) <= 100):
                raise RuntimeError("CSV读数快照非法")
        if csv_day in {day, previous_exchange_session(day)} and csv_day.isoformat() not in observations:
            raise RuntimeError("CSV最新交易日不可从观察快照删除")
        if csv_day.isoformat() in observations and not math.isclose(float(observations[csv_day.isoformat()]), float(csv_value), abs_tol=.005, rel_tol=0):
            raise RuntimeError("CSV最新读数与快照冲突")
    if "page" in available:
        page_value = signal.get("fear_page_value")
        if isinstance(page_value, bool) or not math.isfinite(float(page_value)) or not 0 <= float(page_value) <= 100:
            raise RuntimeError("网页读数快照非法")
    value = signal.get("fear_greed_index")
    if value is None:
        if signal.get("fear_data_date") is not None or signal.get("fear_data_status") != "unavailable" or not signal.get("fear_unavailable_reason"):
            raise RuntimeError("恐贪缺值状态非法")
        return
    if (isinstance(value, bool) or not math.isfinite(float(value)) or not 0 <= float(value) <= 100
            or selected not in available or signal.get("fear_source_url") != {"csv": CSV_URL, "page": PAGE_URL}[selected]):
        raise RuntimeError("恐贪读数或选中来源非法")
    data_day = date.fromisoformat(str(signal.get("fear_data_date")))
    status = signal.get("fear_data_status")
    observed_value = (observations.get(data_day.isoformat()) if selected == "csv" else signal.get("fear_page_value"))
    if observed_value is None or not math.isclose(float(observed_value), float(value), abs_tol=.005, rel_tol=0):
        raise RuntimeError("选中恐贪读数与来源快照不符")
    if signal.get("fear_fallback_applied") is True:
        prior = previous_exchange_session(day)
        if (data_day != prior or signal.get("fear_previous_exchange_date") != prior.isoformat()
                or status != (CLOSE_FALLBACK_STATUS if signal.get("close_confirmed") else INTRADAY_FALLBACK_STATUS)
                or signal.get("fear_fallback_reason") not in {"same_day_not_published", "same_day_not_close_confirmed"}):
            raise RuntimeError("恐贪只允许严格上一实际交易日值")
        # Cross-source display precision may vary, but the selected input is
        # copied from one exact observation, including at a grid threshold.
        if intraday_carry and (
                signal.get("fear_strategy_metric") != "legacy_six_component_sentiment"
                or float(value) != float(observed_value)
                or ("csv" in available and (csv_day != prior or float(observations[prior.isoformat()]) != float(csv_value)))
                or generated is None or signal.get("mode") != "intraday"
                or signal.get("signal_generation_timing") != "intraday_hypothetical_if_now_close"
                or not all(_continuous_session(t, day) for t in
                           (stamps["fear_fetch_started_at"], retrieved, generated))
                or ("page" in available and stamps["fear_page_updated_at"] <=
                    datetime.combine(prior, time(15), tzinfo=BEIJING))
                or prior.isoformat() not in str(signal.get("fear_source_warning") or "")
                or "上一交易日" not in str(signal.get("fear_source_warning") or "")
                or quality not in {"matched", "single_source"}
                or signal.get("fear_latest_available_date") != prior.isoformat()
                or ("page" in available and signal.get("fear_page_data_date") != prior.isoformat())):
            raise RuntimeError("盘中沿用须在当日收盘前取得一致的上一交易日证据")
        today_observed = ("csv" in available and (day.isoformat() in observations or csv_day == day)) or (
            "page" in available and signal.get("fear_page_data_date") == day.isoformat())
        if signal.get("fear_fallback_reason") == "same_day_not_published" and today_observed:
            raise RuntimeError("来源已有当日值，不得伪造当日未发布")
        if signal.get("fear_fallback_reason") == "same_day_not_close_confirmed" and (
                not signal.get("close_confirmed") or "page" not in available
                or signal.get("fear_page_data_date") != day.isoformat()
                or stamps["fear_page_updated_at"] > datetime.combine(day, time(15), tzinfo=BEIJING)):
            raise RuntimeError("未确认收盘沿用必须有当日盘中网页证据")
        expected_timing = ("retrospective_replay" if retrieved.date() > day else
                           "same_day_post_close" if signal.get("close_confirmed") else "intraday")
        if signal.get("fear_fallback_timing") != expected_timing:
            raise RuntimeError("沿用时点标签与真实采集不符")

    elif data_day != day or status not in {"same_day_post_close", "same_day_unverified_close", "intraday_provisional", "retrospective_replay"}:
        raise RuntimeError("恐贪数据日或状态非法")
    if signal.get("close_confirmed") and retrieved.date() == day and retrieved.time() <= time(15):
        raise RuntimeError("收盘模式必须在收盘后采集")
    latest = date.fromisoformat(str(signal.get("fear_latest_available_date")))
    if not data_day <= latest <= retrieved.date():
        raise RuntimeError("恐贪来源最新日期非法")
    if selected == "page" and signal.get("fear_page_data_date") != data_day.isoformat():
        raise RuntimeError("网页单点数据日与选中值不符")
    if (day >= SAME_DAY_REQUIRED_FROM and signal.get("close_confirmed") is True
            and "page" in available and signal.get("fear_page_data_date") == day.isoformat()
            and stamps["fear_page_updated_at"] <= datetime.combine(day, time(15), tzinfo=BEIJING)):
        raise RuntimeError("当日网页仅有盘中更新，收盘网格须等待合格当日观察")
    carried = status in {CLOSE_FALLBACK_STATUS, INTRADAY_FALLBACK_STATUS}
    if type(signal.get("fear_fallback_applied")) is not bool or carried != signal.get("fear_fallback_applied"):
        raise RuntimeError("恐贪沿用状态与标识矛盾")
    if not carried and any(signal.get(key) is not None for key in ("fear_fallback_reason", "fear_fallback_timing")):
        raise RuntimeError("非沿用状态不得附带沿用证据")
    close = signal.get("close_confirmed") is True
    if status == "same_day_post_close" and (not close or retrieved.date() != day
            or "page" not in available or signal.get("fear_page_data_date") != day.isoformat()
            or not math.isclose(float(signal.get("fear_page_value", float("nan"))), float(value), abs_tol=.005, rel_tol=0)
            or stamps.get("fear_page_updated_at", retrieved) <= datetime.combine(day, time(15), tzinfo=BEIJING)):
        raise RuntimeError("收盘后发布证明不足")
    if status == "same_day_unverified_close" and (not close or retrieved.date() != day or not signal.get("fear_source_warning")):
        raise RuntimeError("未验证收盘观察值必须披露")
    if status == "intraday_provisional" and close:
        raise RuntimeError("盘中观察不得伪装为收盘")
    if status == "retrospective_replay" and retrieved.date() <= day:
        raise RuntimeError("回放状态必须保留真实跨日时点")
    if quality != "matched" and not signal.get("fear_source_warning"):
        raise RuntimeError("非双侧一致必须披露提示")


def fetch_score(signal_day: date, mode: str) -> dict[str, Any]:
    return _batch_observation(("baifenwei", signal_day, mode), lambda: _fetch_score_uncached(signal_day, mode))


def _fetch_score_uncached(signal_day: date, mode: str, *, read=None) -> dict[str, Any]:
    started = datetime.now(BEIJING)
    if started.date() < SOURCE_POLICY_DATE:
        return _fetch_score_legacy(signal_day, mode, started)
    if mode not in {"intraday", "close"}:
        raise ValueError("unsupported Fear fetch mode")
    sources, errors, reference_sources = {}, {}, {}
    newest_seen = None
    invalid_snapshot = False
    split_observed = started.date() >= date(2026, 11, 7)
    for name, url, limit in (("csv", CSV_URL, 1024 * 1024), ("page", PAGE_URL, 512 * 1024)):
        try:
            raw = (read or _bounded_get)(url, limit)
        except Exception as exc:
            # A transport outage permits an independently valid single source.
            # A successful HTTP response outside size bounds is not an outage.
            transient = isinstance(exc, (TimeoutError, ConnectionError, requests.Timeout, requests.ConnectionError))
            if isinstance(exc, requests.HTTPError):
                transient = getattr(exc.response, "status_code", None) in {408, 429, 500, 502, 503, 504}
            if not transient or isinstance(exc, requests.exceptions.SSLError):
                invalid_snapshot = True
            errors[name] = f"{type(exc).__name__}: {exc}"
            continue
        try:
            received = datetime.now(BEIJING)
            # A request that crosses the source-method cutover must identify
            # each response by when it actually arrived, not its start date.
            requires_split_identity = max(started.date(), received.date()) >= date(2026, 11, 7)
            split_observed = split_observed or requires_split_identity
            if name == "csv":
                axes = _csv_axes(raw)
                values, composites, split = axes["values"], axes["composites"], axes["split"]
                updated = None
                latest_date = axes["latest_date"]
                for axis, error in axes["errors"].items(): errors[name + "." + axis] = error
                if "legacy" in axes["errors"]: errors[name] = axes["errors"]["legacy"]
                if requires_split_identity and not split:
                    values = {}
                    errors[name] = "源站改版后两列CSV指标身份不明确，不采用为旧六项输入"
            else:
                axes = _page_axes(raw)
                page_day, page_value, updated = axes["day"], axes["legacy"], axes["updated"]
                composite, split = axes["composite"], axes["split"]
                composites = {page_day: composite} if composite is not None else {}
                if updated.date() < page_day:
                    raise ValueError("网页日期或读数非法")
                values = {page_day: page_value} if page_value is not None else {}
                if requires_split_identity and not split:
                    values = {}
                    errors[name] = "源站改版后旧网页标签指标身份不明确，不采用为旧六项输入"
                latest_date = page_day
                for axis in ("legacy", "composite"):
                    if axes[axis + "_error"]: errors[name + "." + axis] = axes[axis + "_error"]
                if axes["legacy_error"]: errors[name] = axes["legacy_error"]
            now = datetime.now(BEIJING)
            newest_seen = max(newest_seen or latest_date, latest_date)
            if latest_date > now.date() or (updated is not None and updated > now):
                raise ValueError("来源日期/发布时间在未来")
            split_observed = split_observed or split
            observed = dict(values=values, updated=updated, composites=composites,
                            sha256=hashlib.sha256(raw).hexdigest())
            if values:
                sources[name] = {**observed, "latest": max(values)}
            else:
                invalid_snapshot = True  # wrong metric identity or corrupt six-component series
            if composites: reference_sources[name] = observed
        except Exception as exc:
            # Received but inconsistent dates cannot prove non-publication.
            # A valid T on the other source still takes precedence.
            invalid_snapshot = True
            errors[name] = f"{type(exc).__name__}: {exc}"
    fetched = datetime.now(BEIJING)
    page, csv_source = sources.get("page"), sources.get("csv")
    quality = "unavailable" if not sources else "single_source" if len(sources) == 1 else "matched"
    if len(sources) == 2 and (page["latest"] != csv_source["latest"] or not math.isclose(
            page["values"][page["latest"]], csv_source["values"][csv_source["latest"]], abs_tol=.005, rel_tol=0)):
        quality = "mismatch"
    warnings = []
    if quality == "single_source":
        warnings.append(f"仅取得{'CSV' if csv_source else '网页'}单侧数据，未完成双侧验证。")
    elif quality == "mismatch":
        warnings.append("CSV与网页不一致；优先可用的当日值，同日冲突采用CSV，未通过双侧验证。")
    elif quality == "unavailable":
        warnings.append("百分位CSV与网页均未取得合格数据；网格及合计目标未确认，日报继续。")
    # Prefer a source containing T. A latest webpage cannot prove a hole in CSV history.
    selected = next((name for name in ("csv", "page") if name in sources and signal_day in sources[name]["values"]), None)
    value = sources[selected]["values"][signal_day] if selected else None
    data_day = signal_day if selected else None
    fallback = {"fear_fallback_applied": False}
    status = "intraday_provisional" if mode == "intraday" else "same_day_post_close"
    if fetched.date() > signal_day:
        status = "retrospective_replay"
    close_proven = (page and page["latest"] == signal_day and page["updated"].date() == signal_day
                    and page["updated"] > datetime.combine(signal_day, time(15), tzinfo=BEIJING)
                    and value is not None and math.isclose(page["values"][signal_day], value, abs_tol=.005, rel_tol=0))
    close_unproven = (mode == "close" and value is not None and fetched.date() == signal_day and not close_proven)
    # Preserve the approved pre-close-page T-1 carry when the CSV contains it.
    preclose_page = (mode == "close" and page and page["latest"] == signal_day
                     and page["updated"] <= datetime.combine(signal_day, time(15), tzinfo=BEIJING))
    carry_candidate = signal_day >= INTRADAY_CARRY_FROM and mode == "intraday" and value is None
    if carry_candidate and invalid_snapshot:
        warnings.append("来源日期或结构异常，无法确认当日是否已发布，暂停沿用。")
    if (carry_candidate and page and page["latest"] < signal_day and
            page["updated"] <= datetime.combine(page["latest"], time(15), tzinfo=BEIJING)):
        invalid_snapshot = True
        warnings.append("网页读数未经该交易日收盘后更新，暂停沿用。")
    if signal_day >= SAME_DAY_REQUIRED_FROM and preclose_page:
        # The page explicitly dates this quote before the close. Preserve
        # the existing close-quality gate while waiting for a new reading.
        value, data_day, selected = None, None, None
    elif (signal_day < SAME_DAY_REQUIRED_FROM and (value is None or preclose_page)) or (
            carry_candidate and not invalid_snapshot
            and _continuous_session(started, signal_day) and _continuous_session(fetched, signal_day)
            and quality in {"matched", "single_source"}
            and newest_seen == previous_exchange_session(signal_day)):
        prior = previous_exchange_session(signal_day)
        prior_source = next((name for name in ("csv", "page") if name in sources and prior in sources[name]["values"]), None)
        if prior_source:
            if signal_day >= INTRADAY_CARRY_FROM:
                warnings.append(f"当日恐慌读数尚未发布，盘中暂用上一交易日 {prior} 的数据。")
            selected, data_day = prior_source, prior
            value = sources[selected]["values"][prior]
            status = CLOSE_FALLBACK_STATUS if mode == "close" else INTRADAY_FALLBACK_STATUS
            fallback.update(fear_fallback_applied=True, fear_previous_exchange_date=prior.isoformat(),
                            fear_fallback_reason="same_day_not_close_confirmed" if preclose_page else "same_day_not_published",
                            fear_fallback_timing="retrospective_replay" if fetched.date() > signal_day else "same_day_post_close" if mode == "close" else "intraday")
    if value is not None and close_unproven and not fallback["fear_fallback_applied"]:
        status = "same_day_unverified_close"
        warnings.append("未取得该读数的收盘后发布证明；按实际采集的当日观察值用于模型，不声称官网已确认收盘值。")
    if mode == "intraday" and (fetched.date() != signal_day or fetched.time() >= time(15)):
        value, data_day = None, None
        fallback = {"fear_fallback_applied": False}
        warnings.append("盘中真实采集窗口已结束。")
    if value is not None and not page and not close_unproven:
        warnings.append("网页发布时间未取得，未核实收盘后发布证明。")
    if value is None:
        status = "unavailable"
        warnings.append(
            f"信号日 {signal_day} 的恐慌读数尚待核验，网格及合计目标待确认。"
            if signal_day >= SAME_DAY_REQUIRED_FROM else
            "没有当日或严格上一交易日的合格百分位读数；网格及合计目标未确认。"
        )
    latest = sources[selected]["latest"] if selected else max((s["latest"] for s in sources.values()), default=None)
    observed_days = {signal_day}
    if csv_source:
        observed_days.add(previous_exchange_session(signal_day))
    split_metadata = {}
    if split_observed:
        # The renamed six-component series alone feeds the existing strategy.
        # The new 50/50 composite is an independently dated display observation.
        candidates = [(d, name, v) for name, s in reference_sources.items()
                      for d, v in s["composites"].items() if d <= signal_day]
        latest_day = max((d for d, _, _ in candidates), default=None)
        chosen = next(((name, v) for d, name, v in candidates if d == latest_day), (None, None))
        composite_source, composite_value = chosen
        reference_page = reference_sources.get("page")
        updated = reference_page["updated"] if reference_page and latest_day in reference_page["composites"] else None
        comparison = {name: s["composites"][latest_day] for name, s in reference_sources.items()
                      if latest_day in s["composites"]}
        composite_quality = ("single_source" if len(comparison) == 1 else
                             "matched" if comparison and max(comparison.values()) - min(comparison.values()) <= .005 else "unavailable" if not comparison else "mismatch")
        split_metadata = {
            "fear_strategy_metric": "legacy_six_component_sentiment",
            "fear_composite_reference": {
                "value": composite_value, "data_date": latest_day.isoformat() if latest_day else None,
                "page_updated_at": updated.isoformat(timespec="minutes") if updated else None,
                "retrieved_at": fetched.isoformat(timespec="seconds"),
                "selected_source": composite_source, "cross_validation": composite_quality,
                "source_values": comparison, "role": "reference_only",
                "formula": "50% short-term sentiment + 50% five-index price pressure",
                "errors": {key: value for key, value in errors.items() if "composite" in key},
            },
        }
        legacy_text = f"{value:g}（数据日{data_day}）" if value is not None else "N/A（缺少合格读数）"
        composite_text = f"{composite_value:g}（数据日{latest_day}）" if composite_value is not None else "N/A"
        warnings.append(f"旧版六项情绪（现列short_term_sentiment）：{legacy_text}，用于信号日适用的网格规则；"
                        f"新增综合恐贪：{composite_text}，仅观察，不参与网格；新版双侧状态{composite_quality}；"
                        f"页面更新时间{updated.isoformat(timespec='minutes') if updated else 'N/A'}；"
                        "源站可能修订旧口径历史值，原账本原值不回写。")
        if composite_value is None:
            warnings.append("新增综合缺项原因：" + str(split_metadata["fear_composite_reference"]["errors"] or "来源未取得合格新增读数"))
    return {
        "fear_source_policy_revision": SOURCE_POLICY_REVISION,
        "fear_greed_index": value, "fear_data_date": data_day.isoformat() if data_day else None,
        "fear_data_status": status, "fear_retrieved_at": fetched.isoformat(timespec="seconds"),
        "fear_fetch_started_at": started.isoformat(timespec="seconds"),
        "fear_available_sources": list(sources), "fear_selected_source": selected,
        "fear_cross_validation": quality, "fear_source_warning": " ".join(warnings),
        "fear_source_errors": errors, "fear_source_url": {"csv": CSV_URL, "page": PAGE_URL}.get(selected),
        "fear_csv_sha256": csv_source["sha256"] if csv_source else None,
        "fear_page_sha256": page["sha256"] if page else None,
        "fear_page_updated_at": page["updated"].isoformat(timespec="minutes") if page else None,
        "fear_page_data_date": page["latest"].isoformat() if page else None,
        "fear_page_value": page["values"][page["latest"]] if page else None,
        "fear_csv_latest_date": csv_source["latest"].isoformat() if csv_source else None,
        "fear_csv_latest_value": csv_source["values"][csv_source["latest"]] if csv_source else None,
        "fear_csv_observations": {d.isoformat(): v for d, v in csv_source["values"].items()
                                  if d in observed_days} if csv_source else None,
        "fear_latest_available_date": latest.isoformat() if latest else None,
        "fear_unavailable_reason": " ".join(warnings) if value is None else None, **fallback, **split_metadata,
    }
