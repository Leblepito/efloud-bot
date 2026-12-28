import numpy as np
import pandas as pd
import pytest

from backtest import funding_carry as fc

FREE = fc.Costs(spot=0.0, perp=0.0)


def _panel(rows, name="A"):
    """(open, high, close) per day."""
    idx = pd.date_range("2022-01-01", periods=len(rows), freq="D")
    a = np.array(rows, float)
    return {f: pd.DataFrame({name: a[:, i]}, idx) for i, f in enumerate(("open", "high", "close"))}


def _run(spot, perp, rate=0.0, score=1.0, slots=1, costs=FREE, members=True, **kw):
    s, p = _panel(spot), _panel(perp)
    idx = p["close"].index
    f = lambda x: pd.DataFrame({"A": x}, idx)
    p["funding"] = f(rate)
    return fc.simulate(s, p, f(score), f(members), slots=slots, costs=costs, **kw)


FLAT = (100, 100, 100)


def test_price_moves_cancel_and_only_funding_is_left():
    path = [FLAT, (100, 110, 110), (110, 112, 90)]
    r = _run(path, path, rate=[0, 0.003, 0])
    # one day of funding on a notional of 2/3 of the capital
    assert r.net.tolist() == pytest.approx([0, 0.002, 0])


def test_negative_funding_is_paid_by_the_short_and_unknown_funding_costs():
    r = _run([FLAT] * 3, [FLAT] * 3, rate=[0, -0.003, np.nan])
    assert r.net.iloc[1] == pytest.approx(-0.002)
    assert r.net.iloc[2] < 0


def test_a_widening_basis_hurts():
    r = _run([FLAT, FLAT], [FLAT, (100, 103, 103)])
    assert r.net.iloc[1] == pytest.approx(-0.02)


def test_opening_and_closing_pay_both_legs():
    r = _run([FLAT] * 3, [FLAT] * 3, score=[1.0, 0.0, 0.0], costs=fc.Costs(spot=0.0015, perp=0.0012))
    assert r.net.iloc[1] == pytest.approx(-0.0018)
    assert r.equity.iloc[2] == pytest.approx(1 - 0.0036, abs=1e-5)
    assert r.pairs.tolist() == [0, 1, 0]


def test_position_is_kept_between_the_two_thresholds():
    r = _run([FLAT] * 4, [FLAT] * 4, score=[0.05, 0.12, 0.05, 0.02])
    assert r.pairs.tolist() == [0, 0, 1, 1]


def test_intraday_spike_liquidates_the_short_even_if_it_reverts():
    r = _run([FLAT, FLAT], [FLAT, (100, 160, 100)])
    assert r.liquidations == 1
    assert r.net.iloc[1] == pytest.approx(-1 / 3)          # margin gone, spot unchanged


def test_margin_is_refilled_before_a_second_rise_can_liquidate():
    up = [FLAT, (100, 130, 130), (130, 170, 170), (170, 220, 220)]
    r = _run(up, up)
    assert r.liquidations == 0 and r.equity.iloc[-1] == pytest.approx(1)


def test_no_entry_when_the_two_prices_are_not_the_same_coin():
    assert _run([(1, 1, 1)] * 3, [FLAT] * 3).pairs.sum() == 0


def test_pair_closes_at_the_last_close_when_one_leg_ends():
    spot = [FLAT, FLAT, (np.nan,) * 3]
    r = _run(spot, [FLAT] * 3, costs=fc.Costs(spot=0.0, perp=0.003))
    assert r.pairs.tolist() == [0, 1, 0] and r.net.iloc[2] == pytest.approx(-0.002, rel=1e-2)


def test_best_funding_first_when_slots_are_short():
    idx = pd.date_range("2022-01-01", periods=2, freq="D")
    both = lambda a, b: pd.DataFrame({"A": a, "B": b}, idx)
    px = {f: both(100.0, 100.0) for f in ("open", "high", "close")}
    r = fc.simulate(px, px | {"funding": both(0.0, 0.003)}, both(0.2, 0.4), both(True, True), slots=1, costs=FREE)
    assert r.pairs.iloc[1] == 1 and r.net.iloc[1] == pytest.approx(0.002)


def test_spot_names_are_matched_to_thousand_unit_contracts():
    idx = pd.date_range("2022-01-01", periods=1, freq="D")
    spot = {"close": pd.DataFrame({"SHIBUSDT": [0.01], "BTCUSDT": [5.0]}, idx)}
    got = fc.align_spot(spot, ["1000SHIBUSDT", "BTCUSDT", "NOSPOTUSDT"])["close"].iloc[0]
    assert got["1000SHIBUSDT"] == pytest.approx(10) and got["BTCUSDT"] == 5 and np.isnan(got["NOSPOTUSDT"])
