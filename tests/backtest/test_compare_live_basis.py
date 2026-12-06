"""bt-09 (audit 2026-12-05 M9, F7): compare_live compares PnL on one basis.

``reconcile`` drifted the backtest's NET ``pnl`` (commission + funding netted
by run_backtest) against whatever the live row carried: the exchange-truth
NET ``pnl_usdt`` (``pnl_source == "exchange"``) or the GROSS local estimate
(``"estimated"``, or a Supabase row with no source). Every pair is now compared
like for like and labelled with its basis.
"""
import pytest

from backtest.compare_live import reconcile

BT = {"symbol": "BTC/USDT", "direction": "LONG", "pnl": 8.0, "commission": 1.5,
      "funding": 0.5, "opened_at": "2026-11-07T12:00:00",
      "sim_opened_at": "2026-10-01T10:00:00+00:00"}


def _live(pnl, **kw):
    return {"symbol": "BTC/USDT", "direction": "LONG",
            "opened_at": "2026-10-01T10:05:00+00:00", "pnl_usdt": pnl, **kw}


def test_gross_live_is_compared_with_the_gross_backtest():
    out = reconcile([_live(10.0)], [BT], live_pnl_basis="gross")
    [d] = out["per_trade_drift"]
    assert d["basis"] == "gross"
    assert d["backtest_pnl"] == pytest.approx(10.0)    # 8 net + 1.5 fee + 0.5 funding
    assert d["drift_usdt"] == pytest.approx(0.0)
    assert out["pnl_basis"] == {"gross": 1}


def test_net_live_is_compared_with_the_net_backtest():
    out = reconcile([_live(8.0)], [BT], live_pnl_basis="net")
    [d] = out["per_trade_drift"]
    assert d["basis"] == "net" and d["drift_usdt"] == pytest.approx(0.0)


def test_row_pnl_source_sets_its_basis():
    """The journal tags exchange-truth NET vs the gross estimate per trade."""
    out = reconcile([_live(8.0, pnl_source="exchange")], [BT], live_pnl_basis="gross")
    [d] = out["per_trade_drift"]
    assert d["basis"] == "net" and d["drift_usdt"] == pytest.approx(0.0)
    out = reconcile([_live(10.0, pnl_source="estimated")], [BT], live_pnl_basis="net")
    [d] = out["per_trade_drift"]
    assert d["basis"] == "gross" and d["drift_usdt"] == pytest.approx(0.0)


def test_basis_must_be_declared():
    """Fail-closed: no silent default basis."""
    with pytest.raises(TypeError):
        reconcile([_live(10.0)], [BT])
    with pytest.raises(ValueError):
        reconcile([_live(10.0)], [BT], live_pnl_basis="mixed")
