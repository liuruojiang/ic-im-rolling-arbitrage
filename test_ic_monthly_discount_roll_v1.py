import pandas as pd
import pytest

from ic_monthly_discount_roll_v1 import (
    Cycle,
    build_cycles,
    build_futures_daily,
    merge_indices,
    metric_from_returns,
    third_friday,
)


def test_third_friday() -> None:
    assert third_friday(pd.Timestamp("2026-08-01")) == pd.Timestamp("2026-08-21")
    assert third_friday(pd.Timestamp("2015-05-01")) == pd.Timestamp("2015-05-15")


def test_roll_gap_is_not_counted_as_return() -> None:
    futures = pd.DataFrame(
        [
            {"date": pd.Timestamp("2024-01-18"), "contract": "IC2401", "settle": 100.0, "close": 100.0, "volume": 1, "open_interest": 1},
            {"date": pd.Timestamp("2024-01-19"), "contract": "IC2401", "settle": 102.0, "close": 102.0, "volume": 1, "open_interest": 0},
            {"date": pd.Timestamp("2024-01-19"), "contract": "IC2402", "settle": 95.0, "close": 95.0, "volume": 1, "open_interest": 1},
            {"date": pd.Timestamp("2024-01-22"), "contract": "IC2402", "settle": 96.0, "close": 96.0, "volume": 1, "open_interest": 1},
        ]
    )
    cycles = [
        Cycle("IC2401", pd.Timestamp("2024-01-18"), pd.Timestamp("2024-01-19"), pd.Timestamp("2024-01-19"), True),
        Cycle("IC2402", pd.Timestamp("2024-01-19"), pd.Timestamp("2024-01-22"), pd.Timestamp("2024-02-16"), False),
    ]
    # Concatenated monthly input can reuse index labels without repeating quote dates.
    futures.index = [0] * len(futures)
    daily, schedule = build_futures_daily(futures, cycles)
    assert daily["date"].tolist() == [
        pd.Timestamp("2024-01-18"),
        pd.Timestamp("2024-01-19"),
        pd.Timestamp("2024-01-22"),
    ]
    assert daily["ic_gross_ret"].tolist() == pytest.approx([0.0, 0.02, 96.0 / 95.0 - 1.0])
    assert daily.loc[daily["date"].eq(pd.Timestamp("2024-01-19")), "cost_rate"].item() == pytest.approx(0.0002)
    assert len(schedule) == 2


def test_metric_from_returns_includes_compounding() -> None:
    result = metric_from_returns(pd.Series([0.10, -0.10]))
    assert result["total_return"] == pytest.approx(-0.01)
    assert result["max_drawdown"] == pytest.approx(-0.10)


@pytest.mark.parametrize("bad", [float("nan"), 0, -1, float("inf")])
@pytest.mark.parametrize("index", [0, 1, 2])
def test_unpriced_contract_cannot_be_carried_forward(bad, index):
    days = pd.date_range("2026-09-28", periods=3)
    quotes = pd.DataFrame(dict(date=days, contract="IC2610", settle=[100., 101., 102.],
                               close=100., volume=1, open_interest=1))
    quotes.loc[index, "settle"] = bad
    cycle = Cycle("IC2610", days[0], days[-1], pd.Timestamp("2026-10-16"), False)
    with pytest.raises(RuntimeError, match=f"settlement for IC2610 on {days[index].date()}"):
        build_futures_daily(quotes, [cycle])


def test_missing_day_in_active_contract_or_missing_index_close_is_refused():
    days = pd.date_range("2026-09-28", periods=3)
    quotes = pd.DataFrame(dict(date=days, contract="IC2610", settle=[100., 101., 102.],
                               close=100., volume=1, open_interest=1))
    cycle = Cycle("IC2610", days[0], days[-1], pd.Timestamp("2026-10-16"), False)
    served, _ = build_futures_daily(quotes, [cycle])
    quotes.loc[1, "contract"] = "IC2611"
    with pytest.raises(RuntimeError, match="Missing settlement"):
        build_futures_daily(quotes, [cycle])
    index = quotes[["date", "close"]].copy()
    index.loc[1, "close"] = float("nan")
    with pytest.raises(RuntimeError, match="Invalid CSI 500 tri close"):
        merge_indices(served, quotes, index)


def test_expiry_cutoff_uses_both_same_day_settlements_and_keeps_prior_returns():
    start = pd.Timestamp("2015-04-16")
    expiry = pd.Timestamp("2015-05-15")
    prior = expiry - pd.offsets.BDay()
    following = expiry + pd.offsets.BDay()
    quotes = pd.DataFrame(dict(
        date=[start, prior, prior, expiry, expiry, following],
        contract=["IC1505", "IC1505", "IC1506", "IC1505", "IC1506", "IC1506"],
        settle=[100., 101., 94., 102., 95., 96.], close=100., volume=0, open_interest=0,
    ))
    cutoff = quotes[quotes.date <= expiry]
    cycles = build_cycles(cutoff, expiry)
    assert cycles == build_cycles(quotes, expiry)
    assert cycles[-1].entry_date == cycles[-1].exit_date == expiry
    assert cycles[-1].contract == "IC1506" and not cycles[-1].complete
    daily, _ = build_futures_daily(cutoff, cycles)
    extended, _ = build_futures_daily(quotes, build_cycles(quotes, following))
    pd.testing.assert_frame_equal(daily, extended.iloc[:-1], check_exact=True)
    assert daily["cost_rate"].tolist() == pytest.approx([.0001, 0., .0002])
    assert daily["ic_net_ret"].iloc[-1] == pytest.approx(102. / 101. * .9998 - 1.)
    assert extended["ic_gross_ret"].iloc[-1] == pytest.approx(96. / 95. - 1.)
    with pytest.raises(RuntimeError, match="expiry settlement"):
        build_cycles(quotes.drop(index=3), following)
    with pytest.raises(RuntimeError, match="No settlement"):
        build_cycles(cutoff.drop(index=4), expiry)


def test_index_alignment_rejects_missing_endpoints_and_interior_futures_gap():
    days = pd.to_datetime(["2026-09-28", "2026-09-29", "2026-09-30"])
    quotes = pd.DataFrame(dict(date=days, contract="IC2610", settle=[100., 101., 102.],
                               close=100., volume=0, open_interest=0))
    cycle = Cycle("IC2610", days[0], days[-1], pd.Timestamp("2026-10-16"), False)
    daily, _ = build_futures_daily(quotes, [cycle])
    index = quotes[["date", "close"]]
    with pytest.raises(RuntimeError, match="Index alignment"):
        merge_indices(daily, index.iloc[1:], index)
    with pytest.raises(RuntimeError, match="Index alignment"):
        merge_indices(daily, index, index.iloc[:-1])
    partial = index.drop(index=1)
    for price, tri in [(index, index), (partial, index), (index, partial)]:
        with pytest.raises(RuntimeError, match="Missing futures settlement date.*2026-09-29"):
            merge_indices(daily.drop(index=1), price, tri)
    with pytest.raises(RuntimeError, match="Duplicate settlement"):
        build_futures_daily(pd.concat([quotes, quotes.iloc[[1]]]), [cycle])


def test_missing_exchange_session_can_break_multiple_settlement_chains():
    # Actual CFFEX quotes around Qingming. Removing Monday also removes
    # the session from the futures calendar, even when every contract is present.
    days = pd.to_datetime(["2025-04-03", "2025-04-07", "2025-04-08"])
    quotes = pd.DataFrame(dict(
        date=days.repeat(2), contract=["IC2504", "IC2505"] * 3,
        settle=[5818.0, 5773.0, 5236.2, 5195.8, 5231.4, 5169.6],
        pre_settle=[5868.2, 5823.2, 5818.0, 5773.0, 5236.2, 5195.8],
        close=100., volume=0, open_interest=0,
    ))
    cycle = Cycle("IC2504", days[0], days[-1], pd.Timestamp("2025-04-18"), False)
    daily, _ = build_futures_daily(quotes, [cycle])
    assert daily["ic_gross_ret"].iloc[-1] == pytest.approx(5231.4 / 5236.2 - 1)
    with pytest.raises(RuntimeError, match="Settlement discontinuity.*2025-04-03.*2025-04-08"):
        build_futures_daily(quotes[quotes.date != days[1]], [cycle])

    # A single correction across a holiday, missing reference data and
    # corrections on consecutive trading days do not prove a missing session.
    quotes.loc[2, "pre_settle"] += .2
    quotes.loc[[4, 5], "pre_settle"] += .2
    for reference in [5773.0, None, 0., float("inf")]:
        quotes.loc[3, "pre_settle"] = reference
        revised, _ = build_futures_daily(quotes, [cycle])
        pd.testing.assert_frame_equal(revised, daily, check_exact=True)

    # A second contract cannot corroborate a break without a current quote.
    quotes.loc[3, "pre_settle"] = 5773.2
    incomplete = quotes.astype({"settle": "Float64"})
    incomplete.loc[3, "settle"] = pd.NA
    alone = quotes[quotes.contract == "IC2504"].astype({"settle": object, "pre_settle": object})
    for sample in [incomplete, alone]:
        revised, _ = build_futures_daily(sample, [cycle])
        pd.testing.assert_frame_equal(revised, daily, check_exact=True, check_dtype=False)


def test_closed_session_in_frozen_csi500_feeds_is_only_reported_as_dropped():
    days = pd.to_datetime(["2018-06-15", "2018-06-18", "2018-06-19"])
    quotes = pd.DataFrame(dict(date=days[[0, 2]], contract="IC1807", settle=[100., 102.],
                               close=100., volume=0, open_interest=0))
    cycle = Cycle("IC1807", days[0], days[-1], pd.Timestamp("2018-07-20"), False)
    daily, _ = build_futures_daily(quotes, [cycle])
    index = pd.DataFrame(dict(date=days, close=[5483.94, 5483.95, 5141.71]))
    aligned, dropped = merge_indices(daily, index, index)
    assert dropped["price_dates_not_common"] == dropped["tri_dates_not_common"] == ["2018-06-18"]
    assert aligned["csi500_price_ret"].iloc[1] == pytest.approx(5141.71 / 5483.94 - 1.)


def test_inception_before_april_expiry_still_starts_in_the_listed_may_contract():
    day = pd.Timestamp("2015-04-16")
    quotes = pd.DataFrame(dict(date=[day], contract="IC1505", settle=7642.8,
                               close=7707.8, volume=0, open_interest=0))
    cycles = build_cycles(quotes, day)
    daily, _ = build_futures_daily(quotes, cycles)
    assert len(cycles) == 1 and not cycles[0].complete
    assert daily["ic_net_ret"].tolist() == pytest.approx([-.0001])
