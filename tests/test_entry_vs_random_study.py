"""tools/entry_vs_random_study.py: exit rules, and the control on data with a known answer."""
import numpy as np
import pandas as pd
import pytest

from tools.entry_vs_random_study import add_control, add_forward, simulate


def bars(*rows):
    """Bar 0 closes at 100; the trade opens at bar 1."""
    return tuple(np.array(x, float) for x in zip((100, 100, 100, 100), *rows))


@pytest.mark.parametrize("rows, tp2, kind, r", [
    ([(100, 103, 98, 100)], .04, "SL", -1.0),                                  # both touched: SL first
    ([(97, 97, 96, 97)], .04, "SL", -3.0),                                     # gap through the stop
    ([(100, 102.5, 99.5, 101), (101, 101, 99, 100)], .04, "BE", 1.0),          # TP1 half, rest at break-even
    ([(100, 102.5, 99.5, 101), (101, 104.5, 100.5, 104)], .04, "TP2", 3.0),
    ([(100, 102.5, 99.5, 101)], 0, "TP1", 2.0),                                # single target
])
def test_long_exits(rows, tp2, kind, r):
    k, got = simulate(bars(*rows), 1, True, .01, .02, tp2)
    assert (k, round(got, 6)) == (kind, r)


def test_short_mirrors_long():
    k, r = simulate(bars((100, 100.5, 97.5, 98)), 1, False, .01, .02, 0)
    assert k == "TP1" and r == pytest.approx(2.0)


def _prices(seed=3, n=6000):
    c = 100 * np.exp(np.cumsum(np.random.default_rng(seed).normal(0, .002, n)))
    o = np.r_[100, c[:-1]]
    return {"X": (None, (o, np.maximum(o, c), np.minimum(o, c), c))}


def _trades(entries, prices):
    d = pd.DataFrame(dict(s="X", i=entries, long=True, d_sl=.01, d1=.02, d2=.0))
    return d.assign(gross=[simulate(prices["X"][1], i, True, .01, .02, 0)[1] for i in entries])


def test_control_finds_a_planted_edge_and_no_edge_in_random_entries():
    p = _prices()
    c = p["X"][1][3]
    candidates = np.arange(1000, 5000)
    ahead = c[candidates - 1 + 16] / c[candidates - 1] - 1
    good = _trades(candidates[np.argsort(ahead)[-200:]], p)          # chosen with hindsight
    rand = _trades(np.random.default_rng(5).choice(candidates, 400, replace=False), p)
    good, rand = (add_forward(add_control(d, p, k=30), p, k=30) for d in (good, rand))
    assert good.excess.mean() > .5 and good.fwd_4h.mean() > .5
    assert abs(rand.excess.mean()) < .2 and abs(rand.fwd_4h.mean()) < .15
