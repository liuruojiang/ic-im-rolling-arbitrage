from datetime import date, datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import ic_im_expiry_evidence_v1 as expiry

DAY = date(2026, 12, 4)
NOW = datetime(2026, 12, 4, 20, 21, tzinfo=ZoneInfo("Asia/Shanghai"))


@pytest.fixture
def close_data():
    path = Path(__file__).parent / "data/icim_510500_sina_close_20261204/2703.json"
    return json.loads(path.read_bytes())


def terms(data):
    return expiry.sina_split_put_strikes(data["packets"], data["identities"], data["sse_close"],
                                       as_of=DAY, month="202703", observed_at=NOW)


def test_complete_original_outage_snapshot(close_data):
    result = terms(close_data)
    assert len(result) == 18 and str(result["10012634"]) == "5.75"


@pytest.mark.parametrize("bad", ["prior_day", "intraday", "missing_id", "wrong_price", "wrong_strike",
                                 "wrong_contract_style", "duplicate"])
def test_conflicting_supplement_fails_closed(close_data, bad):
    if bad == "prior_day":
        close_data["sse_close"]["date"] = 20261203
    elif bad == "intraday":
        close_data["sse_close"]["time"] = 145959
    elif bad == "missing_id":
        del close_data["identities"]["10012634"]
    elif bad == "wrong_price":
        next(r for r in close_data["sse_close"]["list"] if r[5] == "10012634")[1] = 0.31
    elif bad == "wrong_strike":
        old = close_data["identities"]["10012634"].split(",")
        old[13] = "5.25"
        close_data["identities"]["10012634"] = ",".join(old)
    elif bad == "wrong_contract_style":
        old = close_data["identities"]["10012634"].split(",")
        old[16] = "A"
        close_data["identities"]["10012634"] = ",".join(old)
    else:
        close_data["packets"].append(close_data["packets"][0])
    failure = (expiry.ExpiryMasterUnavailable if bad in {"prior_day", "intraday"}
               else expiry.ExpiryEvidenceConflict)
    with pytest.raises(failure):
        terms(close_data)
