# backend/tests/test_edge_costs.py
"""bt-09 (audit 2026-12-05 M6 / C12): engine.edge_costs is the canonical model.

The old ``net_r`` (2 x taker on the entry, flat 0.05 R slippage, SIGNED real
funding) was a fourth cost model; its pins are replaced by the canonical
semantics: per-leg bp slippage, commission on entry + exit notional, funding a
symmetric per-stamp cost. Backtest parity: tests/backtest/test_canonical_cost.py.
"""
import pandas as pd
import pytest

from backtest.slippage import SlippageConfig
from engine.edge_costs import CostModel, trade_net_r

T0 = pd.Timestamp("2026-01-01 01:00")
NO_SLIP = SlippageConfig(0.0, 0.0, 0.0)


def test_commission_on_entry_plus_exit_notional_in_r_units():
    cost = CostModel(commission_pct=0.04, funding_pct_per_8h=0.0, slippage=NO_SLIP)
    out = trade_net_r("LONG", 100.0, 98.0, [(102.0, 1.0, "TP", T0)], T0, cost)
    assert out == pytest.approx(1.0 - 0.0004 * (100.0 + 102.0) / 2.0)


def test_funding_is_a_symmetric_cost_per_stamp():
    cost = CostModel(commission_pct=0.0, funding_pct_per_8h=0.01, slippage=NO_SLIP)
    t1 = pd.Timestamp("2026-01-01 09:00")        # crosses the 08:00 stamp only
    long_ = trade_net_r("LONG", 100.0, 98.0, [(102.0, 1.0, "TP", t1)], T0, cost)
    short = trade_net_r("SHORT", 100.0, 102.0, [(98.0, 1.0, "TP", t1)], T0, cost)
    assert long_ == pytest.approx(1.0 - 0.0001 * 100.0 / 2.0)
    assert short == pytest.approx(long_)


def test_slippage_per_leg_widens_the_risk_and_cuts_the_exit():
    cost = CostModel(0.0, 0.0, SlippageConfig(entry_slip_pct=0.1, sl_slip_pct=0.1,
                                              exit_slip_pct=0.1))
    fill = 100.0 * 1.001
    out = trade_net_r("LONG", 100.0, 98.0, [(98.0, 1.0, "SL", T0)], T0, cost)
    assert out == pytest.approx((98.0 * 0.999 - fill) / (fill - 98.0))
    assert out < -1.0
