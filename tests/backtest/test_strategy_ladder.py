import numpy as np
import pandas as pd
import pytest

from backtest import portfolio_trend as pt
from backtest import strategy_ladder as sl

MONDAY = "2022-01-03"


def _bars(rows, start=MONDAY):
    """One symbol from (open, high, low, close) rows."""
    idx = pd.date_range(start, periods=len(rows), freq="D")
    a = np.array(rows, float)
    p = {f: pd.DataFrame({"A": a[:, i]}, idx) for i, f in enumerate(("open", "high", "low", "close"))}
    p["funding"] = pd.DataFrame({"A": 0.0}, idx)
    return p


def _weights(panel, value):
    """Weight decided on the last bar before each Monday (index -1 = first bar here)."""
    w = pd.DataFrame(np.nan, panel["close"].index, ["A"])
    w.iloc[0] = value
    return w


FLAT = (100, 100, 100, 100)
NO_COST = dict(cost=0.0, stop_slip=0.0)


def _run(rows, value=1.0, atr=2.0, **kw):
    p = _bars(rows)
    a = pd.DataFrame(atr, p["close"].index, ["A"])
    return sl.simulate(p, _weights(p, value), atr=a, **{**NO_COST, **kw})


def test_decision_is_traded_at_the_next_open_not_the_decision_bar():
    r = _run([(50, 100, 50, 100), (110, 121, 110, 121)])
    assert r.net.tolist() == pytest.approx([0, 0.1])


def test_long_stop_fills_at_the_stop_price():
    r = _run([FLAT, (100, 101, 90, 100)], stop=2)          # stop at 100 - 2*2
    assert r.net.iloc[1] == pytest.approx(-0.04)


def test_gap_through_the_stop_fills_at_the_open():
    r = _run([FLAT, FLAT, (90, 99, 89, 98)], stop=2)
    assert r.net.iloc[2] == pytest.approx(-0.10)


def test_stop_wins_when_stop_and_target_are_both_touched():
    r = _run([FLAT, (100, 120, 90, 110)], stop=2, target=2)
    assert r.net.iloc[1] == pytest.approx(-0.04)


def test_short_target_fills_at_the_target_and_the_symbol_stays_flat():
    rows = [FLAT, (100, 101, 91, 95), (95, 130, 60, 60)]
    r = _run(rows, value=-1.0, stop=2, target=2)           # target 100 - 8
    assert r.net.tolist() == pytest.approx([0, 0.08, 0])


def test_trailing_stop_uses_highs_up_to_the_previous_day_only():
    rows = [FLAT, (100, 120, 100, 118), (118, 119, 110, 112)]
    r = _run(rows, stop=2, trail=True)
    # day 1: the new high of 120 may not stop the same day; day 2 stop = 116
    assert r.net.iloc[1] == pytest.approx(0.18)
    assert (1 + r.net).prod() == pytest.approx(1.16)


def test_costs_are_charged_per_leg_and_stops_pay_extra_slippage():
    r = _run([FLAT, (100, 100, 90, 95)], stop=2, cost=0.001, stop_slip=0.002)
    assert r.net.iloc[1] == pytest.approx(-0.04 - 0.001 - 0.96 * 0.003)


def test_long_pays_positive_funding_and_unknown_funding_costs_both_sides():
    p = _bars([FLAT, FLAT, FLAT])
    p["funding"].iloc[1] = 0.01
    p["funding"].iloc[2] = np.nan
    r = sl.simulate(p, _weights(p, -1.0), atr=None, **NO_COST)
    assert r.net.iloc[1] == pytest.approx(0.01)
    assert r.net.iloc[2] < 0


def test_delisted_symbol_is_closed_at_its_last_close():
    p = _bars([FLAT, FLAT, FLAT, FLAT])
    for f in p:
        p[f].iloc[2:] = np.nan
    r = sl.simulate(p, _weights(p, 1.0), atr=None, cost=0.001, stop_slip=0)
    assert r.net.iloc[2] == pytest.approx(-0.001, rel=1e-2) and r.net.iloc[3] == 0


def test_drawdown_brake_halves_new_positions():
    p = _bars([FLAT, (100, 100, 80, 80), (80, 80, 80, 80), (80, 88, 80, 88)])
    w = pd.DataFrame({"A": [1.0, np.nan, 1.0, np.nan]}, p["close"].index)
    r = sl.simulate(p, w, atr=None, brake=0.10, **NO_COST)
    assert r.net.iloc[3] == pytest.approx(0.05)


def test_band_skips_small_changes_but_not_a_change_of_side():
    p = _bars([FLAT] * 4)
    w = pd.DataFrame({"A": [1.0, 1.1, -1.0, np.nan]}, p["close"].index)
    r = sl.simulate(p, w, atr=None, cost=0.01, stop_slip=0, band=0.25)
    assert r.turnover.tolist() == pytest.approx([0, 1, 0, 2], abs=0.05)


def _market(days=400, n=25, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2021-01-01", periods=days, freq="D")
    cols = [f"S{i}" for i in range(n - 1)] + ["BTCUSDT"]
    close = pd.DataFrame(100 * np.exp(rng.normal(0, 0.03, (days, n)).cumsum(0)), idx, cols)
    open_ = close.shift(1).fillna(100.0)
    hi, lo = np.maximum(open_, close) * 1.01, np.minimum(open_, close) * 0.99
    return {"open": open_, "high": hi, "low": lo, "close": close,
            "quote_volume": pd.DataFrame(rng.lognormal(15, 1, (days, n)), idx, cols),
            "funding": pd.DataFrame(rng.normal(0, 1e-4, (days, n)), idx, cols)}


def test_trend_weights_match_the_earlier_registered_study():
    m = _market()
    el = pt.universe(m["close"], m["quote_volume"])
    new = sl.weights(m["close"], el, sl.scores("S0", m, el)).ffill().fillna(0.0)
    pd.testing.assert_frame_equal(new, pt.target_weights(m["close"], el), check_exact=False)


@pytest.mark.parametrize("name", ["S0", "S1", "S2", "S3", "S4", "S5", "M1", "M2"])
def test_no_signal_reads_the_future(name):
    if name == "M2":
        pytest.importorskip("lightgbm")
    m = _market()
    el = pt.universe(m["close"], m["quote_volume"])
    cut = m["close"].index[300]
    full = sl.scores(name, m, el)
    past = {k: v.loc[:cut] for k, v in m.items()}
    part = sl.scores(name, past, el.loc[:cut])
    assert full.loc[:cut].notna().any().any()
    pd.testing.assert_frame_equal(full.loc[:cut], part, check_exact=False)


def test_model_learns_only_from_closed_labels():
    """A label needs 7 more days after the feature day."""
    days = pd.date_range("2021-01-01", periods=60, freq="D")
    train = sl.training_days(days, first_prediction=days[40])
    assert train[-1] == days[40] - pd.Timedelta(days=sl.HORIZON)


def test_deflated_sharpe_falls_with_the_number_of_trials():
    rng = np.random.default_rng(0)
    net = pd.Series(rng.normal(0.001, 0.01, 900))
    one, many = (sl.deflated_sharpe(net, k, trial_sd=0.5) for k in (1, 24))
    assert 0.9 < one <= 1 and many < one


def test_acceptance_needs_both_halves():
    base = {"sharpe": 0.5, "h1": 0.4, "h2": 0.6}
    assert sl.accepted(base, {"sharpe": 0.7, "h1": 0.5, "h2": 0.9})
    assert not sl.accepted(base, {"sharpe": 0.9, "h1": 0.3, "h2": 1.5})
    assert not sl.accepted(base, {"sharpe": 0.55, "h1": 0.5, "h2": 0.7})
