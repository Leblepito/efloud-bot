import numpy as np
import pandas as pd
import pytest

from backtest import new_information as ni

IDX = pd.date_range("2022-01-01", periods=12, freq="D")


def _close():
    c = pd.DataFrame(100.0, IDX, ["OLD", "NEW", "BTCUSDT"])
    c.loc[:"2022-01-03", "NEW"] = np.nan
    return c


def test_new_listing_is_shorted_from_the_second_open_and_hedged_with_btc():
    w = ni.listing_weights(_close(), hold=3, archive_start="2021-12-01", known=["OLD", "BTCUSDT"])
    # listed 01-04; decided on 01-05 and traded at the open of 01-06; held for 3 days
    held = w["NEW"] != 0
    assert list(held.index[held].strftime("%m-%d")) == ["01-05", "01-06", "01-07"]
    assert w.loc["2022-01-05", "NEW"] == pytest.approx(-0.05)
    assert w.loc["2022-01-05", "BTCUSDT"] == pytest.approx(0.05)
    assert (w["OLD"] == 0).all()


def test_gross_is_capped_when_many_coins_list_together():
    names = [f"N{i}" for i in range(40)]
    c = pd.DataFrame(100.0, IDX, [*names, "BTCUSDT"])
    c.loc[:"2022-01-03", names] = np.nan
    w = ni.listing_weights(c, hold=3, archive_start="2021-12-01", known=["BTCUSDT"])
    assert w.abs().sum(axis=1).max() == pytest.approx(2.0)


def test_scores_point_the_registered_way():
    cols = ["A", "B", "C"]
    members = pd.DataFrame(True, IDX, cols)
    volume = pd.DataFrame(10.0, IDX, cols)
    taker = pd.DataFrame([[8.0, 5.0, 2.0]] * len(IDX), IDX, cols)
    assert ni.taker_score(taker, volume, members).iloc[-1].tolist() == [1, 0, -1]
    sundays = pd.DatetimeIndex(["2022-01-02", "2022-01-09"])
    oi = pd.DataFrame([[1.0, 1, 1], [3, 2, 1]], sundays, cols)
    got = ni.weekly_score(-(oi / oi.shift(1) - 1), members)
    assert got.loc["2022-01-09"].tolist() == [-1, 0, 1]
    assert got.drop(pd.Timestamp("2022-01-09")).isna().all().all()


def test_missing_week_gives_no_open_interest_signal():
    sundays = pd.DatetimeIndex(["2022-01-02", "2022-01-16"])
    oi = pd.DataFrame({"A": [1.0, 2.0]}, sundays)
    assert ni.weekly_growth(oi).isna().all().all()


def test_without_best_removes_two_coins_and_the_best_month():
    idx = pd.date_range("2022-01-01", periods=59, freq="D")
    by = pd.DataFrame(0.0, idx, list("ABCD"))
    by.iloc[0] = [5, 4, 1, 0]
    by.iloc[40] = [0, 0, 0, 0.5]
    assert ni.without_best(by) == pytest.approx(0.5)


def test_listings_after_the_last_allowed_day_are_ignored():
    args = dict(hold=3, archive_start="2021-12-01", known=["OLD", "BTCUSDT"])
    assert (ni.listing_weights(_close(), last_listing="2022-01-03", **args) == 0).all().all()
    assert (ni.listing_weights(_close(), last_listing="2022-01-04", **args)["NEW"] < 0).any()
