"""Six classic strategies + two syntheses (pre-registered spec
docs/research/2026-12-25-six-classic-strategies-spec.md)."""
import numpy as np
import pandas as pd
import pytest

from tools import six_strategy_study as ss

H = 3_600_000
BASE = [100, 100.1, 99.9] * 3 + [100]


# ---- S3 trend following ----------------------------------------------------------

def test_trend_is_the_sign_of_fast_minus_slow_ema_after_warm_up():
    c = np.concatenate([np.linspace(100, 200, 300), np.linspace(200, 50, 300)])
    p = ss.trend_pos(c, fast=5, slow=20)
    assert (p[:20] == 0).all()
    assert p[250] == 1 and p[-1] == -1


# ---- S2 mean reversion -----------------------------------------------------------

def _mr(c, **kw):
    return ss.meanrev_pos(np.array(c, dtype=float), n=10, **kw)


def test_meanrev_enters_against_a_two_sigma_move_and_exits_at_the_mean():
    p = _mr(BASE + [97.0, 98.5, 99.6, 99.6, 99.6])
    assert p[9] == 0 and p[10] == 1 and p[11] == 1
    assert p[12] == 0 and p[-1] == 0        # z back at/above zero


def test_meanrev_short_side_stop_and_time_exit():
    assert _mr(BASE + [103.0])[10] == -1
    # a loss of 3 entry sigmas closes the trade; the exit bar does not re-enter
    assert _mr(BASE + [103.0, 110.0])[11] == 0
    p = _mr(BASE + [97.0, 96.9, 96.8, 96.7, 96.6], max_bars=3, stop_sigma=50.0)
    assert list(p[10:14]) == [1, 1, 1, 0]


# ---- S5 breakout -----------------------------------------------------------------

def test_breakout_enters_on_a_new_close_extreme_and_exits_on_the_shorter_channel():
    c = np.array([10, 10, 10, 10, 11, 12, 13, 12.5, 11.5, 11.4, 9.0], dtype=float)
    p = ss.breakout_pos(c, n=4, m=2)
    assert list(p[:4]) == [0, 0, 0, 0]
    assert p[4] == 1 and p[7] == 1
    assert p[8] == 0                        # 11.5 < min(13, 12.5)
    assert p[10] == -1


# ---- S1 cross-sectional momentum -------------------------------------------------

def test_momentum_ranks_at_the_daily_close_and_holds_until_the_next():
    t = 80
    close_ms = (np.arange(t) + 1) * H                    # bar i closes at (i + 1) h
    c = np.ones((t, 4)) * 100.0
    c[:, 0] += np.arange(t) * 1.0                        # strongest
    c[:, 1] += np.arange(t) * 0.1
    c[:, 3] -= np.arange(t) * 0.5                        # weakest
    w = ss.momentum_weights(c, close_ms, k=10, top=1)
    assert (w[:23] == 0).all()                           # first 00:00 close is bar 23
    assert list(w[23]) == [0.5, 0, 0, -0.5]
    assert (w[24:47] == w[23]).all()


# ---- S4 pairs --------------------------------------------------------------------

def _pair(bump_from, bump_to, bump, n=400):
    i = np.arange(n)
    lb = np.log(100) + 0.2 * np.sin(i / 17)
    la = 0.5 + lb + 0.001 * (-1.0) ** i                  # |z| of the wiggle is 1
    la[bump_from:bump_to] += bump
    return la, lb


def _runs(w):
    """Lengths of the consecutive non-zero stretches."""
    on = np.concatenate([[0], (w != 0).astype(int), [0]])
    d = np.diff(on)
    return (np.flatnonzero(d == -1) - np.flatnonzero(d == 1)).tolist()


def test_pair_trades_against_a_rich_spread_and_closes_when_it_reverts():
    la, lb = _pair(300, 310, 0.0015)                     # A rich vs B
    wa, wb = ss.pair_weights(la, lb, win=100)
    assert (wa[:300] == 0).all()                         # warm-up, then |z| = 1
    assert wa[300] < 0 < wb[300]                         # short A, long B
    assert abs(wa[300]) + abs(wb[300]) == pytest.approx(1.0)
    assert (wa[301:330] == 0).any()


def test_pair_skips_extreme_z_and_times_out():
    la, lb = _pair(300, 400, 0.5)
    assert ss.pair_weights(la, lb, win=100)[0][300] == 0   # |z| >= 4: no entry
    la, lb = _pair(300, 400, 0.01)
    lb[300:] -= 0.01                                     # a lasting 2 % dislocation
    wa, _ = ss.pair_weights(la, lb, win=100, z_stop=1e9, max_bars=5)
    runs = _runs(wa)
    assert runs and max(runs) == 5


# ---- S6 grid martingale ----------------------------------------------------------

def test_martingale_doubles_down_and_exits_above_break_even():
    c = np.array([100, 98, 96, 98, 98], dtype=float)
    p, cycles = ss.martingale_pos(c, step=0.015, mult=2, levels=5, tp=0.005)
    assert p[0] == pytest.approx(1 / 31)
    assert p[1] == pytest.approx(3 / 31)                 # 98 <= 100 * 0.985
    assert p[2] == pytest.approx(7 / 31)                 # 96 <= 98 * 0.985
    assert p[3] == 0                                     # 98 >= BE 97.14 * 1.005
    assert p[4] == pytest.approx(1 / 31)                 # re-opens the bar after the exit
    assert cycles == [{"levels": 3, "stopped": False,
                       "ret": pytest.approx((7 * 98 - 680) / 3100)}]


def test_martingale_stops_out_after_the_last_level():
    c = np.array([100, 98, 96, 94, 92, 90, 90], dtype=float)
    p, cycles = ss.martingale_pos(c)
    assert p[4] == pytest.approx(1.0)                    # all 31 lots on
    assert p[5] == 0
    assert cycles == [{"levels": 5, "stopped": True,
                       "ret": pytest.approx((31 * 90 - 2904) / 3100)}]


# ---- K2 regime switch ------------------------------------------------------------

def test_efficiency_ratio_and_regime_switch():
    assert ss.efficiency_ratio(np.linspace(100, 110, 30), 10)[-1] == pytest.approx(1.0)
    assert ss.efficiency_ratio(100 + np.tile([0.0, 1.0], 15), 10)[-1] == pytest.approx(0.0)
    er = np.array([np.nan, 0.5, 0.1, 0.3])
    got = ss.regime_pos(er, np.array([1, 1, 1, -1]), np.array([-1, -1, -1, 1]))
    assert list(got) == [0, 1, -1, -1]


# ---- pnl and costs (§1) ----------------------------------------------------------

def test_book_pnl_charges_turnover_and_funding_at_the_stamps():
    c = np.array([[100.0], [110.0], [110.0], [99.0]])
    pos = np.array([[1.0], [1.0], [0.0], [0.0]])
    close_ms = np.array([7 * H, 8 * H, 9 * H, 10 * H])    # bar 1 closes on a funding stamp
    gross, net, turn = ss.book_pnl(pos, c, close_ms, side_cost=0.001, funding=0.0001)
    assert list(gross) == pytest.approx([0, 0.10, 0, 0])
    assert list(turn) == [1, 0, 1, 0]
    assert list(net) == pytest.approx([-0.001, 0.10 - 0.0001, -0.001, 0])


def test_entries_count_openings_and_flips_from_a_start_row():
    pos = np.array([[0, 0], [1, 0], [1, -1], [-1, -1], [0, 0], [0.5, 0]], dtype=float)
    assert ss.count_entries(pos) == 4
    assert ss.count_entries(pos, first=3) == 2


# ---- statistics and gate (§3) ----------------------------------------------------

def _daily(vals):
    return pd.Series(vals, index=pd.date_range("2022-01-01", periods=len(vals), freq="D"))


def test_metrics_and_gate_pass_on_a_steady_winner():
    d = _daily(0.001 + np.random.default_rng(3).normal(0, 0.004, 720))
    m = ss.metrics(d, d + 0.0002, entries=500, turnover=1000.0)
    assert m["net_total"] == pytest.approx(float(d.sum()))
    assert m["sharpe"] > 1 and m["entries"] == 500 and m["max_drawdown"] <= 0
    g = ss.pregate(m)
    assert g["verdict"] == "PASS" and len(g["criteria"]) == 5


def test_gate_fails_on_one_bad_half_and_on_few_entries():
    d = _daily([0.002] * 360 + [-0.0005] * 360)
    g = ss.pregate(ss.metrics(d, d, entries=500, turnover=1.0))
    assert not g["criteria"]["net_total_and_halves"]["passed"] and g["verdict"] == "FAIL"
    ok = _daily(0.001 + np.random.default_rng(3).normal(0, 0.004, 720))
    g2 = ss.pregate(ss.metrics(ok, ok, entries=99, turnover=1.0))
    assert [k for k, c in g2["criteria"].items() if not c["passed"]] == ["entries"]


# ---- end to end ------------------------------------------------------------------

def test_run_study_returns_all_eight_variants_inside_the_window():
    rng = np.random.default_rng(7)
    idx = pd.date_range("2021-11-01", periods=24 * 150, freq="h")
    closes = pd.DataFrame({f"{s}/USDT": 100 * np.exp(np.cumsum(rng.normal(0, 0.004, len(idx))))
                           for s in "ABCDEFG"}, index=idx)
    rep = ss.run_study(closes, ss.parse_ms("2022-01-01"), ss.parse_ms("2022-03-01"),
                       ss.Costs(0.0012, 0.0001), pair_win=240)
    assert list(rep["variants"]) == ["S1", "S2", "S3", "S4", "S5", "S6", "K1", "K2"]
    for v in rep["variants"].values():
        assert v["metrics"]["days"] == 59
        assert v["metrics"]["net_total"] <= v["metrics"]["gross_total"]
    assert rep["variants"]["S6"]["live_candidate"] is False
    assert "cycles" in rep["variants"]["S6"]
    assert set(rep["correlation"]) == set(rep["variants"])
    assert len(rep["variants"]["S4"]["per_book_net"]) == 21
