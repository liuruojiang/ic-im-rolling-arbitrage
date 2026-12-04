"""Real SSE/Sina packets captured on 2026-12-04 and controlled integrity failures."""
from copy import deepcopy
from datetime import date, datetime
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import ic_im_expiry_evidence_v1 as expiry
import poe_ic_im_mainline_v1_4_bot as bot

DATA = Path(__file__).resolve().parent / "data/icim_source_resilience_20261204"
DAY = date(2026, 12, 4)
EXPIRY = date(2027, 1, 27)
MONTH = "202701"


def next_session(day):
    return bot._roll_forward_exchange_day(day, require_official=True)


@pytest.fixture
def source():
    return json.loads((DATA / "timed-sse-2701.json").read_bytes())


def chain_frame(source):
    rows = bot.sse_identity.validate_chain_rows(source["quotes"], MONTH[2:])
    return pd.DataFrame(rows, columns=["contract", "last", "chg_rate", "pre_settle", "strike", "security_id"])


def verify(source, frame=None, *, day=DAY, expires=EXPIRY, clock=None):
    return expiry.verify_sse_paired_chain(
        chain_frame(source) if frame is None else frame, source["master"], source["quotes"],
        as_of=day, month=MONTH, model_expiry=expires,
        quote_observed_at=clock or datetime.fromisoformat(source["response_received_at"]),
        exchange_session_on_or_after=next_session)


def test_actual_liquid_quote_and_previous_master_with_new_listing(source):
    frame = verify(source)
    assert len(frame) == 24
    assert set(frame["expiry"]) == {EXPIRY}
    listing = frame.loc[frame["security_id"] == "10013062"].iloc[0]
    assert listing["contract"] == "510500P2701M07750"
    assert listing["strike"] == 7.75
    assert frame.attrs["expiry_evidence"]["master_date"] == "2026-12-03"
    assert frame.attrs["expiry_evidence"]["as_of"] == "2026-12-04"
    assert set(frame.attrs["expiry_evidence"]) >= {"master_sha256", "quote_sha256", "quote_observed_at"}


def test_real_sina_backup_is_incomplete(source, monkeypatch):
    observed = json.loads((DATA / "2701.json").read_bytes())
    key, listing = next(iter(observed["listing"].items()))
    transport = f'var hq_str_{key}="{listing}";'.encode("gbk")
    packets = observed["packets"]
    assert "10013062" not in {row[0] for row in packets}
    assert "10013062" in {row[-1] for row in source["quotes"]["list"]}
    assert {(row[1].split(",")[43], row[1].split(",")[7]) for row in packets} == {("", "0.0000")}
    monkeypatch.setattr(bot, "_public_quote_bytes", lambda *args, **kwargs: transport)
    monkeypatch.setattr(bot, "_sina_put_detail_batches", lambda ids: packets)
    with pytest.raises(RuntimeError, match="字段或合约类型"):
        bot.fetch_sina_510500_chain(MONTH)


def test_wrong_quote_day_future_quote_and_older_master(source):
    early = datetime.fromisoformat(source["request_started_at"])
    with pytest.raises(expiry.ExpiryMasterUnavailable, match="时间|接收"):
        verify(source, clock=early)
    wrong_day = deepcopy(source)
    wrong_day["quotes"]["date"] = 20261203
    with pytest.raises(expiry.ExpiryMasterUnavailable, match="错日"):
        verify(wrong_day)
    for row in source["master"]["result"]:
        row["TIMESAVE"] = "2026-12-02"
    with pytest.raises(expiry.ExpiryMasterUnavailable, match="并非前一交易日"):
        verify(source)


@pytest.mark.parametrize("remove", [True, False])
def test_chain_rejects_missing_or_extra_security_even_when_page_claims_complete(source, remove):
    quote_rows = source["quotes"]["list"]
    if remove:
        quote_rows.pop()
    else:
        exemplar = quote_rows[0].copy()
        exemplar[0], exemplar[4], exemplar[5] = "510500P2701M08250", 8.25, "99999999"
        quote_rows.append(exemplar)
    source["quotes"].update(total=len(quote_rows), end=len(quote_rows))
    with pytest.raises(expiry.ExpiryMasterUnavailable, match="证券全集覆盖不一致"):
        verify(source)


def test_conflicting_expiry_and_quote_projection(source):
    frame = chain_frame(source)
    frame.loc[0, "last"] += 1
    with pytest.raises(expiry.ExpiryEvidenceConflict, match="行情字段冲突"):
        verify(source, frame)
    with pytest.raises(expiry.ExpiryEvidenceConflict, match="到期日"):
        verify(source, expires=date(2027, 1, 20))


def test_native_source_and_recorded_path_validate_same_paired_evidence(source, monkeypatch):
    observed = datetime.fromisoformat(source["response_received_at"])
    monkeypatch.setattr(bot, "_now_beijing", lambda: observed)
    monkeypatch.setattr(bot, "_sse_quote_json", lambda *args, **kwargs: source["quotes"])
    monkeypatch.setattr(bot, "fetch_sse_510500_expiry_master", lambda *args: source["master"])
    proofs = []
    monkeypatch.setattr(bot.evidence_adapter, "record_expiry_proof", lambda _, __, proof: proofs.append(proof))
    frame, stamp = bot._fetch_510500_chain_for_day(MONTH, DAY)
    proof, = proofs
    assert proof["provider"] == expiry.SSE_PAIRED_PROVIDER
    assert stamp["identity_master_date"] == "2026-12-03"
    pd.testing.assert_frame_equal(frame, expiry.verify_recorded_chain(
        frame, stamp, proof, as_of=DAY, month=MONTH, observation_clock=observed,
        model_expiry=EXPIRY, exchange_session_on_or_after=next_session))
    with pytest.raises(expiry.ExpiryEvidenceConflict, match="归档观察"):
        expiry.verify_recorded_chain(frame, stamp, proof, as_of=DAY, month=MONTH,
            observation_clock=datetime.fromisoformat(source["request_started_at"]),
            model_expiry=EXPIRY, exchange_session_on_or_after=next_session)
    proof["quotes"] = deepcopy(proof["quotes"])
    proof["quotes"]["list"][0][1] += 1
    with pytest.raises(expiry.ExpiryEvidenceConflict, match="行情字段冲突"):
        expiry.verify_recorded_chain(frame, stamp, proof, as_of=DAY, month=MONTH,
            observation_clock=observed, model_expiry=EXPIRY,
            exchange_session_on_or_after=next_session)


def test_legacy_same_day_verification_requires_same_day_master(source):
    observed = datetime.fromisoformat(source["response_received_at"])
    frame = chain_frame(source)
    with pytest.raises(expiry.ExpiryMasterUnavailable, match="禁止重标"):
        expiry.verify_sse_chain(frame, source["master"], as_of=DAY, month=MONTH, model_expiry=EXPIRY,
            observation_clock=observed, exchange_session_on_or_after=next_session)
    for row in source["master"]["result"]:
        row["TIMESAVE"] = DAY.isoformat()
    direct = expiry.verify_sse_chain(frame, source["master"], as_of=DAY, month=MONTH,
        model_expiry=EXPIRY, observation_clock=observed, exchange_session_on_or_after=next_session)
    assert direct.attrs["expiry_evidence"]["source"] == "SSE_dated_contract_master"



def test_paired_source_rejects_nonstandard_authoritative_unit(source):
    master_row = next(r for r in source["master"]["result"] if r["SECURITY_ID"] == "10013062")
    master_row["CONTRACT_UNIT"] = "10001"
    with pytest.raises(expiry.ExpiryEvidenceConflict, match="standard terms strike/unit conflict"):
        verify(source)


def test_paired_source_cannot_authorize_close_observation(source):
    receipt = datetime.fromisoformat(source["response_received_at"])
    closed = receipt.replace(hour=15, minute=5)
    with pytest.raises(expiry.ExpiryMasterUnavailable, match="盘中接收"):
        verify(source, clock=closed)
    frame = verify(source)
    proof = {
        "revision": expiry.REVISION, "provider": expiry.SSE_PAIRED_PROVIDER, "day": DAY.isoformat(),
        "month": MONTH, "payload": source["master"], "quotes": source["quotes"],
        "quote_observed_at": receipt.isoformat(),
    }
    stamp = {"source": "上交所行情接口", "date": "20261204", "time": str(source["quotes"]["time"]),
             "expiry_evidence_source": expiry.SSE_PAIRED_PROVIDER, "identity_master_date": "2026-12-03"}
    with pytest.raises(expiry.ExpiryEvidenceConflict, match="仅可用于盘中"):
        expiry.verify_recorded_chain(
            frame, stamp, proof, as_of=DAY, month=MONTH, observation_clock=closed,
            model_expiry=EXPIRY, exchange_session_on_or_after=next_session)



@pytest.mark.parametrize("quote,received,reason", [
    (143000, (14, 52), "20分钟"),
    (91500, (9, 31), "同一连续交易时段"),
    (112500, (13, 2), "同一连续交易时段"),
])
def test_paired_source_rejects_stale_and_cross_segment_cache(source, quote, received, reason):
    clock = datetime.fromisoformat(source["response_received_at"]).replace(
        hour=received[0], minute=received[1], second=0, microsecond=0)
    source["quotes"]["time"] = quote
    with pytest.raises(expiry.ExpiryMasterUnavailable, match=reason):
        verify(source, clock=clock)


def test_recorded_pair_rejects_cached_quote_relative_to_original_receive(source):
    frame = verify(source)
    receipt = datetime.fromisoformat(source["response_received_at"])
    source["quotes"]["time"] = 143000
    proof = {
        "revision": expiry.REVISION, "provider": expiry.SSE_PAIRED_PROVIDER, "day": DAY.isoformat(),
        "month": MONTH, "payload": source["master"], "quotes": source["quotes"],
        "quote_observed_at": receipt.isoformat(),
    }
    stamp = {"source": "上交所行情接口", "date": "20261204", "time": "143000",
             "expiry_evidence_source": expiry.SSE_PAIRED_PROVIDER, "identity_master_date": "2026-12-03"}
    with pytest.raises(expiry.ExpiryMasterUnavailable, match="20分钟"):
        expiry.verify_recorded_chain(
            frame, stamp, proof, as_of=DAY, month=MONTH, observation_clock=receipt,
            model_expiry=EXPIRY, exchange_session_on_or_after=next_session)



def test_duplicate_sse_contract_quote_fields_fail_closed_before_pairing(monkeypatch):
    response = SimpleNamespace(
        raise_for_status=lambda: None,
        content=b'{"date":20261203,"date":20261204,"time":145211,"total":1,"begin":0,"end":1,"list":[]}',
        headers={},
    )
    monkeypatch.setattr(bot, "_evidence_http_get", lambda *a, **k: response)
    monkeypatch.setattr(bot, "fetch_sina_510500_chain", lambda month: pytest.fail("duplicate SSE quote was masked"))
    with pytest.raises(expiry.ExpiryEvidenceConflict, match="重复字段"):
        bot.fetch_510500_chain_with_failover(MONTH)


def _native_timed_pair(source, monkeypatch):
    """Run the exact native parser against the saved quote and master."""
    received = [datetime.fromisoformat(source["response_received_at"])]
    proofs = []
    monkeypatch.setattr(bot, "_now_beijing", lambda: received[0])
    monkeypatch.setattr(bot, "_sse_quote_json", lambda *a, **k: deepcopy(source["quotes"]))
    monkeypatch.setattr(bot, "fetch_sse_510500_expiry_master", lambda *a: deepcopy(source["master"]))
    monkeypatch.setattr(bot.evidence_adapter, "record_expiry_proof", lambda m, d, proof: proofs.append(proof))
    monkeypatch.setattr(bot, "fetch_sina_510500_chain", lambda *a: pytest.fail("Unexpected independent backup"))
    return received, proofs


def test_pair_rechecks_chain_age_at_cache_and_held_leg_consumption(source, monkeypatch):
    clock, proof = _native_timed_pair(source, monkeypatch)
    clock[0] = clock[0].replace(hour=14, minute=49, second=59, microsecond=0)
    source["quotes"]["time"] = 143000
    cache = bot._IC_QUOTE_QUERY_CACHE.set({})
    try:
        frame, stamp = bot._fetch_510500_chain_for_day(MONTH, DAY)
        held = "510500P2701M07750"
        assert bot._quote_row(frame, held, DAY, quote_source=stamp["source"]) is not None
        assert bot._quote_row(frame, held, quote_source=stamp["source"]) is not None
        assert bot._quote_row(frame, held, date(2026, 12, 3), quote_source=stamp["source"]) is None
        clock[0] = clock[0].replace(minute=50, second=0)
        cached, _ = bot._fetch_510500_chain_for_day(MONTH, DAY)
        assert bot._quote_row(cached, held, DAY, quote_source=stamp["source"]) is not None
        clock[0] = clock[0].replace(microsecond=1)
        with pytest.raises(expiry.ExpiryMasterUnavailable, match="20分钟"):
            bot._fetch_510500_chain_for_day(MONTH, DAY)
        assert bot._quote_row(frame, held, DAY, quote_source=stamp["source"]) is None
        assert len(proof) == 1
    finally:
        bot._IC_QUOTE_QUERY_CACHE.reset(cache)


def test_recorded_pair_rechecks_age_at_original_consumption(source, monkeypatch):
    clock, proofs = _native_timed_pair(source, monkeypatch)
    arrival = clock[0].replace(hour=14, minute=49, second=59, microsecond=0)
    clock[0] = arrival
    source["quotes"]["time"] = 143000
    frame, stamp = bot._fetch_510500_chain_for_day(MONTH, DAY)
    proof, = proofs
    assert proof["quote_observed_at"] == arrival.isoformat()
    for consume, accepted in ((arrival.replace(minute=50, second=0), True),
                              (arrival.replace(minute=50, second=1), False)):
        kwargs = dict(as_of=DAY, month=MONTH, model_expiry=EXPIRY,
                      observation_clock=consume, exchange_session_on_or_after=next_session)
        if accepted:
            pd.testing.assert_frame_equal(frame, expiry.verify_recorded_chain(frame, stamp, proof, **kwargs))
        else:
            with pytest.raises(expiry.ExpiryMasterUnavailable, match="20分钟"):
                expiry.verify_recorded_chain(frame, stamp, proof, **kwargs)
    assert proof["quote_observed_at"] == arrival.isoformat()


@pytest.mark.parametrize("removed_from", ["master", "quotes"])
def test_prior_roster_coverage_only_attempts_independent_backup(source, monkeypatch, removed_from):
    _, proofs = _native_timed_pair(source, monkeypatch)
    if removed_from == "master":
        source["master"]["result"].pop()
    else:
        rows = source["quotes"]["list"]
        rows.pop()
        source["quotes"].update(total=len(rows), end=len(rows))
    attempted = []

    def backup(month):
        attempted.append(month)
        raise RuntimeError("independent backup audit sentinel")

    monkeypatch.setattr(bot, "fetch_sina_510500_chain", backup)
    with pytest.raises(RuntimeError, match="证券全集覆盖不一致.*independent backup audit sentinel"):
        bot._fetch_510500_chain_for_day(MONTH, DAY)
    assert attempted == [MONTH]
    assert not proofs


@pytest.mark.parametrize("conflicting_field", ["contract", "security"])
def test_prior_coverage_gap_cannot_hide_shared_identity_conflict(source, monkeypatch, conflicting_field):
    _, proofs = _native_timed_pair(source, monkeypatch)
    source["master"]["result"].pop()
    row = source["quotes"]["list"][0]
    if conflicting_field == "contract":
        row[0], row[4] = row[0][:-5] + "09850", 9.85
    else:
        row[5] = "99999998"
    with pytest.raises(expiry.ExpiryEvidenceConflict, match="证券ID、合约代码或行权价冲突"):
        bot._fetch_510500_chain_for_day(MONTH, DAY)
    assert not proofs


def test_prior_coverage_gap_does_not_excuse_corrupted_raw_projection(source):
    source["master"]["result"].pop()
    chain = chain_frame(source)
    chain.loc[0, "last"] += 1
    with pytest.raises(expiry.ExpiryEvidenceConflict, match="行情字段冲突"):
        verify(source, chain)
