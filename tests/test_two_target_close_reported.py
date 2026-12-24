"""Two-target (numeric tp2) market closes must be in reconcile()'s return value.

Bug: the caller closes the logical position and feeds the breaker only from the
list reconcile() returns. Two closes made inside reconcile were missing from it:
SL_REPAIR_UNREACHABLE (-2021 on the SL repair) and SL_BE_UNREACHABLE (-2021 on
the break-even move). The logical position stayed open and the breaker did not
count the close.
"""
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.bot_runner import BotRunner
from engine.lifecycle import PositionLifecycle
from engine.safe_orchestrator import SafeOrchestrator
from engine.safety import CircuitBreaker
from main import _cli_reconcile_sync
from tests.test_single_target_partial_fill import SYM, FakeExchange, make


def sl_repair_case():
    """Full size open, SL gone, price already beyond it."""
    ex = FakeExchange(5.0, live=("TP-1", "TP2-1"))
    ex.unreachable = {"STOP_MARKET"}
    return (ex, *make(ex, tp2=120.0, tp2_order_id="TP2-1"))


def break_even_case():
    """TP1 filled (half left), price already back below the entry."""
    ex = FakeExchange(2.5, live=("SL-1", "TP2-1"))
    ex.unreachable = {"STOP_MARKET"}
    return (ex, *make(ex, tp2=120.0, tp2_order_id="TP2-1"))


CASES = [
    pytest.param(sl_repair_case, "SL_REPAIR_UNREACHABLE", 5.0, id="sl_repair"),
    pytest.param(break_even_case, "SL_BE_UNREACHABLE", 2.5, id="break_even"),
]


@pytest.mark.parametrize("case,reason,amount", CASES)
def test_close_is_returned_exactly_once(case, reason, amount):
    ex, om, pos, events = case()

    assert om.reconcile() == [pos]
    assert pos.exit_reason == reason
    assert ex.market == [amount] and om.positions == []

    assert om.reconcile() == []
    assert events.count("position_closed") == 1


@pytest.mark.parametrize("case,reason,amount", CASES)
def test_failed_close_is_not_returned_until_it_succeeds(case, reason, amount):
    ex, om, pos, events = case()
    ex.reject_market = True

    assert om.reconcile() == []
    assert om.positions == [pos] and "position_closed" not in events

    ex.reject_market = False
    assert om.reconcile() == [pos]
    assert ex.market == [amount] and om.reconcile() == []


def test_break_even_close_that_fails_then_succeeds_in_repair_is_returned_once():
    """The SL repair of the same cycle retries a failed break-even close."""
    ex, om, pos, events = break_even_case()
    create_order, rejected = ex.create_order, []

    def reject_first_market(sym, type_, *args, **kw):
        if type_ == "market" and not rejected:
            rejected.append(type_)
            raise Exception("binance down")
        return create_order(sym, type_, *args, **kw)

    ex.create_order = reject_first_market

    assert om.reconcile() == [pos]
    assert rejected and pos.exit_reason == "SL_REPAIR_UNREACHABLE"
    assert events.count("position_closed") == 1


def _daemon_cycle(orch, om):
    runner = BotRunner()
    runner.orch = orch
    for pos in om.reconcile():
        runner._sync_reconciled_close_to_logical(pos)


def _cli_cycle(orch, om):
    _cli_reconcile_sync(orch, om, {"operation": {"dry_run": False}},
                        logging.getLogger("test.cli"))


@pytest.mark.parametrize("cycle", [_daemon_cycle, _cli_cycle])
@pytest.mark.parametrize("case,reason,amount", CASES)
def test_breaker_counts_the_close_once(cycle, case, reason, amount):
    """Real lifecycle + breaker, over two cycles including the STEP5 report."""
    _, om, pos, _ = case()
    om.client.fetch_realized_pnl.return_value = {"ok": True, "net": -7.0}
    lifecycle = PositionLifecycle()
    logical = lifecycle.open_position(SYM, "LONG", 100.0, 5.0, 95.0, 110.0, 120.0)
    breaker = CircuitBreaker(starting_balance=1000.0)
    orch = SimpleNamespace(lifecycle=lifecycle, breaker=breaker,
                           _journal_record_exit=MagicMock())

    for _ in range(2):
        cycle(orch, om)
        SafeOrchestrator._report_closed_to_breaker(orch, [])

    assert not logical.is_open
    assert [t["pnl"] for t in breaker.trades_today] == [-7.0]
    assert breaker.consecutive_losses == 1


def test_break_even_close_announces_tp1_before_the_close():
    _, om, _, events = break_even_case()
    om.reconcile()
    assert events == ["tp1_hit", "position_closed"]


def test_break_even_close_order_is_sent_before_any_event():
    """Event callbacks post to Telegram synchronously: with no SL on the
    exchange, the market close must not wait for them."""
    ex, om, _, _ = break_even_case()
    closed_when_announced = []
    om.on_position_change = lambda _e, _p: closed_when_announced.append(ex.contracts == 0.0)
    om.reconcile()
    assert closed_when_announced == [True, True]


def test_failed_break_even_close_still_announces_tp1_once():
    ex, om, _, events = break_even_case()
    ex.reject_market = True
    om.reconcile()
    assert events == ["tp1_hit"]
    ex.reject_market = False
    om.reconcile()
    assert events == ["tp1_hit", "position_closed"]
