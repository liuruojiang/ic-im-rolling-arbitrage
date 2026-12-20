"""Resume one pending close through the original writer before the next open."""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path

import poe_ic_im_mainline_v1_4_bot as strategy
from poe_ic_im_v1_4_server import LedgerCoordinator
from poe_ic_im_v1_4_state import StateStore


def preopen_window(now: datetime) -> tuple[date, datetime]:
    if now.utcoffset() is None:
        raise ValueError("取数时钟缺少时区")
    now = now.astimezone(strategy.BEIJING)
    strategy._require_official_exchange_calendar(now.date(), "盘前续接")
    deadline = datetime.combine(now.date(), time(9, 30), tzinfo=strategy.BEIJING)
    if not strategy._is_exchange_trading_day(now.date()) or now >= deadline:
        raise ValueError("盘前续接仅在交易日09:30前开放")
    signal_day = strategy._latest_completed_exchange_day(now)
    if signal_day < strategy.fear_grid.SAME_DAY_REQUIRED_FROM:
        raise ValueError("信号日在盘前复核规则生效前")
    return signal_day, deadline


def resume_preopen(state_dir: Path, *, observed: dict | None = None) -> dict:
    """Confirm the original close using a native or already authenticated observation.

    Callers transporting evidence collected on another host must authenticate its
    origin before invoking this entry.  The state writer validates the original
    source fields, timestamps, signal day and transaction cutoff in either case.
    """
    signal_day, deadline = preopen_window(datetime.now(strategy.BEIJING))
    store = StateStore(state_dir, journal_deadline=deadline)
    # Read before coordinator construction to disallow automatic bootstrapping.
    current = store.load_latest()
    verified = date.fromisoformat(current["verified_day"])
    if verified == signal_day:
        return {"status": "already_confirmed", "verified_day": str(verified), "digest": current["digest"]}
    if strategy._roll_forward_exchange_day(verified + timedelta(days=1), require_official=True) != signal_day:
        raise RuntimeError("盘前入口只接受恰好欠一个信号日的已验证账本")
    LedgerCoordinator(store)  # Enforce the normal production migration receipt.
    recovered = store.recover_committed_successor(current, signal_day)
    if recovered is not None:
        return {"status": "confirmed", "verified_day": str(signal_day), "digest": recovered["digest"],
                "journal_updated_at": recovered["updated_at"], "execution_cutoff": deadline.isoformat()}
    if signal_day >= strategy.fear_grid.VALUATION_ONLY_FROM:
        raise RuntimeError("纯估值网格缺少收盘账本，禁止盘前补取旧来源")
    store.load_pending_fear(current, signal_day)
    observation = strategy.fear_grid.fetch_score(signal_day, "close") if observed is None else observed
    updated = store.resolve_pending_fear(current, signal_day, observed=observation)
    return {"status": "confirmed", "verified_day": updated["verified_day"], "digest": updated["digest"],
            "journal_updated_at": updated["updated_at"], "execution_cutoff": deadline.isoformat()}


def expire_pending_after_open(state_dir: Path) -> dict:
    """Resolve exactly the missed previous close without fetching late Fear data."""
    now = datetime.now(strategy.BEIJING)
    strategy._require_official_exchange_calendar(now.date(), "盘后过期留仓")
    if not strategy._is_exchange_trading_day(now.date()) or not time(9, 30) <= now.time() < time(15):
        raise ValueError("过期开盘留仓入口仅在交易日09:30至15:00前开放")
    signal_day = strategy._latest_completed_exchange_day(now)
    if signal_day < strategy.fear_grid.SAME_DAY_REQUIRED_FROM:
        raise ValueError("信号日在盘前复核规则生效前")
    cutoff = strategy.fear_grid.next_open_cutoff(signal_day)
    if now < cutoff:
        raise RuntimeError("原信号日的开盘截止尚未到达")
    store = StateStore(state_dir)
    current = store.load_latest()
    verified = date.fromisoformat(current["verified_day"])
    if verified == signal_day:
        return {"status": "already_confirmed", "verified_day": str(verified), "digest": current["digest"]}
    if strategy._roll_forward_exchange_day(verified + timedelta(days=1), require_official=True) != signal_day:
        raise RuntimeError("过期入口只接受恰好欠一个信号日的已验证账本")
    LedgerCoordinator(store)
    updated = store.recover_committed_successor(current, signal_day)
    if updated is None:
        updated = store.resolve_pending_fear(current, signal_day)
    expired = all(s.get("grid_decision_status") == strategy.fear_grid.EXPIRED_PREOPEN
                  for s in updated["signals"].values())
    return {"status": "expired_no_trade" if expired else "confirmed",
            "verified_day": updated["verified_day"], "digest": updated["digest"],
            "journal_updated_at": updated["updated_at"], "execution_cutoff": cutoff.isoformat()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True, type=Path)
    print(json.dumps(resume_preopen(parser.parse_args().state_dir), ensure_ascii=False))
