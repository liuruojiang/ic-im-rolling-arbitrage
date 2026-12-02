"""Collect dated IC/IM fear evidence on the trading morning after a signal."""
from __future__ import annotations

import argparse
import json
import os
import uuid
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import ic_im_fear_grid_v1 as fear
import poe_ic_im_mainline_v1_4_bot as strategy

BEIJING = ZoneInfo("Asia/Shanghai")
OUTPUT = Path(__file__).resolve().parent / "outputs" / "icim_preopen_fear"


def collect(*, now, fetch=fear.fetch_score):
    start = now().astimezone(BEIJING)
    receipt = {"started_at": start.isoformat(), "execution_day": start.date().isoformat()}
    try:
        strategy._require_official_exchange_calendar(start.date(), "盘前恐慌取数")
        if not strategy._is_exchange_trading_day(start.date()):
            return dict(receipt, status="non_trading_day")
        if not time(9) <= start.time() < time(9, 30):
            return dict(receipt, status="outside_preopen_window")
        signal_day = fear.previous_exchange_session(start.date())
        receipt["signal_date"] = signal_day.isoformat()
        observation = fetch(signal_day, "close")
        receipt["observation"] = observation
        finished = now().astimezone(BEIJING)
        receipt["finished_at"] = finished.isoformat()
        # The formal validator binds cross-day observations to their creation
        # time. This timestamp describes evidence generation, never a prior close.
        fear.validate_source_evidence(
            {**observation, "market_date": signal_day.isoformat(), "close_confirmed": True,
             "signal_generated_at": finished.isoformat(), "signal_generation_timing": "retrospective_replay"},
            validation_clock=finished,
        )
        if (finished.date() != start.date() or finished.time() >= time(9, 30)
                or not start.replace(microsecond=0) <= datetime.fromisoformat(observation["fear_fetch_started_at"])
                <= datetime.fromisoformat(observation["fear_retrieved_at"]) <= finished):
            return dict(receipt, status="missed_cutoff")
        if (observation.get("fear_greed_index") is None or observation.get("fear_fallback_applied") is not False
                or observation.get("fear_data_date") != signal_day.isoformat()
                or observation.get("fear_strategy_metric") != "legacy_six_component_sentiment"):
            return dict(receipt, status="pending")
        return dict(receipt, status="available")
    except Exception as exc:
        return dict(receipt, status="unavailable", error=f"{type(exc).__name__}: {exc}")


def write_receipt(folder: Path, receipt: dict) -> Path:
    directory = folder / receipt["execution_day"]
    directory.mkdir(parents=True, exist_ok=True)
    identity = uuid.uuid4().hex
    temporary = directory / (identity + ".tmp")
    target = directory / (receipt["started_at"][11:19].replace(":", "") + "-" + identity + ".json")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.rename(target)
    return target


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=OUTPUT)
    args = parser.parse_args()
    receipt = collect(now=lambda: datetime.now(BEIJING))
    write_receipt(args.out, receipt)
    return 0 if receipt["status"] in {"available", "non_trading_day", "outside_preopen_window"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
