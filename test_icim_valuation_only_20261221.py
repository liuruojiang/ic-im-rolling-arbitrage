"""Grid cutover, independently validated at the producer and consumer boundaries."""
from datetime import date, datetime

import json
import pytest

import ic_im_evidence_adapter_v1 as evidence
import ic_im_fear_grid_v1 as grid
import poe_ic_im_mainline_v1_4_bot as bot
import poe_ic_im_v1_4_state as state
import run_ic_im_v1_4_github_digest as digest
import run_icim_preopen_fear as preopen

DAY = date(2026, 12, 21)
PREVIOUS = date(2026, 12, 18)


def snapshot(close):
    tm = "15:30" if close else "14:16"
    return dict(product="IM", market_date=DAY, close_confirmed=close, score=.9,
                signal_complete=True, persistence_eligible=close,
                grid_current=0., grid_target=.5, grid_action="ADD_GRID",
                grid_entry_source_current="none", grid_entry_source_target="valuation_only",
                grid_transition_reason="enter_valuation_only",
                grid_policy_revision="icim_valuation_only_20261221_v1",
                grid_policy=dict(entry=.9, exit=1.7, units=.5),
                signal_calculation_started_at=f"{DAY}T{tm}:00+08:00",
                signal_generated_at=f"{DAY}T{tm}:01+08:00",
                signal_generation_timing="close_confirmed" if close else "intraday_hypothetical_if_now_close",
                valuation_provenance=dict(revision="legulegu_daily_v1", mode="proxy",
                                          market_date=str(DAY), proxy_anchor_date="2026-08-14",
                                          reason="未收到VIP估值快照"))


@pytest.mark.parametrize("product,lower,upper", [("IC", .5, 1.), ("IM", .9, 1.7)])
def test_grid_boundary_and_hold(product, lower, upper):
    assert bot.grid_policy_revision(PREVIOUS) == bot.GRID_POLICY_REVISION
    assert bot.grid_rule(product, PREVIOUS)["fear_entry"] == 15.
    assert bot.grid_policy_revision(DAY) == "icim_valuation_only_20261221_v1"
    assert bot.grid_rule(product, DAY) == dict(entry=lower, exit=upper, units=.5)
    current, source = 0., "none"
    mid = (lower + upper) / 2
    for score, expected in ((mid, 0.), (lower, .5), (mid, .5), (upper, 0.), (mid, 0.)):
        current, source, _ = grid.valuation_transition(product, current, source, score)
        assert current == expected
    with pytest.raises(ValueError):
        grid.valuation_transition(product, .5, "both", mid)


@pytest.mark.parametrize("close", [False, True])
def test_grid_consumer(monkeypatch, close):
    monkeypatch.setattr(grid, "_validation_clock", lambda: datetime(2026, 12, 21, 16, tzinfo=grid.BEIJING))
    s = snapshot(close)
    state.validate_fear_grid_signal(s, "IM")
    assert grid.publication_view(s) == s
    for update in (dict(score=None), dict(score=True), dict(score=float("nan")), dict(grid_target=0.),
                   dict(valuation_provenance={}), dict(fear_greed_index=10), dict(jiu_reference={}),
                   dict(grid_decision_status=None), dict(grid_policy_revision=bot.GRID_POLICY_REVISION),
                   dict(grid_entry_source_target="fear_only"), dict(grid_transition_reason="hold_grid"),
                   dict(grid_action="HOLD"), dict(grid_policy=bot.grid_rule("IM", PREVIOUS)),
                   dict(signal_generated_at="2026-12-21T16:01:00+08:00"),
                   dict(signal_generated_at="2026-12-21T10:00:00+08:00")):
        with pytest.raises(RuntimeError):
            state.validate_fear_grid_signal({**s, **update}, "IM")


@pytest.mark.parametrize("stamp,allowed", [
    ("2026-12-21T15:00:00+08:00", True), ("2026-12-21T07:30:00.999999Z", True),
    ("2026-12-21T14:59:59+08:00", False), ("2026-12-21T15:30:01+08:00", False),
    ("2026-12-21T15:20:00", False), ("2026-12-22T15:00:00+08:00", False), (None, False),
])
def test_verified_vip_clock(monkeypatch, stamp, allowed):
    monkeypatch.setattr(grid, "_validation_clock", lambda: datetime(2026, 12, 22, 16, tzinfo=grid.BEIJING))
    s = snapshot(True)
    evidence = s["valuation_provenance"]
    evidence.update(mode="vip_actual", real_data_date=str(DAY), snapshot_sha256="a"*64)
    if stamp is not None:
        evidence["fetched_at"] = stamp
    if allowed:
        assert grid.publication_view(s) == s
    else:
        with pytest.raises(RuntimeError):
            grid.publication_view(s)
    with pytest.raises(RuntimeError):
        grid.publication_view({**snapshot(False), "valuation_provenance": evidence})


def test_rejected_vip_is_only_a_proxy(monkeypatch):
    monkeypatch.setattr(grid, "_validation_clock", lambda: datetime(2026, 12, 22, 16, tzinfo=grid.BEIJING))
    s = snapshot(False)
    s["valuation_provenance"].update(real_data_date="2026-12-22", reason="VIP数据日期与信号日不一致")
    assert grid.publication_view(s) == s
    for change in (dict(proxy_anchor_date="2026-08-13"), dict(reason="  "),
                   dict(snapshot_sha256="a"*64), dict(fetched_at="2026-12-21T15:00:00+08:00")):
        with pytest.raises(RuntimeError):
            grid.publication_view({**s, "valuation_provenance": {**s["valuation_provenance"], **change}})
    with pytest.raises(RuntimeError):
        grid.publication_view({**s, "signal_calculation_started_at": "2026-12-21T12:00:00+08:00"})


def test_grid_failure_receipt_has_no_legacy_dependency(monkeypatch, tmp_path):
    def blocked(*args, **kwargs):
        pytest.fail("legacy request after grid cutover")
    for name in ("fetch_score", "fetch_jiu_reference"):
        monkeypatch.setattr(grid, name, blocked)
    digest.write_failure(tmp_path, datetime(2026, 12, 21, 14, tzinfo=grid.BEIJING),
                         RuntimeError("offline"), mode="realtime")
    receipt = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"
    assert not any(k.startswith(("fear_", "jiu_")) for k in receipt)
    for product in ("IC", "IM"):
        old = evidence._original_required_roles(product, PREVIOUS)
        assert "fear.score" in old
        assert evidence._original_required_roles(product, DAY) == old - {"fear.score"}
    after = datetime(2026, 12, 22, 9, 10, tzinfo=grid.BEIJING)
    assert preopen.collect(now=lambda: after, fetch=blocked)["status"] == "valuation_only_no_observation"

def test_model_calibration_boundary_and_missing_account():
    p = bot.v14_policy
    for n in (9, 10, 11):
        assert p.ordinary_lots(n, 20_000_000, 5000) == ("inside", n)
    for n in (8, 12):
        assert p.ordinary_lots(n, 20_000_000, 5000) == ("resize", 10)
    assert p.ordinary_lots(1, 3_000_000, 5000) == ("no_integer", 1)
    x = dict(market_date=DAY, core_units_current=.5, core_units_target=.5, v14_route_state="future")
    p.attach_core_calibration(x)
    p.validate_core_calibration(x)
    assert x["core_calibration"]["target_lots"] is None
    x["core_calibration"]["target_lots"] = 3
    with pytest.raises(RuntimeError):
        p.validate_core_calibration(x)
    x.update(v14_route_state="recovery_future")
    p.attach_core_calibration(x)
    assert x["core_calibration"]["status"] == "not_ordinary"
