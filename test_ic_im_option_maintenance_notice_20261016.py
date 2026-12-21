from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime
import json
from pathlib import Path

import pytest

import ic_im_option_maintenance_notice as notice
import poe_ic_im_mainline_v1_4_bot as strategy
import run_ic_im_v1_4_github_digest as digest


def signal(product, *, intraday=False):
    return {
        "market_date": "2026-10-16" if intraday else "2026-10-15",
        "next_trade_date": "2026-10-19" if intraday else "2026-10-16",
        "close_confirmed": not intraday,
        "v14_action": "HOLD", "put_action": "HOLD",
        "option_monthly_reset_execution_date": "2026-10-16",
        "put_monthly_reset_execution_date": "2026-10-16",
        "option_monthly_reset_preview": not intraday,
        "put_monthly_reset_preview": not intraday,
        # Reminder is independent of already-recorded/zero/partial targets.
        "option_monthly_reset_due": False,
        "put_monthly_reset_already_recorded": True,
        "grid_target_confirmed": False,
    }


@pytest.mark.parametrize("product", ["IC", "IM"])
@pytest.mark.parametrize("intraday", [False, True])
def test_hold_reminds_before_close_and_today_intraday_without_mutating(product, intraday):
    source = signal(product, intraday=intraday)
    before = deepcopy(source)
    text = notice.reminder(product, source)
    assert ("今日（2026-10-16）" if intraday else "明日（2026-10-16）") in text
    for phrase in ("盘尾", "自行计算判断", "2026-10-16 当天收盘", "不顺延", "HOLD", "不提前锁定", "不代表已换仓"):
        assert phrase in text
    assert "2026-10-19" not in text
    assert source == before


@pytest.mark.parametrize("product", ["IC", "IM"])
@pytest.mark.parametrize("change", [
    {"market_date": "2026-10-16"},  # today's close is too late for a prospective instruction
    {"close_confirmed": False},  # prior-day intraday is not the requested prior close
    {"next_trade_date": "2026-10-19"},
    {"market_date": "bad"},
    {"close_confirmed": "True"},
    {"option_monthly_reset_preview": False, "put_monthly_reset_preview": False},
    {"option_monthly_reset_execution_date": None, "put_monthly_reset_execution_date": None},
])
def test_no_stale_or_nonmaintenance_reminders(product, change):
    item = signal(product)
    item.update(change)
    assert not notice.reminder(product, item)


def test_calendar_next_session_not_calendar_tomorrow_and_date_objects():
    item = signal("IC")
    item.update(market_date=date(2026, 6, 18), next_trade_date=date(2026, 6, 22),
                option_monthly_reset_execution_date=date(2026, 6, 22))
    text = notice.reminder("IC", item, is_session=strategy._is_exchange_trading_day)
    assert "下一交易日（2026-06-22）" in text and "明日" not in text
    assert not notice.reminder("IC", item)  # Holiday shift requires an actual calendar.


@pytest.mark.parametrize("product", ["IC", "IM"])
@pytest.mark.parametrize("intraday", [False, True])
def test_wrong_monthly_date_rejected_despite_valid_session_dates(product, intraday):
    item = signal(product, intraday=intraday)
    item.update(market_date="2026-10-19" if intraday else "2026-10-16",
                next_trade_date="2026-10-20" if intraday else "2026-10-19",
                option_monthly_reset_execution_date="2026-10-19",
                put_monthly_reset_execution_date="2026-10-19")
    assert not notice.reminder(product, item)
    assert not notice.reminder(product, item, is_session=strategy._is_exchange_trading_day)


@pytest.mark.parametrize("product", ["IC", "IM"])
def test_official_calendar_rejects_unshifted_holiday_and_errors(product):
    item = signal(product, intraday=True)
    item.update(market_date="2026-06-19", option_monthly_reset_execution_date="2026-06-19",
                put_monthly_reset_execution_date="2026-06-19")
    assert not notice.reminder(product, item, is_session=strategy._is_exchange_trading_day)
    def unavailable(day):
        raise RuntimeError("calendar unavailable")
    assert not notice.reminder(product, signal(product), is_session=unavailable)


@pytest.mark.parametrize("intraday", [False, True])
def test_report_replay_context_forces_historical_legs_without_mutation(intraday):
    items = {p: signal(p, intraday=intraday) for p in ("IC", "IM")}
    before = deepcopy(items)
    rendered = notice.reminders(items, historical=True,
                                is_session=strategy._is_exchange_trading_day)
    assert len(rendered) == 2
    assert all("非原日已发布提醒" in text and "明日（" not in text and "今日（" not in text
               for text in rendered)
    assert items == before


def test_replay_is_explicitly_historical():
    item = signal("IM")
    item["signal_generation_timing"] = "retrospective_replay"
    text = notice.reminder("IM", item)
    assert "历史日历复核，非原日已发布提醒" in text
    assert "明日" not in text


def test_report_context_cannot_relabel_an_old_signal_as_today():
    assert not notice.reminder("IM", signal("IM"), signal_day="2026-10-16")


def test_stored_close_notice_precedes_hold_tables_without_changing_ledger():
    latest = {"verified_day": "2026-10-15", "signals": {p: signal(p) for p in ("IC", "IM")}}
    before = deepcopy(latest)
    report = digest.render_stored_close_report(latest)
    assert report.count("月度Put展期换仓提醒") == 2
    assert report.index("月度Put展期换仓提醒") < report.index("## IC\n")
    assert latest == before


@pytest.mark.parametrize("intraday", [False, True])
def test_poe_notice_precedes_current_and_next_targets(monkeypatch, intraday):
    fixture = Path(__file__).parent / "tests/fixtures/icim_fear_unpublished_20261014.json"
    signals = json.loads(fixture.read_text(encoding="utf-8"))["signals"]
    for product, item in signals.items():
        item.update(signal(product, intraday=intraday))
        item["market_date"] = date.fromisoformat(item["market_date"])
    chunks = []

    class Capture:
        @contextmanager
        def start_message(self):
            class Message:
                def write(self, value):
                    chunks.append(str(value))
            yield Message()

    monkeypatch.setattr(strategy, "poe", Capture())
    monkeypatch.setattr(strategy, "build_live_signal_with_transport_retry", lambda p, *args: deepcopy(signals[p]))
    monkeypatch.setattr(strategy, "_SIGNAL_OBSERVER", None)
    strategy.ICIMMainlinesBot()._handle_signal(("IC", "IM"), "intraday" if intraday else "close")
    text = "".join(chunks)
    assert text.count("月度Put展期换仓提醒") == 2
    assert text.index("月度Put展期换仓提醒") < text.index("当前总期货")


@pytest.mark.parametrize("product", ["IC", "IM"])
@pytest.mark.parametrize("maintenance", [True, False])
def test_raw_poe_put_table_and_audit_bridge_use_monthly_close_candidate(monkeypatch,product,maintenance):
    fixture = Path(__file__).parent / "tests/fixtures/icim_fear_unpublished_20261014.json"
    item = json.loads(fixture.read_text(encoding="utf-8"))["signals"][product]
    item.update(signal(product,intraday=True))
    day=date(2026,10,16 if maintenance else 19)
    item.update(market_date=day,next_trade_date=date(2026,10,19 if maintenance else 20),
                data_notes=["input", "input",f"账本下一交易日桥接：当前腿固定取2026-10-15已核验收盘锚点；{day}行情只形成下一交易日目标"])
    if not maintenance:
        item.update(option_monthly_reset_execution_date="2026-11-20",put_monthly_reset_execution_date="2026-11-20")
    if product=='IC':
        item.update(put_current_core_qty=10,put_target_core_qty=17,put_target_momentum_qty=0,
                    put_target_total_qty=17,put_target="共17张 510500P2612M06500")
    before=deepcopy(item); chunks=[]
    class Capture:
        @contextmanager
        def start_message(self):
            class Message:
                def write(self,value):chunks.append(str(value))
            yield Message()
    monkeypatch.setattr(strategy,"poe",Capture())
    monkeypatch.setattr(strategy,"_now_beijing",lambda:datetime(day.year,day.month,day.day,14,tzinfo=strategy.BEIJING))
    monkeypatch.setattr(strategy,"build_live_signal_with_transport_retry",lambda *args:deepcopy(item))
    monkeypatch.setattr(strategy,"_SIGNAL_OBSERVER",None)
    strategy.ICIMMainlinesBot()._handle_signal((product,),"intraday")
    text="".join(chunks)
    if maintenance:
        assert "期货下一交易日：**2026-10-19**" in text
        assert "目标仓位（时点见执行语义）" in text
        assert "今日收盘候选" in text and "盘尾复核" in text
        assert "行情只形成下一交易日目标" not in text
        assert "下一交易日张数" not in text and "下一交易日规范化张数" not in text
        assert "所以，下一交易日共" not in text
        if product=='IC':
            assert "所以，今日（2026-10-16）收盘候选共 **17张**" in text
            assert "510500P2612M06500" in text
    else:
        assert "| 仓位腿 | 当前策略仓位 | 下一交易日目标 |" in text
        assert "行情只形成下一交易日目标" in text
        assert "今日收盘候选" not in text
    assert item==before


@pytest.mark.parametrize("product", ["IC", "IM"])
def test_monthly_close_lock_and_execution_evidence(product):
    import ic_im_put_execution_v1 as pe
    d, e = date(2026, 12, 18), date(2026, 12, 21)
    anchor = dict(last_verified_day=d, v14_core_put_entry_premium=1.)
    s = dict(product=product, market_date=d, next_trade_date=e, option_monthly_reset_due=True,
             option_monthly_reset_execution_date=d, put_monthly_reset_execution_date=d, close_confirmed=False)
    if product == "IC":
        anchor.update(verified_core_put_qty=15, verified_momentum_put_qty=0,
                      v14_core_put_contract="510500P2703M05750", v14_core_put_security_id="10012634")
        s.update(put_target_core_qty=14, put_target_momentum_qty=1, put_target_security_id="10012635",
                 put_target_contract="510500P2703M06000", v14_core_put_contract=anchor["v14_core_put_contract"])
        pos = dict(verified_core_put_qty=14, verified_momentum_put_qty=1,
                   v14_core_put_contract=s["put_target_contract"], v14_core_put_security_id="10012635",
                   post_put_contract=s["put_target_contract"], post_put_security_id="10012635")
    else:
        anchor.update(verified_core_put_qty_normalized=1.5, verified_momentum_put_qty_normalized=0,
                      post_core_put_contract="MO2703-P-5600")
        s.update(core_put_target_qty_normalized=1., momentum_put_target_qty_normalized=.5,
                 core_put_target_contract="MO2703-P-5700", momentum_put_target_contract="MO2703-P-5500")
        pos = dict(verified_core_put_qty_normalized=1., verified_momentum_put_qty_normalized=.5,
                   post_core_put_contract=s["core_put_target_contract"],
                   post_momentum_put_contract=s["momentum_put_target_contract"])
    with pytest.raises(RuntimeError):
        pe.monthly_plan(product, anchor, s)
    s["monthly_put_reference"] = pe.monthly_legs(product, s, target=True)
    text = notice.reminder(product, s)
    assert "未锁定" in text and "2026-12-21 收盘执行" in text and "当天收盘完成" not in text
    for leg in s.pop("monthly_put_reference").values():
        assert leg["contract"] in text
    s["close_confirmed"] = True
    plan = s["monthly_put_plan"] = pe.monthly_plan(product, anchor, s)
    assert "已锁定" in notice.reminder(product, s)
    anchor["monthly_put_pending"] = dict(plan=plan, positions=pos)
    assert "执行前保留原仓" in notice.reminder(product, dict(market_date=e, monthly_put_locked=plan))
    event = dict(plan=plan, phase="close", prices=[
        dict(day=str(e), contract=c, security_id=i, source="上交所行情接口" if product == "IC" else "中金所官方日行情", close=3.5) for c, i in pe.monthly_symbols(plan)])
    with pytest.raises(RuntimeError):
        strategy._v14_monthly_close_event(product, plan, e, datetime(2026, 12, 21, 14, 15), {})
    for bad in [dict(event, phase="open"), dict(event, prices=event["prices"][:-1]),
                dict(event, prices=event["prices"]*2), dict(event, plan=dict(plan, execution=str(d)))]:
        with pytest.raises(RuntimeError):
            pe.project_monthly(product, anchor, bad, e)
    for patch in (dict(close=0.), dict(day=str(d)), dict(source=""), dict(source="settlement"), dict(source="估价"), dict(source="中金所官方" if product == "IC" else "Sina"), dict(contract="wrong")):
        bad = deepcopy(event)
        bad["prices"][0].update(patch)
        with pytest.raises(RuntimeError):
            pe.project_monthly(product, anchor, bad, e)
    if product == "IM":
        with pytest.raises(RuntimeError, match="上限"):
            pe.project_monthly(product, dict(anchor, v14_route_state="short_put", v14_short_put_qty_normalized=.5), event, e)
    result = pe.project_monthly(product, anchor, event, e)
    assert result["v14_core_put_entry_premium"] == 3.5 and anchor["v14_core_put_entry_premium"] == 1.
    assert pe.monthly_legs(product, result) == plan["new"] and "monthly_put_pending" not in result
    assert "模型换仓" in notice.reminder(product, dict(market_date=e, close_confirmed=True, monthly_put_close_event=event))
    for index in range(len(event["prices"])):
        for bad_source in ("settlement", "unknown", "Sina" if product == "IM" else "中金所官方"):
            rows = list(event["prices"])
            rows[index] = dict(rows[index], source=bad_source)
            broken = dict(event, prices=rows)
            with pytest.raises(RuntimeError):
                pe.project_monthly(product, anchor, broken, e)
            with pytest.raises(ValueError):
                notice.validate_monthly(product, dict(market_date=e, close_confirmed=True,
                    monthly_put_close_event=broken), lambda day: day.weekday() < 5)

    empty = deepcopy(anchor)
    for leg in ("core", "momentum"):
        empty["monthly_put_pending"]["plan"]["new"][leg] = dict(contract=None, security_id=None, qty=0.)
        position = empty["monthly_put_pending"]["positions"]
        position["verified_" + leg + ("_put_qty" if product == "IC" else "_put_qty_normalized")] = 0
    empty_event = dict(event, plan=empty["monthly_put_pending"]["plan"], prices=[
        row for row in event["prices"] if row["contract"] == plan["old"]["core"]["contract"]])
    flat = pe.project_monthly(product, empty, empty_event, e)
    assert flat["v14_core_put_entry_premium"] is None and not flat["v14_core_put_profit3x_eligible"]


@pytest.mark.parametrize("product", ["IC", "IM"])
def test_only_roll_session_has_reference_including_holiday(product, monkeypatch):
    import ic_im_put_execution_v1 as pe
    from datetime import timedelta
    # Calendar-only probes, with the release boundary advanced for the June holiday.
    monkeypatch.setattr(pe, "MONTHLY_FROM", date(2026, 6, 1))
    monkeypatch.setattr(notice, "MONTHLY_FROM", pe.MONTHLY_FROM)
    session = strategy._option_maintenance_session
    for month, expected, execution in ((6, 22, 23), (12, 18, 21)):
        node = strategy._third_friday(2026, month)
        assert node == date(2026, month, expected)
        hits = []
        for n in range(1, 29):
            day = date(2026, month, n)
            if not session(day):
                continue
            following = strategy._roll_forward_exchange_day(day + timedelta(days=1), require_official=True)
            due, preview = strategy._v14_monthly_option_calendar(product, day, node, False)
            item = dict(market_date=day, next_trade_date=following, close_confirmed=False,
                        option_monthly_reset_execution_date=node, put_monthly_reset_execution_date=node,
                        option_monthly_reset_due=due)
            if due:
                assert following == date(2026, month, execution)
                qty = {"put_target_core_qty": 0, "put_target_momentum_qty": 0} if product == "IC" else {
                    "core_put_target_qty_normalized": 0, "momentum_put_target_qty_normalized": 0}
                item.update(qty)
                item["monthly_put_reference"] = pe.monthly_legs(product, item, target=True)
                item["monthly_put_revision"] = pe.MONTHLY_REVISION
            if day != date(2026, month, execution):
                notice.validate_monthly(product, item, session)
            else:
                with pytest.raises(ValueError):
                    notice.validate_monthly(product, item, session)
            if "盘中参考换仓合约" in notice.reminder(product, item, is_session=session):
                hits.append(day)
            assert not preview
        assert hits == [node]


@pytest.mark.parametrize("product", ["IC", "IM"])
def test_native_monthly_execution_day_is_separate_from_following_signal(product, monkeypatch):
    import ic_im_put_execution_v1 as pe
    day = date(2026, 12, 21)
    item = json.loads((Path(__file__).parent / "tests/fixtures/icim_fear_unpublished_20261014.json").read_text(
        encoding="utf-8"))["signals"][product]
    code, sid = ("510500P2703M05250", "10000555") if product == "IC" else ("MO2703-P-5200", None)
    empty = dict(contract=None, security_id=None, qty=0.)
    legs = dict(core=dict(contract=code, security_id=sid, qty=1.), momentum=empty)
    if product == "IC":
        old_core = dict(contract="510500P2703M05750", security_id="10012634", qty=10.)
        item.update(v14_core_put_current_contract=old_core["contract"], put_current_contract=old_core["contract"])
    else:
        old_core = dict(contract="MO2703-P-5600", security_id=None, qty=1.5)
        item["core_put_current_contract"] = old_core["contract"]
    item.update(market_date=day, next_trade_date=date(2026,12,22), close_confirmed=False,
                option_monthly_reset_due=False, option_monthly_reset_preview=False, put_monthly_reset_preview=False,
                option_monthly_reset_execution_date=None, put_monthly_reset_execution_date=None,
                monthly_put_locked=dict(revision=pe.MONTHLY_REVISION, product=product, decision="2026-12-18",
                                        execution=str(day), old=dict(core=old_core, momentum=empty), new=legs))
    from test_icim_valuation_only_20261221 import snapshot
    for name in list(item):
        if name.startswith(("fear_", "jiu_", "grid_decision_")) or name == "grid_pending_digest":
            del item[name]
    item.update(snapshot(False))
    item.update(product=product, score=.5, grid_policy=strategy.grid_rule(product, day))
    strategy.v14_policy.attach_core_calibration(item)
    monkeypatch.setattr(strategy.fear_grid, "_validation_clock",
                        lambda: datetime(2026,12,21,14,17,tzinfo=strategy.BEIJING))
    chunks = []
    class Capture:
        @contextmanager
        def start_message(self):
            class Message:
                def write(self, value):
                    chunks.append(str(value))
            yield Message()
    monkeypatch.setattr(strategy, "poe", Capture())
    monkeypatch.setattr(strategy, "_now_beijing", lambda: datetime(2026,12,21,14,15,tzinfo=strategy.BEIJING))
    monkeypatch.setattr(strategy, "build_live_signal_with_transport_retry", lambda *args: deepcopy(item))
    monkeypatch.setattr(strategy, "_SIGNAL_OBSERVER", None)
    strategy.ICIMMainlinesBot()._handle_signal((product,), "intraday")
    text = "".join(chunks)
    assert code in text and "今日收盘按已锁定计划执行" in text and "仅为下一日预估" in text
    assert "盘尾复核" not in text and "未锁定" not in text


@pytest.mark.parametrize("attack", ["bool", "stale", "duplicate", "no_print", "estimated", "ok"])
def test_seller_cap_open_checks_row_before_converting(attack):
    import pandas as pd
    day = date(2026, 12, 21)
    code = "MO2703-P-5600"
    plan = dict(execution_day=day, monthly_cap_open_qty=1.5,
                required_quotes=[dict(contract=code, kind="option", security_id=None)])
    row = dict(instrument=code, openprice=True if attack == "bool" else 100.,
               source_date=date(2026, 12, 18) if attack == "stale" else day)
    row.update(volume=0 if attack == "no_print" else 1,
               pricing_basis="live_bid_ask_mid_estimate_zero_volume" if attack == "estimated" else "source_last_quote")
    frame = pd.DataFrame([row, row] if attack == "duplicate" else [row])
    frame.attrs.update(source="中金所官方", source_date=day)
    args = ("IM", plan, day, datetime(2026, 12, 21, 14, 15, tzinfo=strategy.BEIJING), {"MO": frame})
    if attack == "ok":
        assert strategy._v14_committed_open_prices(*args)[0]["openprice"] == 100.
    else:
        with pytest.raises(RuntimeError, match="同步限额"):
            strategy._v14_committed_open_prices(*args)
