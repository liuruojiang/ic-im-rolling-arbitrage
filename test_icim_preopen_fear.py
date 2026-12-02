"""Pre-open receipt contract using retained provider responses from a Friday."""
from datetime import datetime
import gzip
import json
from pathlib import Path

import pytest

import run_icim_preopen_fear as preopen

FIXTURE = Path(__file__).parent / "tests/fixtures/fear_split_20261109"


def test_overnight_capture_with_real_provider_bytes(monkeypatch, tmp_path):
    moment = datetime.fromisoformat("2026-11-09T09:00:01+08:00")

    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)

    monkeypatch.setattr(preopen.fear, "datetime", FrozenClock)
    monkeypatch.setattr(preopen.fear, "_bounded_get", lambda url, limit: gzip.decompress(
        (FIXTURE / ("source.csv.gz" if url == preopen.fear.CSV_URL else "page.html.gz")).read_bytes()))
    receipt = preopen.collect(now=lambda: moment)
    assert receipt["status"] == "available", receipt
    assert receipt["signal_date"] == "2026-11-06"
    assert receipt["observation"]["fear_greed_index"] == 18.97
    assert json.loads(preopen.write_receipt(tmp_path, receipt).read_text(encoding="utf-8")) == receipt

    # A second check never consumes the earlier check's timestamp or result.
    capture = iter([moment, moment.replace(hour=9, minute=30)])
    assert preopen.collect(now=lambda: next(capture))["status"] == "missed_cutoff"


@pytest.mark.parametrize("stamp,status", [
    ("2026-12-03T08:59:00+08:00", "outside_preopen_window"),
    ("2026-12-03T09:30:00+08:00", "outside_preopen_window"),
    ("2026-12-05T09:00:00+08:00", "non_trading_day"),
])
def test_no_collection_outside_session(stamp, status):
    receipt = preopen.collect(now=lambda: datetime.fromisoformat(stamp),
                              fetch=lambda *_: pytest.fail("unexpected fetch"))
    assert receipt["status"] == status


def test_failed_source_never_generates_value_or_decision():
    def offline(*_):
        raise TimeoutError("provider timed out")

    receipt = preopen.collect(now=lambda: datetime.fromisoformat("2026-12-03T09:20:00+08:00"), fetch=offline)
    assert receipt["signal_date"] == "2026-12-02"
    assert receipt["status"] == "unavailable" and "observation" not in receipt
