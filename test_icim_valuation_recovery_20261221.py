"""Post-cutover recovery is explicit and sequential. No reopening of the retired feed."""
from datetime import date, datetime
import threading
from unittest.mock import Mock

import pytest
import poe_ic_im_v1_4_state as state
import poe_ic_im_v1_4_server as server


DAY = date(2026, 12, 21)
NOW = datetime.fromisoformat("2026-12-22T14:15:00+08:00")


@pytest.mark.parametrize("committed", [False, True])
def test_recover_before_any_replay(committed):
    c = server.LedgerCoordinator.__new__(server.LedgerCoordinator)
    c.lock = threading.RLock()
    c.store = Mock()
    prior = dict(verified_day="2026-12-18", sequence=61, digest="a" * 64)
    c.store.load_latest.return_value = prior
    c.store.recover_committed_successor.return_value = {} if committed else None
    c.execute_query = Mock(side_effect=RuntimeError("missing dated evidence"))
    assert c.catch_up_once(NOW) is committed
    c.store.recover_committed_successor.assert_called_once_with(prior, DAY)
    c.store.pending_fear_path.assert_not_called()
    c.store.resolve_pending_fear.assert_not_called()
    if committed:
        c.execute_query.assert_not_called()
    else:
        c.execute_query.assert_called_once_with("信号", state.close_clock(DAY), replay_day=DAY)
        assert "missing dated evidence" in c.last_refresh_error
    c.store.append_confirmed_signals.assert_not_called()


def test_only_real_dated_replay():
    replay = dict(signal_generation_timing="retrospective_replay", close_confirmed=True,
                  signal_complete=True, persistence_eligible=True,
                  signal_calculation_started_at="2026-12-22T06:12:00+00:00",
                  signal_generated_at="2026-12-22T14:13:00+08:00")
    state._require_dated_valuation_write(DAY, replay, NOW)
    for change in (dict(signal_generation_timing="close_confirmed"), dict(close_confirmed=False),
                   dict(signal_complete=False), dict(persistence_eligible=False),
                   dict(signal_calculation_started_at="2026-12-21T16:00:00+08:00"),
                   dict(signal_generated_at="2026-12-22T14:16:00+08:00")):
        with pytest.raises(RuntimeError):
            state._require_dated_valuation_write(DAY, {**replay, **change}, NOW)
