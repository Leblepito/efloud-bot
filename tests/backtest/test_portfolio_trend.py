import numpy as np
import pandas as pd
import pytest

from backtest import portfolio_trend as pt


def _panel(days=500, n=35, drift=0.0, seed=1, start="2022-01-01"):
    idx = pd.date_range(start, periods=days, freq="D")
    cols = [f"S{i:02d}" for i in range(n)]
    r = np.random.default_rng(seed).normal(0, 0.04, (days, n)) + drift * np.where(np.arange(n) % 2, 1, -1)
    close = pd.DataFrame(100 * np.exp(np.cumsum(r, axis=0)), idx, cols)
    open_ = close.shift(1).fillna(100.0)
    vol = pd.DataFrame(np.tile(np.arange(n, 0, -1) * 1e6, (days, 1)), idx, cols)
    return open_, close, vol, pd.DataFrame(0.0, idx, cols)


def test_future_prices_do_not_change_past_returns():
    o, c, v, f = _panel()
    cut = 400
    o2, c2, v2 = o.copy(), c.copy(), v.copy()
    o2.iloc[cut:] *= 3; c2.iloc[cut:] *= 5; v2.iloc[cut:] = v2.iloc[cut:, ::-1].to_numpy()
    a, b = pt.simulate(o, c, v, f), pt.simulate(o2, c2, v2, f)
    pd.testing.assert_series_equal(a.net.iloc[:cut], b.net.iloc[:cut])
    assert (a.net.iloc[:cut] != 0).any()


def test_universe_is_top_30_by_past_volume_and_needs_history():
    _, c, v, _ = _panel()
    c.iloc[:300, 0] = np.nan                      # most liquid symbol lists late
    u = pt.universe(c, v)
    assert not u.iloc[350, 0] and u.iloc[-1, 0]
    assert u.iloc[-1].sum() == 30 and not u.iloc[-1, 30:].any()


def test_membership_changes_only_on_the_first_of_a_month():
    _, c, v, _ = _panel()
    v.iloc[250:] = v.iloc[250:, ::-1].to_numpy()
    u = pt.universe(c, v)
    changed = u.index[(u != u.shift(1)).any(axis=1)][1:]
    assert len(changed) and (changed.day == 1).all()


def test_fewer_than_20_symbols_stays_in_cash():
    o, c, v, f = _panel(n=19)
    assert (pt.simulate(o, c, v, f).net == 0).all()


def test_gross_exposure_is_capped_and_risk_is_near_target():
    r = pt.simulate(*_panel(days=900))
    assert r.weights.abs().sum(axis=1).max() <= pt.MAX_GROSS + 1e-9
    live = r.net[r.weights.abs().sum(axis=1) > 0]
    assert 0.12 < live.std() * np.sqrt(365) < 0.30


def test_trending_market_earns_and_noise_pays_costs():
    assert pt.sharpe(pt.simulate(*_panel(drift=0.01)).net) > 2
    o, c, v, f = _panel(days=900)
    assert pt.simulate(o, c, v, f).net.sum() < pt.simulate(o, c, v, f, cost_per_leg=0.0).net.sum()


def test_long_pays_positive_funding_and_short_receives_it():
    o, c, v, f = _panel(drift=0.01)
    base, paid = pt.simulate(o, c, v, f), pt.simulate(o, c, v, f + 0.0003)
    diff = paid.by_symbol - base.by_symbol
    pd.testing.assert_frame_equal(diff, -base.weights * 0.0003, check_exact=False, atol=1e-12)


def test_unknown_funding_is_a_cost_for_longs_and_shorts():
    o, c, v, f = _panel(drift=0.01)
    base, unknown = pt.simulate(o, c, v, f), pt.simulate(o, c, v, f * np.nan)
    diff = unknown.by_symbol - base.by_symbol
    pd.testing.assert_frame_equal(diff, -base.weights.abs() * 0.0003, check_exact=False, atol=1e-12)


def test_symbol_that_stops_trading_is_closed_with_cost_and_never_nan():
    o, c, v, f = _panel(drift=0.01)
    for x in (o, c, v):
        x.iloc[400:, 1] = np.nan
    r = pt.simulate(o, c, v, f)
    assert r.net.notna().all() and (r.weights.iloc[400:, 1] == 0).all()
    exit_cost = r.by_symbol.iloc[400, 1]
    assert exit_cost == pytest.approx(-abs(r.weights.iloc[399, 1]) * pt.COST_PER_LEG, rel=0.2)


def test_holding_a_constant_weight_costs_money_when_prices_move():
    r = pt.simulate(*_panel(drift=0.01))
    free = pt.simulate(*_panel(drift=0.01), cost_per_leg=0.0)
    midweek = (r.weights.index.dayofweek == 3) & (r.weights.abs().sum(axis=1) > 0)
    assert ((free.net - r.net)[midweek] > 0).all()


def test_split_by_symbol_adds_up():
    r = pt.simulate(*_panel())
    pd.testing.assert_series_equal(r.by_symbol.sum(axis=1), r.net)


def test_bootstrap_bound_has_the_stated_error_rate():
    rng = np.random.default_rng(0)
    hits = sum(pt.block_bootstrap_lb(pd.Series(rng.normal(0, 0.01, 1620)), samples=1000, seed=i) > 0
               for i in range(400))
    assert 0.02 <= hits / 400 <= 0.09
