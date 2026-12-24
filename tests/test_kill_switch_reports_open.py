"""The kill switch must not report a position as closed when its close failed.

Bug: kill_switch() counted every position it tried, so the panel showed
"2 POSITIONS CLOSED" while one was still open on the exchange.
"""
from unittest.mock import AsyncMock, MagicMock

import pytest

import backend.api as api
from tests.test_single_target_partial_fill import FakeExchange, make


def manager(**ex_state):
    ex = FakeExchange(5.0, live=("SL-1", "TP-1", "TP2-1"))
    for name, value in ex_state.items():
        setattr(ex, name, value)
    return (ex, *make(ex, tp2=120.0, tp2_order_id="TP2-1"))


@pytest.mark.parametrize("ex_state", [{"reject_market": True}, {"market_fill": 0.6}],
                         ids=["rejected", "partly_filled"])
def test_failed_close_is_not_counted(ex_state):
    ex, om, pos, _ = manager(**ex_state)
    assert om.kill_switch() == 0
    assert om.positions == [pos] and "SL-1" in ex.orders


def test_completed_close_is_counted():
    _, om, _, _ = manager()
    assert om.kill_switch() == 1
    assert om.positions == []


@pytest.mark.asyncio
@pytest.mark.parametrize("ex_state,closed,still_open", [
    ({}, 1, []),
    ({"reject_market": True}, 0, ["ETH/USDT LONG"]),
])
async def test_endpoint_names_the_positions_still_open(
        monkeypatch, ex_state, closed, still_open):
    _, om, _, _ = manager(**ex_state)
    runner = MagicMock(order_mgr=om)
    db = MagicMock(upsert_breaker_state=AsyncMock(), log_audit=AsyncMock())
    monkeypatch.setattr(api, "runner", runner)
    monkeypatch.setattr(api, "db", db)

    res = await api.kill_switch()

    assert (res["closed"], res["still_open"]) == (closed, still_open)
    assert db.log_audit.await_args.args[1]["still_open"] == still_open
    runner.orch.breaker._halt.assert_called_once()   # HALT either way
