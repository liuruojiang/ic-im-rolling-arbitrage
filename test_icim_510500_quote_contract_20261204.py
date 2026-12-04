from datetime import date, datetime
import json
from pathlib import Path

import pytest

import ic_im_expiry_evidence_v1 as expiry
import poe_ic_im_mainline_v1_4_bot as bot
import poe_ic_im_v1_4_state as state


DATA = Path(__file__).parent / "data/icim_510500_sina_close_20261204"
DAY = date(2026, 12, 4)
MASTER_DAY = date(2026, 12, 3)
MONTH = "202703"


def clock(day=DAY, hour=20, minute=23, second=0, microsecond=0):
    return datetime(day.year, day.month, day.day, hour, minute, second, microsecond, tzinfo=bot.BEIJING)


@pytest.fixture
def packets():
    return json.loads((DATA / "2703.json").read_bytes())


def install_sina(monkeypatch, data):
    symbols = ",".join("CON_OP_" + item[0] for item in data["packets"])
    wire = f'var hq_str_OP_DOWN_5105002703="{symbols},";'.encode()
    monkeypatch.setattr(bot, "_public_quote_bytes", lambda *args, **kwargs: wire)
    monkeypatch.setattr(bot, "_sina_put_detail_batches",
                        lambda ids, identity=False: list(data["identities"].items()) if identity else data["packets"])
    monkeypatch.setattr(bot, "_sse_quote_json", lambda *args, **kwargs: data["sse_close"])


def fetch_sina(monkeypatch, data):
    install_sina(monkeypatch, data)
    token = bot._OPTION_CHAIN_REFERENCE_DAY.set(DAY)
    try:
        with bot.runtime_clock(clock()):
            return bot.fetch_sina_510500_chain(MONTH)
    finally:
        bot._OPTION_CHAIN_REFERENCE_DAY.reset(token)


def test_real_sina_close_uses_identical_live_and_replay_shape(monkeypatch, packets):
    proofs = []
    monkeypatch.setattr(bot.evidence_adapter, "record_expiry_proof", lambda _, __, proof: proofs.append(proof))
    original_frame, stamp = fetch_sina(monkeypatch, packets)
    proof, = proofs
    def recheck():
        return expiry.verify_recorded_chain(original_frame, stamp, proof, as_of=DAY,
                                            month=MONTH, observation_clock=clock())
    assert len(recheck()) == len(original_frame) == 18
    security, detail = packets["packets"][0]
    fields = detail.split(",")
    fields[7] = packets["identities"][security].split(",")[13]
    for modified in (detail + ",", ",".join(fields)):
        packets["packets"][0][1] = modified
        with pytest.raises(RuntimeError, match="字段或合约类型"):
            fetch_sina(monkeypatch, packets)
        with pytest.raises(expiry.ExpiryEvidenceConflict, match="报文形态"):
            recheck()


@pytest.mark.parametrize("field,value", [
    ("time", 15000), ("time", 16000), ("time", 202301), ("date", "20-26120-4"),
])
def test_split_close_rejects_malformed_or_future_exchange_clock(monkeypatch, packets, field, value):
    packets["sse_close"][field] = value
    with pytest.raises(expiry.ExpiryEvidenceConflict):
        fetch_sina(monkeypatch, packets)


@pytest.mark.parametrize("value,expected", [
    ({"time": 145959}, True), ({"date": 20261203}, True), ({}, False),
    ({"list": [], "total": 0, "begin": 0, "end": 0}, True), ({"time": None}, True),
])
def test_live_split_outage_uses_held_fallback_only_for_missing_evidence(monkeypatch, packets, value, expected):
    packets["sse_close"].update(value)
    if not value:
        next(row for row in packets["sse_close"]["list"] if row[5] == "10012634")[1] = 0.31
    install_sina(monkeypatch, packets)
    def no_master(*args):
        raise expiry.ExpiryMasterUnavailable("当日主表尚未更新")
    monkeypatch.setattr(bot, "fetch_sse_510500_expiry_master", no_master)
    calls = []
    def attempt_held(*args):
        calls.append(args)
        raise RuntimeError("已进入现持腿独立核验")
    monkeypatch.setattr(bot, "_fetch_held_ic_put_daily_close_for_day", attempt_held)
    anchor = dict(v14_core_put_contract="510500P2703M05750",
                  v14_core_put_security_id="10012634", v14_core_put_qty=14)
    with bot.runtime_clock(clock()), pytest.raises(
        RuntimeError, match="已进入现持腿独立核验" if expected else "字段冲突",
    ):
        bot._v14_ic_core_overlay(dict(market_date=DAY, close_confirmed=True), anchor)
    assert bool(calls) is expected


def test_plain_sse_quote_is_checked_at_fetch_cache_consumption_and_archive(monkeypatch, packets):
    raw = dict(packets["sse_close"], date=20261203, time=143000)
    master = json.loads((DATA / "sse-master-2703-20261203.json").read_bytes())
    monkeypatch.setattr(bot, "_sse_quote_json", lambda *args, **kwargs: raw)
    monkeypatch.setattr(bot, "fetch_sse_510500_expiry_master", lambda *args: master)
    proofs = []
    monkeypatch.setattr(bot.evidence_adapter, "record_expiry_proof", lambda _, __, proof: proofs.append(proof))
    def no_sina(*args):
        raise RuntimeError("离线反例禁用备用网路")
    monkeypatch.setattr(bot, "fetch_sina_510500_chain", no_sina)
    token = bot._IC_QUOTE_QUERY_CACHE.set({})
    try:
        with bot.runtime_clock(clock(MASTER_DAY, 14, 50)):
            frame, stamp = bot._fetch_510500_chain_for_day(MONTH, MASTER_DAY)
        proof, = proofs
        assert proof["provider"] == "SSE"
        expired = clock(MASTER_DAY, 14, 50, 0, 1)
        with bot.runtime_clock(expired), pytest.raises(expiry.ExpiryMasterUnavailable, match="20分钟"):
            bot._fetch_510500_chain_for_day(MONTH, MASTER_DAY)
        with pytest.raises(expiry.ExpiryMasterUnavailable, match="20分钟"):
            expiry.verify_recorded_chain(frame, stamp, proof, as_of=MASTER_DAY, month=MONTH,
                                         observation_clock=expired)
    finally:
        bot._IC_QUOTE_QUERY_CACHE.reset(token)
    raw["time"] = 100000
    for hour in (14, 20):
        with bot.runtime_clock(clock(MASTER_DAY, hour, 15)), pytest.raises(RuntimeError, match="20分钟|同日收盘"):
            bot._fetch_510500_chain_for_day(MONTH, MASTER_DAY)
    master["result"][0]["EXERCISE_PRICE"] = "99.0"
    with bot.runtime_clock(clock(MASTER_DAY, 20, 23)), pytest.raises(expiry.ExpiryEvidenceConflict, match="冲突|无效"):
        bot._fetch_510500_chain_for_day(MONTH, MASTER_DAY)


def test_close_boundary_rejects_early_plain_sse_mark_even_with_ledger_agreement():
    evidence = dict(source="上交所行情接口", quote_date=DAY.isoformat(), quote_time="100000")
    with pytest.raises(expiry.ExpiryMasterUnavailable, match="收盘"):
        state.validate_delivery_values(dict(market_date=DAY, close_confirmed=True,
                                            iv_monitor_evidence=evidence), "IC", historical_record=True)
