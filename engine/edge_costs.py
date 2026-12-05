# engine/edge_costs.py
"""Cost netting for shadow edge in R-units: the canonical cost model.

bt-09 (audit 2026-12-05 M6 / C12): this module used to hold its own
``net_r`` (2 x taker on the entry, a flat 0.05 R slippage, a signed real-funding
sum), a fourth cost model that read the forward shadow ~0.15-0.2 R/trade better
than the offline backtest on the same trades. It now re-exports the one
canonical model (``backtest/costs.py``, parameters from the config
``backtest:`` block) so the forward and offline legs of the ADR-0011 gate are
netted identically. Measurement only: no order path imports this module.
"""
from backtest.costs import CostModel, cost_model_from_config, trade_net_r

__all__ = ["CostModel", "cost_model_from_config", "trade_net_r"]
