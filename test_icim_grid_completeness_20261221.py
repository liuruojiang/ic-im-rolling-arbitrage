"""Reject contradictory valuation grid records at both consumer boundaries."""
from datetime import datetime

import pytest

import ic_im_fear_grid_v1 as grid
import poe_ic_im_v1_4_state as state
from test_icim_valuation_only_20261221 import snapshot


@pytest.fixture(autouse=True)
def after_close(monkeypatch):
    monkeypatch.setattr(grid, "_validation_clock", lambda: datetime(2026, 12, 21, 18, tzinfo=grid.BEIJING))


@pytest.mark.parametrize("close", [False, True])
@pytest.mark.parametrize("change", [
    {"reference_grid_target": 0.},
    {"reference_grid_action": None},
    {"reference_grid_entry_source_target": "valuation_only"},
    {"reference_grid_transition_reason": "hold_grid"},
    {"reference_total_units_target": None},
    {"reference_total_units_change": 0.},
    {"grid_unconfirmed_reason": ""},
    {"pending_fear_digest": None},
    {"grid_pending_digest": "a" * 64},
    {"total_units_target_confirmed": False},
    {"total_units_target_confirmed": 1},
    {"signal_complete": False},
    {"signal_complete": 1},
    {"signal_completeness": "partial"},
    {"incomplete_components": ["grid"]},
    {"incomplete_components": ["total_futures"]},
    {"incomplete_components": None},
    {"incomplete_components": False},
    {"incomplete_components": {}},
    {"incomplete_components": ""},
    {"incomplete_components": 0},
    {"calendar_provisional": True},
    {"calendar_provisional": 0},
    {"diagnostic_only": True},
    {"diagnostic_only": ""},
    {"v14_action": "HOLD_FAIL_CLOSED"},
    {"input_evidence_status": "recording"},
    {"input_evidence_status": "inconsistent"},
    {"input_evidence_status": None},
])
def test_conflicting_publication_and_state_rejected(close, change):
    signal = {**snapshot(close), **change}
    with pytest.raises(RuntimeError):
        grid.publication_view(signal)
    with pytest.raises(RuntimeError):
        state.validate_fear_grid_signal(signal, "IM")


@pytest.mark.parametrize("close", [False, True])
def test_only_valid_producer_can_initialize_flags(close):
    signal = snapshot(close)
    signal.update(incomplete_components=[], signal_completeness="complete", total_units_target_confirmed=True,
                  diagnostic_only=False, calendar_provisional=False, input_evidence_status="complete")
    for key in ("signal_complete", "persistence_eligible"):
        missing = signal.copy()
        del missing[key]
        with pytest.raises(RuntimeError):
            grid.publication_view(missing)
        with pytest.raises(RuntimeError):
            grid.finalize_signal_completeness(missing)
    with pytest.raises(RuntimeError):
        grid.publication_view({**signal, "persistence_eligible": not close})
    draft = signal.copy()
    del draft["signal_complete"], draft["persistence_eligible"]
    with pytest.raises(RuntimeError):
        grid.publication_view(draft)
    for change in ({"grid_target": 0.}, {"signal_completeness": "partial"}, {"reference_grid_target": None},
                   {"reference_total_units_target": 0.}, {"incomplete_components": {}}, {"diagnostic_only": True}):
        invalid = {**draft, **change}
        with pytest.raises(RuntimeError):
            grid.finalize_signal_completeness(invalid)
        assert invalid == {**draft, **change}
    grid.finalize_signal_completeness(draft)
    assert draft == signal == grid.publication_view(draft)
    state.validate_fear_grid_signal(draft, "IM")


def test_legacy_pending_close_preserves_internal_grid_without_confirmation():
    signal = dict(product="IC", market_date="2026-12-18", close_confirmed=True,
                  grid_current=.5, grid_target=.5, total_units_target=1., fear_greed_index=None)
    grid.finalize_signal_completeness(signal)
    assert signal["signal_complete"] is False and signal["persistence_eligible"] is False
    assert signal["grid_target"] == .5 and signal["total_units_target"] == 1.
    view = grid.publication_view(signal)
    assert view["reference_grid_target"] == .5 and view["grid_target"] is None
