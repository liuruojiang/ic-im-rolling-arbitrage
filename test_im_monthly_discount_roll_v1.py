import pandas as pd
import pytest

from im_monthly_discount_roll_v1 import (
    CASH_ASSET_ANNUAL_RETURN,
    CASH_ASSET_DAILY_RETURN,
    CASH_WEIGHT,
    Cycle,
    build_cycles,
    build_futures_daily,
    merge_indices,
    metric_from_returns,
    metrics_by_window,
)


def test_roll_gap_is_not_counted_as_return() -> None:
    futures = pd.DataFrame(
        [
            {
                "date": pd.Timestamp("2024-01-18"),
                "contract": "IM2401",
                "settle": 100.0,
                "close": 100.0,
                "volume": 1,
                "open_interest": 1,
            },
            {
                "date": pd.Timestamp("2024-01-19"),
                "contract": "IM2401",
                "settle": 102.0,
                "close": 102.0,
                "volume": 1,
                "open_interest": 0,
            },
            {
                "date": pd.Timestamp("2024-01-19"),
                "contract": "IM2402",
                "settle": 95.0,
                "close": 95.0,
                "volume": 1,
                "open_interest": 1,
            },
            {
                "date": pd.Timestamp("2024-01-22"),
                "contract": "IM2402",
                "settle": 96.0,
                "close": 96.0,
                "volume": 1,
                "open_interest": 1,
            },
        ]
    )
    cycles = [
        Cycle("IM2401", pd.Timestamp("2024-01-18"), pd.Timestamp("2024-01-19"), pd.Timestamp("2024-01-19"), True),
        Cycle("IM2402", pd.Timestamp("2024-01-19"), pd.Timestamp("2024-01-22"), pd.Timestamp("2024-02-16"), False),
    ]
    # Concatenated monthly input can reuse index labels without repeating quote dates.
    futures.index = [0] * len(futures)
    daily, schedule = build_futures_daily(futures, cycles)
    assert daily["date"].tolist() == [
        pd.Timestamp("2024-01-18"),
        pd.Timestamp("2024-01-19"),
        pd.Timestamp("2024-01-22"),
    ]
    assert daily["im_gross_ret"].tolist() == pytest.approx([0.0, 0.02, 96.0 / 95.0 - 1.0])
    assert daily.loc[daily["date"].eq(pd.Timestamp("2024-01-19")), "cost_rate"].item() == pytest.approx(0.0002)
    assert len(schedule) == 2


def test_cash_layer_is_70pct_of_3pct_asset() -> None:
    assert CASH_WEIGHT == pytest.approx(0.70)
    assert CASH_ASSET_ANNUAL_RETURN == pytest.approx(0.03)
    assert (1.0 + CASH_ASSET_DAILY_RETURN) ** 252 - 1.0 == pytest.approx(0.03)
    assert CASH_WEIGHT * CASH_ASSET_ANNUAL_RETURN == pytest.approx(0.021)


def test_unavailable_windows_are_na() -> None:
    dates = pd.bdate_range("2022-07-22", "2026-08-14")
    daily = pd.DataFrame({"date": dates})
    for column in {
        "im_gross_ret",
        "im_net_ret",
        "csi1000_price_ret",
        "csi1000_tri_ret",
        "gross_vs_price_ret",
        "net_vs_price_ret",
        "gross_vs_tri_ret",
        "im_net_plus_cash_ret",
        "net_basis_plus_cash_ret",
    }:
        daily[column] = 0.0
    metrics = metrics_by_window(daily)
    assert not metrics.loc[metrics["window"].eq("10y"), "available"].any()
    assert not metrics.loc[metrics["window"].eq("5y"), "available"].any()
    assert metrics.loc[metrics["window"].eq("3y"), "available"].all()
    assert metrics.loc[metrics["window"].eq("10y"), "cagr"].isna().all()


def test_metric_from_returns_compounds() -> None:
    result = metric_from_returns(pd.Series([0.10, -0.10]))
    assert result["total_return"] == pytest.approx(-0.01)
    assert result["max_drawdown"] == pytest.approx(-0.10)


@pytest.mark.parametrize("bad", [float("nan"), 0, -1, float("inf")])
@pytest.mark.parametrize("index", [0, 1, 2])
def test_unpriced_contract_cannot_be_carried_forward(bad, index):
    days = pd.date_range("2026-09-28", periods=3)
    quotes = pd.DataFrame(dict(date=days, contract="IM2610", settle=[100., 101., 102.],
                               close=100., volume=1, open_interest=1))
    quotes.loc[index, "settle"] = bad
    cycle = Cycle("IM2610", days[0], days[-1], pd.Timestamp("2026-10-16"), False)
    with pytest.raises(RuntimeError, match=f"settlement for IM2610 on {days[index].date()}"):
        build_futures_daily(quotes, [cycle])


def test_missing_day_in_active_contract_or_missing_index_close_is_refused():
    days = pd.date_range("2026-09-28", periods=3)
    quotes = pd.DataFrame(dict(date=days, contract="IM2610", settle=[100., 101., 102.],
                               close=100., volume=1, open_interest=1))
    cycle = Cycle("IM2610", days[0], days[-1], pd.Timestamp("2026-10-16"), False)
    served, _ = build_futures_daily(quotes, [cycle])
    quotes.loc[1, "contract"] = "IM2611"
    with pytest.raises(RuntimeError, match="Missing settlement"):
        build_futures_daily(quotes, [cycle])
    index = quotes[["date", "close"]].copy()
    index.loc[1, "close"] = float("nan")
    with pytest.raises(RuntimeError, match="Invalid CSI 1000 tri close"):
        merge_indices(served, quotes, index)


def test_expiry_cutoff_uses_both_same_day_settlements_and_keeps_prior_returns():
    start = pd.Timestamp("2022-07-22")
    expiry = pd.Timestamp("2022-08-19")
    prior = expiry - pd.offsets.BDay()
    following = expiry + pd.offsets.BDay()
    quotes = pd.DataFrame(dict(
        date=[start, prior, prior, expiry, expiry, following],
        contract=["IM2208", "IM2208", "IM2209", "IM2208", "IM2209", "IM2209"],
        settle=[100., 101., 94., 102., 95., 96.], close=100., volume=0, open_interest=0,
    ))
    cutoff = quotes[quotes.date <= expiry]
    cycles = build_cycles(cutoff, expiry)
    assert cycles == build_cycles(quotes, expiry)
    assert cycles[-1].entry_date == cycles[-1].exit_date == expiry
    assert cycles[-1].contract == "IM2209" and not cycles[-1].complete
    daily, _ = build_futures_daily(cutoff, cycles)
    extended, _ = build_futures_daily(quotes, build_cycles(quotes, following))
    pd.testing.assert_frame_equal(daily, extended.iloc[:-1], check_exact=True)
    assert daily["cost_rate"].tolist() == pytest.approx([.0001, 0., .0002])
    assert daily["im_net_ret"].iloc[-1] == pytest.approx(102. / 101. * .9998 - 1.)
    assert extended["im_gross_ret"].iloc[-1] == pytest.approx(96. / 95. - 1.)
    with pytest.raises(RuntimeError, match="expiry settlement"):
        build_cycles(quotes.drop(index=3), following)
    with pytest.raises(RuntimeError, match="No settlement"):
        build_cycles(cutoff.drop(index=4), expiry)


def test_index_alignment_rejects_missing_endpoints_and_interior_futures_gap():
    days = pd.to_datetime(["2026-09-28", "2026-09-29", "2026-09-30"])
    quotes = pd.DataFrame(dict(date=days, contract="IM2610", settle=[100., 101., 102.],
                               close=100., volume=0, open_interest=0))
    cycle = Cycle("IM2610", days[0], days[-1], pd.Timestamp("2026-10-16"), False)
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
        date=days.repeat(2), contract=["IM2504", "IM2505"] * 3,
        settle=[6171.0, 6107.4, 5554.0, 5496.8, 5414.0, 5340.2],
        pre_settle=[6236.6, 6175.6, 6171.0, 6107.4, 5554.0, 5496.8],
        close=100., volume=0, open_interest=0,
    ))
    cycle = Cycle("IM2504", days[0], days[-1], pd.Timestamp("2025-04-18"), False)
    daily, _ = build_futures_daily(quotes, [cycle])
    assert daily["im_gross_ret"].iloc[-1] == pytest.approx(5414.0 / 5554.0 - 1)
    with pytest.raises(RuntimeError, match="Settlement discontinuity.*2025-04-03.*2025-04-08"):
        build_futures_daily(quotes[quotes.date != days[1]], [cycle])

    # A single correction across a holiday, missing reference data and
    # corrections on consecutive trading days do not prove a missing session.
    quotes.loc[2, "pre_settle"] += .2
    quotes.loc[[4, 5], "pre_settle"] += .2
    for reference in [6107.4, None, 0., float("inf")]:
        quotes.loc[3, "pre_settle"] = reference
        revised, _ = build_futures_daily(quotes, [cycle])
        pd.testing.assert_frame_equal(revised, daily, check_exact=True)


def test_holiday_expiry_uses_the_first_exchange_session_after_friday(monkeypatch):
    import im_monthly_discount_roll_v1 as roll

    # This test isolates the official 2024 February holiday roll.
    monkeypatch.setattr(roll, "START_DATE", pd.Timestamp("2024-02-08"))
    original = roll.month_starts
    monkeypatch.setattr(roll, "month_starts", lambda first, last: original(pd.Timestamp("2024-02-01"), last))
    days = pd.to_datetime(["2024-02-08", "2024-02-19", "2024-02-19"])
    quotes = pd.DataFrame(dict(date=days, contract=["IM2402", "IM2402", "IM2403"]))
    cycles = build_cycles(quotes, days[-1])
    assert cycles[0].exit_date == cycles[1].entry_date == days[-1]
