"""Independent expiry checks. Rule checks are never monthly notice evidence."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo

import ic_im_adjusted_put_migration_v1 as terms_parser
import ic_im_sse_contract_identity_v1 as sse_identity

REVISION = "expiry_source_completion_20261112_v3"
EFFECTIVE_SIGNAL_DATE = date(2026, 11, 12)
SSE_PAIRED_PROVIDER = "SSE_current_quote_previous_session_master"
SSE_PAIRED_MAX_DELAY = timedelta(minutes=20)
SSE_SESSION_CLOCK_EFFECTIVE_DATE = date(2026, 12, 3)
SINA_SPLIT_EFFECTIVE_DATE = date(2026, 12, 4)
NEXT_SESSION_LISTING_EFFECTIVE_DATE = date(2026, 11, 20)
CFFEX_RULE_SOURCES = (
    "https://www.cffex.com.cn/u/cms/www/oldsys/W020150327602765131821.pdf",
    "https://www.cffex.com.cn/u/cms/www/202207/182020307zry.pdf",
    "https://www.cffex.com.cn/u/cms/www/202207/1820311129r5.pdf",
)


class ExpiryEvidenceConflict(RuntimeError):
    """Positive contradictory evidence must not disappear through failover."""


class ExpiryMasterUnavailable(RuntimeError):
    """No applicable dated master; another independently dated source may work."""


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ExpiryEvidenceConflict("SSE主表JSON含重复字段")
        result[key] = value
    return result


def verify_sse_chain(frame, payload, *, as_of, month, model_expiry, observation_clock=None,
                     next_exchange_session=None, exchange_session_on_or_after=None):
    """Bind every quote identity to a same-day real SSE master row."""
    if type(as_of) is not date or type(model_expiry) is not date:
        raise ExpiryEvidenceConflict("SSE到期核验缺少明确市场日或模型日期")
    if not isinstance(month, str) or re.fullmatch(r"20[0-9]{2}(?:0[1-9]|1[0-2])", month) is None:
        raise ExpiryEvidenceConflict("SSE到期核验月份无效")
    if model_expiry.strftime("%Y%m") != month:
        raise ExpiryEvidenceConflict("SSE模型到期日不属于请求月份")
    observed_day = as_of
    if observation_clock is not None:
        if (not isinstance(observation_clock, datetime) or observation_clock.tzinfo is None
                or observation_clock.utcoffset() is None):
            raise ExpiryEvidenceConflict("SSE主表缺少明确的实际观察时刻")
        observed_day = observation_clock.astimezone(ZoneInfo("Asia/Shanghai")).date()
        if observed_day < as_of:
            raise ExpiryEvidenceConflict("SSE参考市场日晚于实际观察日")
    try:
        if not isinstance(payload, dict) or not isinstance(payload.get("result"), list) or not payload["result"]:
            raise ExpiryMasterUnavailable("SSE当日主表为空，不能确认实际到期日")
        rows = payload["result"]
        snapshot_dates = {terms_parser.day(row["TIMESAVE"]) for row in rows}
        if len(snapshot_dates) != 1:
            raise ExpiryEvidenceConflict("SSE主表实际TIMESAVE混合")
        snapshot_day = next(iter(snapshot_dates))
        if snapshot_day > observed_day:
            raise ExpiryEvidenceConflict("SSE主表实际TIMESAVE晚于实际观察日")
        # Validate this current table's own identities and actual expiry first.
        # A different reference date must not hide contradictory expiry fields.
        next_listing = None
        if (as_of >= NEXT_SESSION_LISTING_EFFECTIVE_DATE and snapshot_day == as_of
                and observed_day == as_of and observation_clock is not None
                and observation_clock.astimezone(ZoneInfo("Asia/Shanghai")).time() >= time(15, 30)
                and type(next_exchange_session) is date and next_exchange_session > as_of):
            next_listing = next_exchange_session
        elif (observation_clock is not None and observed_day == as_of
              and NEXT_SESSION_LISTING_EFFECTIVE_DATE <= snapshot_day < as_of
              and exchange_session_on_or_after is not None
              and exchange_session_on_or_after(snapshot_day) == snapshot_day
              and exchange_session_on_or_after(snapshot_day + timedelta(days=1)) == as_of):
            # A previous session's validated announcement can still be in the
            # live master. Parse it on its real date before rejecting this
            # snapshot as unavailable; it cannot prove any current quote.
            for row in rows:
                if (row.get("UNDERLYING_TYPE") != "EBS" or
                        re.fullmatch(r"[^()]+\(510500\)", str(row.get("SECURITYNAMEBYID"))) is None):
                    raise ExpiryEvidenceConflict(
                        f"SSE前一交易日主表标的冲突: SECURITY_ID={str(row.get('SECURITY_ID'))[:16]!r} "
                        f"TIMESAVE={snapshot_day}")
            next_listing = as_of
        terms = terms_parser.master_terms(payload, as_of=snapshot_day,
                                          announced_next_session=next_listing)
    except ExpiryMasterUnavailable:
        raise
    except (RuntimeError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ExpiryEvidenceConflict(f"SSE主表身份或真实到期字段无效：{exc}") from exc
    for term in terms.values():
        if term.expiry.strftime("%Y%m") != month or term.contract[7:11] != month[2:]:
            raise ExpiryEvidenceConflict("SSE主表返回了请求月份以外的合约")
        if term.expiry != model_expiry:
            raise ExpiryEvidenceConflict("SSE主表真实到期日与模型日期冲突")
    # The after-close master may announce standard contracts for the next
    # approved session. Retain and validate all rows, but today's quote set
    # must match only the currently listed rows, with no future security.
    announced = sorted(security for security, term in terms.items() if term.availability_day is None)
    if announced:
        terms = {security: term for security, term in terms.items() if security not in announced}
    if snapshot_day != as_of:
        raise ExpiryMasterUnavailable(f"SSE当前主表TIMESAVE={snapshot_day}不能证明参考日{as_of}，禁止重标来源日期")
    needed = {"contract", "security_id", "strike"}
    if not needed.issubset(frame.columns) or frame.empty:
        raise ExpiryEvidenceConflict("SSE行情链缺少可核验证券身份")
    seen = set()
    for row in frame.to_dict("records"):
        security = row["security_id"]
        term = terms.get(security)
        try:
            strike = terms_parser.number(row["strike"], positive=True)
        except RuntimeError as exc:
            raise ExpiryEvidenceConflict("SSE行情链行权价无效") from exc
        if (not isinstance(security, str) or security in seen or term is None
                or row["contract"] != term.contract or strike != term.strike):
            raise ExpiryEvidenceConflict("SSE行情链与主表证券ID/合约/行权价冲突")
        if term.contract[11] == "M" and term.unit != 10000:
            raise ExpiryEvidenceConflict("SSE标准合约单位与真实主表冲突")
        seen.add(security)
    if seen != set(terms):
        raise ExpiryEvidenceConflict("SSE行情链与完整当日主表证券集合不一致")
    result = frame.copy()
    result["expiry"] = model_expiry
    result.attrs["expiry_evidence"] = {
        "revision": REVISION, "source": "SSE_dated_contract_master",
        "as_of": as_of.isoformat(), "month": month,
        "actual_expiry": model_expiry.isoformat(),
        "date_fields": ["EXPIRE_DATE", "EXERCISE_DATE", "END_DATE"],
        "master_sha256": terms_parser.payload_hash(payload),
        "delivery_date_used_as_expiry": False,
    }
    if announced:
        result.attrs["expiry_evidence"].update(
            announced_next_session=next_listing.isoformat(),
            excluded_not_yet_listed_security_ids=announced,
        )
    return result


def _paired_intraday_time(value):
    return time(9, 30) <= value < time(11, 30) or time(13, 0) <= value < time(15, 0)


def _sse_quote_clock(payload):
    raw_day, raw_time = str(payload["date"]), str(payload["time"])
    if (re.fullmatch(r"(?:[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2})", raw_day) is None
            or re.fullmatch(r"[0-9]{6}", raw_time) is None):
        raise ValueError("malformed SSE quote clock")
    return date.fromisoformat(raw_day), datetime.strptime(raw_time, "%H%M%S").time()


def validate_sse_option_quote_time(payload, *, as_of, observed_at, close_only=False):
    """Require an observed close or a recent quote in the same trading session."""
    if payload is None or (isinstance(payload, dict) and (payload.get("date") is None or payload.get("time") is None)):
        raise ExpiryMasterUnavailable("未取得带日期及时间的上交所510500期权行情")
    try:
        quote_day, clock = _sse_quote_clock(payload)
        if observed_at.utcoffset() is None:
            raise ValueError("missing observation timezone")
        observed = observed_at.astimezone(ZoneInfo("Asia/Shanghai"))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ExpiryEvidenceConflict("上交所510500期权行情日期或时间格式无效") from exc
    quote_time = datetime.combine(quote_day, clock, observed.tzinfo)
    if quote_day > as_of or quote_time > observed:
        raise ExpiryEvidenceConflict("上交所510500期权行情晚于信号日或实际观察时刻")
    if quote_day != as_of:
        raise ExpiryMasterUnavailable("上交所510500期权行情尚未更新至信号日")
    if close_only or observed.date() > as_of or observed.time() >= time(15):
        if clock < time(15):
            raise ExpiryMasterUnavailable("上交所510500期权尚无同日收盘行情")
    elif (not _paired_intraday_time(observed.time()) or not _paired_intraday_time(clock)
          or (clock < time(13)) != (observed.time() < time(13))
          or observed - quote_time > SSE_PAIRED_MAX_DELAY):
        raise ExpiryMasterUnavailable("上交所510500期权行情不在同一连续交易时段或超过20分钟")
    return quote_time


def validate_sse_paired_quote_time(quotes, *, as_of, observed_at):
    """Return chain time only when the receipt or consumption clock proves freshness."""
    zone = ZoneInfo("Asia/Shanghai")
    if not isinstance(observed_at, datetime) or observed_at.utcoffset() is None:
        raise ExpiryMasterUnavailable("SSE双证据缺少带时区的行情接收时刻")
    observed = observed_at.astimezone(zone)
    if not _paired_intraday_time(observed.time()):
        raise ExpiryMasterUnavailable("SSE双证据只接受连续交易时段内的真实盘中接收")
    try:
        quote_day = terms_parser.day(quotes["date"])
        raw_time = str(quotes["time"])
        if not re.fullmatch(r"[0-9]{1,6}", raw_time):
            raise ValueError("invalid clock")
        clock = datetime.strptime(raw_time.zfill(6), "%H%M%S").time()
    except (KeyError, RuntimeError, TypeError, ValueError) as exc:
        raise ExpiryMasterUnavailable("SSE双证据缺少有效当日行情时间") from exc
    if quote_day != as_of or observed.date() != as_of:
        raise ExpiryMasterUnavailable("SSE双证据行情错日")
    if not _paired_intraday_time(clock) or (clock < time(13)) != (observed.time() < time(13)):
        raise ExpiryMasterUnavailable("SSE双证据行情与接收必须处于同一连续交易时段")
    delay = observed - datetime.combine(as_of, clock, tzinfo=zone)
    if delay < timedelta(0) or delay > SSE_PAIRED_MAX_DELAY:
        raise ExpiryMasterUnavailable("SSE双证据行情时间晚于校验时刻或超过20分钟新鲜度")
    return raw_time.zfill(6)


def _paired_quote_value(value):
    """Numeric comparison with optional, explicitly missing daily fields."""
    if value is None or type(value) is str and not value.strip():
        return None
    if isinstance(value, bool):
        raise ExpiryEvidenceConflict("SSE双证据行情数值不能为布尔值")
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ExpiryEvidenceConflict("SSE双证据行情数值无效") from exc
    if number.is_nan():
        return None
    if not number.is_finite():
        raise ExpiryEvidenceConflict("SSE双证据行情数值非有限")
    return number


def verify_sse_paired_chain(frame, master, quotes, *, as_of, month, model_expiry,
                            quote_observed_at, exchange_session_on_or_after):
    """Bind current exchange quotes to a preceding exchange session's static terms."""
    if (type(as_of) is not date or type(model_expiry) is not date
            or model_expiry.strftime("%Y%m") != month or model_expiry < as_of):
        raise ExpiryEvidenceConflict("SSE双证据合约月份或实际到期视界无效")
    quote_time = validate_sse_paired_quote_time(quotes, as_of=as_of, observed_at=quote_observed_at)
    if not callable(exchange_session_on_or_after):
        raise ExpiryMasterUnavailable("SSE双证据缺少正式交易日历")
    rows = master.get("result") if isinstance(master, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ExpiryMasterUnavailable("SSE双证据缺少前一交易日主表")
    try:
        days = {terms_parser.day(row["TIMESAVE"]) for row in rows}
        if len(days) != 1:
            raise ExpiryEvidenceConflict("SSE双证据主表混合日期")
        master_day = next(iter(days))
        if (master_day >= as_of or exchange_session_on_or_after(master_day) != master_day
                or exchange_session_on_or_after(master_day + timedelta(days=1)) != as_of):
            raise ExpiryMasterUnavailable("SSE双证据主表并非前一交易日")
        if any(row["UNDERLYING_TYPE"] != "EBS"
               or re.fullmatch(r"[^()]+\(510500\)", str(row["SECURITYNAMEBYID"])) is None
               for row in rows):
            raise ExpiryEvidenceConflict("SSE双证据主表标的身份冲突")
        terms = terms_parser.master_terms(master, as_of=master_day, announced_next_session=as_of)
        quote_rows = sse_identity.validate_chain_rows(quotes, month[2:])
    except (ExpiryMasterUnavailable, ExpiryEvidenceConflict):
        raise
    except (KeyError, RuntimeError, TypeError, ValueError) as exc:
        raise ExpiryEvidenceConflict(f"SSE双证据主表或当日完整行情无效：{exc}") from exc
    fields = ("contract", "last", "chg_rate", "pre_settle", "strike", "security_id")
    if (not set(fields).issubset(frame.columns) or frame.empty or frame["security_id"].duplicated().any()):
        raise ExpiryEvidenceConflict("SSE双证据行情缺少完整唯一证券身份")
    checked = {row[5]: row for row in quote_rows}
    if set(frame["security_id"]) != set(checked):
        raise ExpiryEvidenceConflict("SSE双证据当日原始行情和使用链证券全集不一致")
    if any(term.expiry != model_expiry or term.contract[7:11] != month[2:] for term in terms.values()):
        raise ExpiryEvidenceConflict("SSE双证据前日主表到期日或月份冲突")
    security_by_contract = {term.contract: security for security, term in terms.items()}
    for row in frame.to_dict("records"):
        security = row["security_id"]
        raw = checked[security]
        term = terms.get(security)
        if (row["contract"] != raw[0]
                or any(_paired_quote_value(row[field]) != _paired_quote_value(raw[i])
                       for i, field in enumerate(fields[1:5], 1))):
            raise ExpiryEvidenceConflict("SSE双证据合约、到期日、行权价或行情字段冲突")
        if (security_by_contract.get(raw[0], security) != security
                or (term is not None and
                    (raw[0] != term.contract or terms_parser.number(raw[4], positive=True) != term.strike))):
            raise ExpiryEvidenceConflict("SSE双证据证券ID、合约代码或行权价冲突")
    if set(checked) != set(terms):
        # A roster gap alone may reflect additions or retirements since the
        # earlier master. It cannot certify this chain or block another source.
        raise ExpiryMasterUnavailable("SSE前日主表与当日行情证券全集覆盖不一致")
    result = frame.copy()
    result["expiry"] = model_expiry
    result.attrs["expiry_evidence"] = {
        "revision": REVISION, "source": SSE_PAIRED_PROVIDER,
        "as_of": as_of.isoformat(), "month": month,
        "actual_expiry": model_expiry.isoformat(),
        "date_fields": ["EXPIRE_DATE", "EXERCISE_DATE", "END_DATE"],
        "master_date": master_day.isoformat(),
        "master_sha256": terms_parser.payload_hash(master),
        "quote_sha256": terms_parser.payload_hash(quotes),
        "quote_time": quote_time,
        "quote_observed_at": quote_observed_at.isoformat(),
        "delivery_date_used_as_expiry": False,
    }
    return result

def sina_split_details_missing_terms(packets):
    """Match the known 51-field CON_OP schema that omits both contract terms."""
    return bool(packets) and all(
        isinstance(detail, str) and len(fields := detail.split(",")) == 51
        and fields[43] == "" and fields[7] == "0.0000"
        for _, detail in packets
    )


def sina_split_put_strikes(packets, identities, quote, *, as_of, month, observed_at):
    """Authenticate blank Sina option terms using the independently dated SSE close."""
    if (type(as_of) is not date or as_of < SINA_SPLIT_EFFECTIVE_DATE
            or not sina_split_details_missing_terms(packets)):
        raise ExpiryEvidenceConflict("新浪缺字段详情不符合已核验报文形态")
    validate_sse_option_quote_time(quote, as_of=as_of, observed_at=observed_at, close_only=True)
    if quote.get("list") == [] and all(type(quote.get(key)) is int and quote[key] == 0
                                        for key in ("total", "begin", "end")):
        raise ExpiryMasterUnavailable("上交所已返回同日收盘时刻，但未提供510500期权报价")
    try:
        projected = sse_identity.validate_chain_rows(quote, month[2:])
    except (TypeError, ValueError, RuntimeError, AttributeError) as exc:
        raise ExpiryEvidenceConflict("新浪缺字段佐证的上交所收盘行情无效") from exc
    official = {str(row[5]): row for row in projected if str(row[0]).startswith("510500P")}
    expected = {item[0] for item in packets}
    if (not isinstance(identities, dict) or set(identities) != expected
            or len(expected) != len(packets) or set(official) != expected):
        raise ExpiryEvidenceConflict("新浪两份数据与上交所当日Put证券全集不一致")
    strikes = {}
    for security_id, detail in packets:
        try:
            fields = detail.split(",")
            identity = identities[security_id].split(",")
            contract, sse_price, strike = official[security_id][0], official[security_id][1], official[security_id][4]
            if (fields[36].strip() != "510500" or fields[45] != "P"
                    or len(identity) != 17 or identity[12] != contract or identity[16] != "M"
                    or re.fullmatch(rf"510500P{month[2:]}M[0-9]{{5}}", contract) is None):
                raise ValueError("invalid identity or explicit contract type")
            strike = terms_parser.number(strike, positive=True)
            if (terms_parser.number(identity[13], positive=True) != strike
                    or Decimal(contract[-5:]) / 1000 != strike
                    or terms_parser.number(fields[2]) != terms_parser.number(sse_price)):
                raise ValueError("price or strike conflict")
            strikes[security_id] = strike
        except (IndexError, KeyError, AttributeError, TypeError, ValueError, RuntimeError, InvalidOperation) as exc:
            raise ExpiryEvidenceConflict(f"新浪详情、身份与上交所收盘字段冲突: {security_id}") from exc
    return strikes


def verify_recorded_chain(frame, stamp, proof, *, as_of, month, observation_clock,
                          model_expiry=None, next_exchange_session=None,
                          exchange_session_on_or_after=None):
    """Recheck raw provider evidence on every post-adoption archive consumption."""
    if (not isinstance(proof, dict) or proof.get("revision") != REVISION
            or proof.get("day") != as_of.isoformat() or proof.get("month") != month
            or not isinstance(stamp, dict)):
        raise ExpiryEvidenceConflict("原日到期来源身份/版本/月日不一致")
    provider = proof.get("provider")
    if provider == "SSE":
        if stamp.get("source") != "上交所行情接口" or stamp.get("expiry_evidence_source") == SSE_PAIRED_PROVIDER:
            raise ExpiryEvidenceConflict("原日期权链与SSE到期来源不一致")
        if as_of >= SSE_SESSION_CLOCK_EFFECTIVE_DATE:
            validate_sse_option_quote_time(stamp, as_of=as_of, observed_at=observation_clock)
        try:
            actual = terms_parser.day(proof["payload"]["result"][0]["EXPIRE_DATE"])
        except (KeyError, IndexError, TypeError, RuntimeError) as exc:
            raise ExpiryEvidenceConflict("原日SSE实际到期字段缺失") from exc
        expected = model_expiry or actual
        result = verify_sse_chain(frame, proof["payload"], as_of=as_of,
                                  month=month, model_expiry=expected,
                                  observation_clock=observation_clock,
                                  next_exchange_session=next_exchange_session)
    elif provider == SSE_PAIRED_PROVIDER:
        try:
            quote_observed_at = datetime.fromisoformat(proof["quote_observed_at"])
            master, quotes = proof["payload"], proof["quotes"]
            actual = terms_parser.day(master["result"][0]["EXPIRE_DATE"])
            zone = ZoneInfo("Asia/Shanghai")
            if observation_clock.utcoffset() is None:
                raise ExpiryEvidenceConflict("原日SSE双证据归档观察缺少时区")
            observed = observation_clock.astimezone(zone)
            if observed.date() != as_of or not _paired_intraday_time(observed.time()):
                raise ExpiryEvidenceConflict("原日SSE双证据仅可用于盘中归档观察")
            if quote_observed_at > observation_clock:
                raise ExpiryEvidenceConflict("原日SSE双证据报价接收时刻晚于归档观察")
            if (stamp.get("source") != "上交所行情接口"
                    or stamp.get("expiry_evidence_source") != SSE_PAIRED_PROVIDER
                    or terms_parser.day(stamp.get("date")) != as_of
                    or stamp.get("time") != validate_sse_paired_quote_time(quotes, as_of=as_of, observed_at=quote_observed_at)):
                raise ExpiryEvidenceConflict("原日SSE双证据行情来源、日期或时间冲突")
            expected = model_expiry or actual
        except (ExpiryEvidenceConflict, ExpiryMasterUnavailable):
            raise
        except (KeyError, IndexError, RuntimeError, TypeError, ValueError) as exc:
            raise ExpiryEvidenceConflict("原日SSE双证据原件或时钟缺失") from exc
        result = verify_sse_paired_chain(
            frame, master, quotes, as_of=as_of, month=month, model_expiry=expected,
            quote_observed_at=quote_observed_at, exchange_session_on_or_after=exchange_session_on_or_after)
        if stamp.get("identity_master_date") != result.attrs["expiry_evidence"]["master_date"]:
            raise ExpiryEvidenceConflict("原日SSE双证据主表日期与报告冲突")
        validate_sse_paired_quote_time(quotes, as_of=as_of, observed_at=observation_clock)
    elif provider == "Sina":
        if not str(stamp.get("source", "")).startswith("新浪财经期权详报价"):
            raise ExpiryEvidenceConflict("原日期权链与Sina到期来源不一致")
        ids, packets = proof.get("listed_ids"), proof.get("packets")
        if (not isinstance(ids, list) or not ids or len(ids) != len(set(ids))
                or any(not isinstance(s, str) or re.fullmatch(r"[0-9]{8}", s) is None for s in ids)
                or not isinstance(packets, list) or len(packets) != len(ids)):
            raise ExpiryEvidenceConflict("原日Sina挂牌/详情集合无效")
        split = proof.get("split_identity")
        split_strikes = None
        if split is not None:
            if not isinstance(split, dict) or set(split) != {"identities", "sse_close"}:
                raise ExpiryEvidenceConflict("原日Sina缺字段佐证归档无效")
            if any(not isinstance(packet, (list, tuple)) or len(packet) != 2 for packet in packets):
                raise ExpiryEvidenceConflict("原日Sina详情报文结构无效")
            split_strikes = sina_split_put_strikes(packets, split["identities"], split["sse_close"],
                                                   as_of=as_of, month=month, observed_at=observation_clock)
        parsed, seen, actuals = {}, set(), set()
        for packet in packets:
            if not isinstance(packet, (list, tuple)) or len(packet) != 2:
                raise ExpiryEvidenceConflict("原日Sina详情报文结构无效")
            security, text = packet
            if not isinstance(security, str) or security in seen or security not in ids or not isinstance(text, str):
                raise ExpiryEvidenceConflict("原日Sina详情证券集合缺失、重复或越界")
            seen.add(security)
            fields = text.split(",")
            if (len(fields) <= 46 or fields[36].strip() != "510500"
                    or (split_strikes is None and fields[43] not in {"M", "A"}) or fields[45] != "P"):
                raise ExpiryEvidenceConflict("原日Sina详情标的/类型无效")
            try:
                actual = terms_parser.day(fields[46])
                strike = split_strikes[security] if split_strikes is not None else terms_parser.number(fields[7], positive=True)
                price = terms_parser.number(fields[2])
                observed = datetime.strptime(fields[32], "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=observation_clock.tzinfo)
            except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
                raise ExpiryEvidenceConflict("原日Sina完整到期日/行情字段无效") from exc
            if (actual.strftime("%Y%m") != month or observed > observation_clock):
                raise ExpiryEvidenceConflict("原日Sina实际月份、行情日或观察时间冲突")
            actuals.add(actual)
            if split_strikes is not None or fields[43] == "M":
                contract = f"510500P{month[2:]}M{int(round(float(strike)*1000)):05d}"
                if strike != terms_parser.number(int(round(float(strike)*1000))/1000):
                    raise ExpiryEvidenceConflict("原日Sina标准行权价精度冲突")
                parsed[security] = (contract, strike, price, observed)
        if seen != set(ids) or len(actuals) != 1:
            raise ExpiryEvidenceConflict("原日Sina挂牌详情或实际到期日不一致")
        actual = next(iter(actuals))
        expected = model_expiry or actual
        if (expected != actual or frame.empty or len(frame) != len(parsed)
                or set(frame["security_id"]) != set(parsed)):
            raise ExpiryEvidenceConflict("原日Sina链证券集合或模型到期日冲突")
        latest = max(item[3] for item in parsed.values())
        if (str(stamp.get("date", "")).replace("-", "") != latest.strftime("%Y%m%d")
                or str(stamp.get("time", "")).replace(":", "") != latest.strftime("%H%M%S")):
            raise ExpiryEvidenceConflict("原日Sina总体时刻与原始详情最大M合约时刻冲突")
        # Unconsumed stale rows remain visible. Selection still enforces each
        # consumed row's exact timestamp, independently of this aggregate stamp.
        for row in frame.to_dict("records"):
            item = parsed[row["security_id"]]
            if (row["contract"] != item[0]
                    or terms_parser.number(row["strike"], positive=True) != item[1]
                    or terms_parser.number(row["last"]) != item[2]
                    or row.get("source_stamp") != item[3]):
                raise ExpiryEvidenceConflict("原日Sina链与原始详情身份/报价/时刻冲突")
        result = frame.copy(deep=True)
    else:
        raise ExpiryEvidenceConflict("原日到期来源缺失或未授权")
    if "expiry" not in frame or any(type(value) is not date or value != expected for value in frame["expiry"]):
        raise ExpiryEvidenceConflict("原日期权链缺少实际到期列或与来源冲突")
    return result


def verify_cffex_rule_date(year, month, model_expiry, is_trading_day):
    """Independent arithmetic, sharing only the approved session input."""
    if type(year) is not int or type(month) is not int or type(model_expiry) is not date:
        raise ExpiryEvidenceConflict("CFFEX规则日期输入无效")
    fifteenth = date(year, month, 15)
    expected = fifteenth + timedelta(days=(4-fifteenth.weekday()) % 7)
    for _ in range(32):
        if is_trading_day(expected):
            break
        expected += timedelta(days=1)
    else:
        raise ExpiryEvidenceConflict("CFFEX到期规则无法在有界交易日范围内核验")
    if expected != model_expiry:
        raise ExpiryEvidenceConflict("CFFEX第三个周五顺延规则与模型日期冲突")
    return {"source": "CFFEX_contract_rule_with_accepted_session_calendar",
            "expiry": expected.isoformat(), "rule_sources": list(CFFEX_RULE_SOURCES),
            "independent_monthly_notice_verified": False}
