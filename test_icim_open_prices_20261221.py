"""Controlled dated opening quotes. Never fetch live prices or write a ledger."""
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from email.utils import format_datetime
import io
import json
import zipfile

import numpy as np
import pandas as pd
import pytest
import requests

import poe_ic_im_mainline_v1_4_bot as bot

DAY = date(2026, 12, 22)
DECISION = date(2026, 12, 21)
CLOCK = datetime(2026, 12, 22, 18, tzinfo=bot.BEIJING)
CODE = "MO2703-P-6200"
FUTURE = "IM2703"


def _anchor(route):
    a = bot.v14_policy.default_extension("IM")
    a.update(post_core_contract=FUTURE, post_core_put_contract=CODE, verified_parent_puts=3,
             verified_core_put_qty_normalized=1.5, verified_momentum_put_qty_normalized=0.,
             v14_core_put_entry_premium=90., v14_core_put_profit3x_eligible=True)
    if route == "ordinary":
        core = dict(changed=True, old_contract=CODE, new_contract=CODE, old_qty=1.5, new_qty=2.)
        mom = dict(changed=False, old_contract=None, new_contract=None, old_qty=0., new_qty=0.)
        a["v14_ordinary_put_pending"] = dict(product="IM", signal_day=DECISION, execution_day=DAY,
                                              legs=dict(core=core, momentum=mom), parent_puts=4)
    elif route == "profit3x":
        a.update(v14_profit_pending=True, v14_profit_trigger_day=DECISION, v14_profit_execution_day=DAY,
                 v14_profit_old_contract=CODE, v14_profit_reentry_contract=CODE,
                 v14_profit_old_qty=1.5, v14_profit_reentry_qty=1.5)
    else:
        signal = dict(market_date=DECISION, next_trade_date=DAY, core_eod_contract=FUTURE)
        target = dict(v14_short_put_contract=CODE, v14_short_put_qty_normalized=1.5,
                      v14_short_put_entry_premium=255.)
        pending = bot.put_execution.short_plan("IM", signal, a, target, "ENTER_SHORT_PUT")
        a.update(target)
        a.update(v14_route_state="short_put", v14_short_put_cost_basis="pending_dated_open",
                 v14_short_put_entry_premium=None, v14_short_put_open_pending=pending)
    bot.v14_policy.validate_extension("IM", a)
    return a


def _frame(contract=CODE, **change):
    row = dict(instrument=contract, source_date=DAY, source="中金所官方",
               volume=1, openprice=280., pricing_basis="source_last_quote")
    row.update(change)
    frame = pd.DataFrame([row])
    frame.attrs.update(source_date=DAY, source="中金所官方")
    return frame


def _exercise(monkeypatch, route, chain, *, future=None, accepted=False):
    anchor = _anchor(route)
    before = deepcopy(anchor)
    monkeypatch.setitem(bot.LIVE_CONTINUATION_ANCHOR, "IM", anchor)
    if route == "ordinary":
        monkeypatch.setattr(bot, "fetch_cffex_quotes", lambda *a: chain)
        event = bot._v14_ordinary_open_evidence("IM", DAY, CLOCK)
    else:
        cache = {"MO": chain, "IM": _frame(FUTURE) if future is None else future}
        event, = bot._v14_project_committed_opens("IM", DAY, CLOCK, cache)
        assert event["kind"] == route
    if not accepted:
        assert event["status"] == bot.put_execution.RETRY_OPEN_STATUS, event
        assert bot.LIVE_CONTINUATION_ANCHOR["IM"] == before
        assert "prices" not in event
    else:
        assert event["status"] == "confirmed_open_research_price", event
        assert event["prices"][0]["openprice"] == 280.
        if route == "ordinary":
            after = bot.v14_policy.project_ordinary_open("IM", anchor, event["plan"], event["prices"])
            assert after["v14_core_put_entry_premium"] == (90. * 1.5 + 280. * .5) / 2
        elif route == "profit3x":
            assert bot.LIVE_CONTINUATION_ANCHOR["IM"]["v14_core_put_entry_premium"] == 280.
        else:
            assert bot.LIVE_CONTINUATION_ANCHOR["IM"]["v14_short_put_entry_premium"] == 280.
    return event


@pytest.mark.parametrize("route", ["ordinary", "profit3x", "short_put"])
@pytest.mark.parametrize("change", [
    {}, dict(openprice=True), dict(openprice=np.bool_(True)), dict(openprice=0.),
    dict(openprice=-1.), dict(openprice=np.inf), dict(openprice=np.nan), dict(openprice="1_0"),
    dict(volume=True), dict(volume=0), dict(volume=None), dict(volume=.5),
    dict(source_date=DECISION), dict(source="东方财富"),
    dict(pricing_basis="live_bid_ask_mid_estimate_zero_volume"),
    dict(pricing_basis="official_settlement_estimate_zero_volume"),
])
def test_dated_open_checks_consumed_row(monkeypatch, route, change):
    _exercise(monkeypatch, route, _frame(**change), accepted=not change)


def test_short_entry_requires_both_traded_legs(monkeypatch):
    _exercise(monkeypatch, "short_put", _frame(), future=_frame(FUTURE, volume=0))
    _exercise(monkeypatch, "short_put", _frame(), future=_frame(FUTURE, openprice=True))


def test_duplicate_and_missing_row(monkeypatch):
    chain = _frame()
    _exercise(monkeypatch, "profit3x", pd.concat([chain, chain]))
    _exercise(monkeypatch, "ordinary", chain.drop(columns="volume"))
    _exercise(monkeypatch, "ordinary", chain.drop(columns="source_date"))


def test_legacy_direct_profit_entry_cannot_bypass_quote_check():
    a = _anchor("profit3x")
    signal = dict(market_date=DAY, close_confirmed=True, core_put_target_qty_normalized=1.5)
    with pytest.raises(RuntimeError):
        bot._v14_prepare_lifecycle_evidence("IM", signal, a, _frame(openprice=True))


def _chain():
    return pd.DataFrame([
        dict(instrument=f"{month}-{side}-{strike}", openprice=280., highest=285., lowest=270.,
             lastprice=281., volume=5, position=40, bprice=280., sprice=282., settle=282.)
        for month in sorted(bot._expected_mo_months(DAY))
        for side in ("C", "P") for strike in (6100, 6200, 6300)
    ])


@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("fault", ["none", "one_bool", "all_bool", "zero_trade", "other_leg",
                                   "duplicate_open", "duplicate_close", "duplicate_volume"])
def test_wire_and_daily_archive_use_only_traded_open(monkeypatch, archived, fault):
    with bot.runtime_clock(CLOCK), bot.historical_replay(DAY if archived else None):
        frame = _chain()
        selected = frame["instrument"].eq(CODE)
        if fault == "zero_trade":
            frame.loc[selected, "volume"] = 0
        if fault == "other_leg":
            frame.loc[~selected, "volume"] = 0
        if fault == "all_bool":
            frame["openprice"] = True
        if fault == "one_bool":
            frame["openprice"] = frame["openprice"].astype(object)
            frame.loc[selected, "openprice"] = True
        if fault.startswith("duplicate_"):
            column = {"duplicate_open": "openprice", "duplicate_close": "lastprice",
                      "duplicate_volume": "volume"}[fault]
            frame.insert(1, column, 340., allow_duplicates=True)

        if archived:
            frame.rename(columns=dict(instrument="合约代码", openprice="今开盘", highest="最高价",
                                      lowest="最低价", volume="成交量", position="持仓量",
                                      lastprice="今收盘", settle="今结算"), inplace=True)
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as z:
                z.writestr(f"{DAY:%Y%m%d}_1.csv", frame.to_csv(index=False).encode("gbk"))
            monkeypatch.setattr(bot, "_cffex_month_archive", lambda *a: data.getvalue())

        def offline(url, **kwargs):
            if archived:
                pytest.fail("unexpected live call in historical replay")
            if "cffex.com.cn" not in url:
                raise requests.Timeout("controlled vendor outage")
            response = requests.Response()
            response.status_code = 200
            response._content = frame.to_csv(index=False).encode()
            response.headers["Last-Modified"] = format_datetime(CLOCK.replace(hour=15, minute=5))
            return response

        monkeypatch.setattr(bot, "_evidence_http_get", offline)
        if fault.startswith("duplicate_"):
            with pytest.raises(RuntimeError, match="表头缺失或重复"):
                bot.fetch_cffex_quotes("MO", CLOCK)
            return
        chain = bot.fetch_cffex_quotes("MO", CLOCK)
        assert chain.attrs["source"] == ("中金所官方日行情" if archived else "中金所官方")
        _exercise(monkeypatch, "profit3x", chain, accepted=fault in {"none", "other_leg"})


def test_vendor_must_be_verified_before_consumption(monkeypatch):
    chain = _frame(source="东方财富", openprice="280.0")
    chain.attrs["source"] = "东方财富"
    seen = []

    def cross_check(*args):
        seen.append(args)
        if len(seen) == 1:
            raise RuntimeError("controlled vendor conflict")
    monkeypatch.setattr(bot, "verify_sina_option_open", cross_check)
    _exercise(monkeypatch, "ordinary", chain)
    event = _exercise(monkeypatch, "profit3x", chain, accepted=True)
    assert seen == [(CODE, DAY, 280., CLOCK)] * 2
    assert event["prices"][0]["source"] == "东方财富（新浪逐合约开盘价复核）"


@pytest.mark.parametrize("fault", ["stale", "stale_both", "bad_number", "valid"])
def test_historical_ic_close_requires_dated_series_and_valid_price(monkeypatch, fault):
    day = DECISION
    sid, code = "10012284", "510500P2703M06250"
    master = bot.adjusted_put_migration.Terms(
        sid, code, Decimal("6.25"), 10000, day, day, "a"*64, date(2027, 3, 24), day)
    monkeypatch.setattr(bot, "fetch_sse_510500_dated_master", lambda requested: {sid: master})
    previous = "2026-12-18"

    def sina(*args, **kwargs):
        row = dict(d=previous if fault.startswith("stale") else str(day),
                   c="1_2.2" if fault == "bad_number" else "0.15")
        response = requests.Response()
        response.status_code = 200
        response._content = ("cb(" + json.dumps([row]) + ");").encode()
        return response

    def eastmoney(url, params):
        assert fault != "valid"
        close = "1_2.2" if fault == "bad_number" else "0.19"
        stamp = previous if fault == "stale_both" else str(day)
        return dict(data=dict(code=sid, market=10, klines=[f"{stamp},0.14,{close}"]))

    monkeypatch.setattr(bot, "_evidence_http_get", sina)
    monkeypatch.setattr(bot, "_request_json", eastmoney)
    if fault in ("stale_both", "bad_number"):
        with pytest.raises(RuntimeError, match="历史行情全部来源失败"):
            bot.fetch_sse_existing_put_historical_quote(code, sid, day)
        return
    frame, stamp = bot.fetch_sse_existing_put_historical_quote(code, sid, day)
    assert (stamp["source"], frame.iloc[0]["last"]) == (
        ("Sina", .15) if fault == "valid" else ("Eastmoney", .19))
    if fault == "stale":
        assert "缺少所需交易日" in stamp["source_failures"][0]


def test_sina_mo_corroboration_cannot_parse_python_digit_separators(monkeypatch):
    fields = ["0"] * 41
    fields[7], fields[9], fields[32] = "6200", "2_80", "2026-12-22 15:00:00"
    response = requests.Response()
    response.status_code = 200
    response._content = ('var hq_str_P_OP_mo2703P6200="' + ",".join(fields) + '";').encode()
    monkeypatch.setattr(bot, "_evidence_http_get", lambda *args, **kwargs: response)
    with pytest.raises(RuntimeError, match="字段非法"):
        bot.verify_sina_option_open(CODE, DAY, 280., CLOCK)
