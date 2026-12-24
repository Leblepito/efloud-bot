"""Two-target market closes: an accepted order is not a completed close.

Bug: for a numeric tp2, _fallback_close treated any accepted market order as a
full close. After a partial fill it cancelled SL/TP and dropped tracking, so the
rest stayed open with no stop and nobody watching it, and the breaker counted a
full close. Same confirmation as tp2=None (test_single_target_partial_fill.py).
"""
import pytest

from tests.test_single_target_partial_fill import FakeExchange, make


def two_target(contracts, *, live=("SL-1", "TP-1", "TP2-1"), **kw):
    ex = FakeExchange(contracts, live=live)
    return (ex, *make(ex, tp2=120.0, tp2_order_id="TP2-1", **kw))


@pytest.mark.parametrize("report_filled", [True, False])
@pytest.mark.parametrize("contracts,tp1_hit", [(5.0, False), (2.5, True)])
def test_partial_fill_keeps_protection_and_retry_closes_the_rest(
        contracts, tp1_hit, report_filled):
    ex, om, pos, events = two_target(contracts, tp1_hit=tp1_hit)
    ex.market_fill, ex.report_filled = 0.6, report_filled

    assert om._fallback_close(pos, 95.0, "SL_POLL") is False
    left = ex.contracts
    assert left == contracts * 0.4
    assert om.positions == [pos] and ex.cancelled == []
    assert "position_closed" not in events

    ex.market_fill = 1.0
    assert om._fallback_close(pos, 95.0, "SL_POLL") is True
    assert ex.market == [contracts, left]     # the retry sends what is left
    assert ex.contracts == 0.0 and om.positions == []
    assert events.count("position_closed") == 1


def test_unconfirmed_close_keeps_protection():
    """No fill amount in the response and no position read: assume still open."""
    ex, om, pos, _ = two_target(5.0)
    ex.report_filled, ex.positions_fail = False, True
    assert om._fallback_close(pos, 95.0, "SL_POLL") is False
    assert om.positions == [pos] and ex.cancelled == []


@pytest.mark.parametrize("tp1_hit,amount", [(False, 5.0), (True, 2.5)])
def test_failed_position_read_sends_the_expected_size(tp1_hit, amount):
    ex, om, pos, _ = two_target(amount, tp1_hit=tp1_hit)
    ex.positions_fail = True
    assert om._fallback_close(pos, 95.0, "SL_POLL") is True
    assert ex.market == [amount]


@pytest.mark.parametrize("report_filled", [True, False])
@pytest.mark.parametrize("tp1_hit,amount", [(False, 5.0), (True, 2.5)])
def test_contracts_added_outside_the_bot_are_left_alone(tp1_hit, amount, report_filled):
    ex, om, pos, _ = two_target(8.0, tp1_hit=tp1_hit)
    ex.report_filled = report_filled
    assert om._fallback_close(pos, 95.0, "SL_POLL") is True
    assert ex.market == [amount] and om.positions == []


@pytest.mark.parametrize("contracts,live,reason", [
    pytest.param(5.0, ("TP-1", "TP2-1"), "SL_REPAIR_UNREACHABLE", id="sl_repair"),
    pytest.param(2.5, ("SL-1", "TP2-1"), "SL_REPAIR_UNREACHABLE", id="break_even"),
])
def test_reconcile_reports_the_close_only_when_nothing_is_left(contracts, live, reason):
    ex, om, pos, events = two_target(contracts, live=live)
    ex.unreachable = {"STOP_MARKET"}
    ex.market_fill = 0.6

    assert om.reconcile() == []
    assert ex.contracts > 0 and om.positions == [pos]
    assert "position_closed" not in events

    ex.market_fill = 1.0
    assert om.reconcile() == [pos]
    assert ex.contracts == 0.0 and om.positions == []
    assert pos.exit_reason == reason
    assert events.count("position_closed") == 1
