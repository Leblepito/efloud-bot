"""Single-target (tp2=None) positions while the exchange still shows contracts.

Bug: reconcile read "TP1 id missing + contracts <= 70% of size" as TP1 filled.
For tp2=None that path assumes a full close and cancelled the stop, so a partly
filled TP left the remainder bare. Follow-on: with tp1_hit set, a -2021 on the
SL repair closed size/2 instead of the real remainder and dropped tracking.

The fake exchange keeps contracts and open orders, so the assertions are about
what is left on the exchange, not about which helper was called.

Follow-up (sections marked "remainder"): live SL/TP quantities follow the real
remainder, retries never touch contracts the bot does not own, and the fallback
PnL counts what already filled at the TP.
"""
import asyncio
import json
import logging
import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import ccxt
import pytest

from exchange import OrderManager, Position

SYM, CCXT = "ETH/USDT", "ETH/USDT:USDT"
UNREACHABLE = Exception('binance {"code":-2021,"msg":"Order would immediately trigger."}')


class FakeExchange:
    def __init__(self, contracts, side="long", live=("SL-1",)):
        self.contracts = contracts
        self.side = side
        self.orders = {oid: None for oid in live}   # id -> (type, amount, stopPrice)
        self.cancelled = []
        self.market = []
        self.events = []                            # ("place"|"cancel", id) in order
        self.unreachable = set()                    # order types that get -2021
        self.rejected = set()                       # order types that get -2022
        self.cancel_fail = set()                    # ids whose cancel times out
        self.step = None                            # truncating lot step
        self.show_qty = True                        # algo list carries `quantity`
        self.lost_response = False                  # market fills, response is lost
        self.lost_request = False                   # market never arrives
        self.lost_resize_response = False           # resized SL lands, response is lost
        self.lookup_fails = False                   # fetch_order times out
        self.by_client_id = {}                      # market orders: client id -> filled
        self.algo_client_id = {}                    # algo id -> clientAlgoId
        self.reject_market = False
        self.positions_fail = False
        self.market_fill = 1.0                      # filled share of market orders
        self.report_filled = True                   # False: ACK-style response
        self._n = 0

    # reads
    def fetch_positions(self, _symbols=None):
        if self.positions_fail:
            raise TimeoutError("timed out")
        return [{"symbol": CCXT, "side": self.side, "contracts": self.contracts}]

    def fetch_open_orders(self, *_a):
        return []

    def fapiPrivateGetOpenAlgoOrders(self, _p):
        rows = []
        for oid, order in self.orders.items():
            row = {"algoId": oid, "symbol": "ETHUSDT",
                   "clientAlgoId": self.algo_client_id.get(oid, "x-" + oid)}
            if self.show_qty:
                row["quantity"] = str(order[1] if order else 5.0)
            rows.append(row)
        return rows

    def fetch_order(self, _id, _sym, params=None):
        if self.lookup_fails:
            raise ccxt.RequestTimeout("timed out")
        filled = self.by_client_id.get(params["origClientOrderId"])
        if filled is None:
            raise ccxt.OrderNotFound('binance {"code":-2013,"msg":"Order does not exist."}')
        return {"id": "MKT", "status": "closed", "filled": filled}

    def amount_to_precision(self, _s, amount):
        if self.step is None:
            return str(amount)
        # ccxt truncates to the step and raises below one step
        steps = math.floor(amount / self.step + 1e-12)
        if steps == 0:
            raise Exception("amount must be greater than minimum amount precision")
        return str(round(steps * self.step, 8))

    def price_to_precision(self, _s, price):
        return str(price)

    # writes
    def create_order(self, _sym, type_, _side, amount, params=None):
        if type_ == "market":
            if self.reject_market:
                raise Exception('binance {"code":-2022,"msg":"ReduceOnly Order is rejected."}')
            if self.lost_request:
                raise ccxt.RequestTimeout("timed out")
            self.market.append(amount)
            filled = round(amount * self.market_fill, 8)
            self.by_client_id[(params or {}).get("newClientOrderId")] = filled
            self.contracts = round(self.contracts - filled, 8)
            if self.lost_response:
                raise TimeoutError("timed out")
            return {"id": "MKT", "filled": filled if self.report_filled else None}
        if type_ in self.unreachable:
            raise UNREACHABLE
        if type_ in self.rejected:
            raise Exception('binance {"code":-2022,"msg":"ReduceOnly Order is rejected."}')
        self._n += 1
        oid = f"NEW-{self._n}"
        self.orders[oid] = (type_, amount, params["stopPrice"])
        self.algo_client_id[oid] = params.get("clientAlgoId", "x-" + oid)
        self.events.append(("place", oid))
        if self.lost_resize_response and type_ == "STOP_MARKET":
            raise ccxt.RequestTimeout("timed out")
        return {"id": oid}

    def cancel_order(self, oid, _sym):
        if oid in self.cancel_fail:
            raise TimeoutError("timed out")
        self.events.append(("cancel", oid))
        self.cancelled.append(oid)
        self.orders.pop(oid, None)

    def placed(self, type_):
        return [o for o in self.orders.values() if o and o[0] == type_]


def make(ex, *, hedge=False, **kw):
    client = MagicMock()
    client.exchange = ex
    client.to_ccxt_symbol.side_effect = lambda s: f"{s}:USDT"
    client.get_open_positions.side_effect = lambda *_a: [
        p for p in ex.fetch_positions() if p["contracts"] > 0]
    client.get_price.return_value = 105.0
    # No exchange PnL on this market, so the tests can check the estimate itself.
    client.fetch_realized_pnl.return_value = {"ok": False, "unsupported": True}
    events = []
    om = OrderManager(client, dry_run=False, hedge_mode=hedge,
                      on_position_change=lambda e, _p: events.append(e))
    om.enable_pnl_audit = False
    fields = dict(symbol=SYM, direction="LONG", entry=100.0, sl=95.0, tp1=110.0,
                  tp2=None, size=5.0, order_id="E-1", sl_order_id="SL-1",
                  tp1_order_id="TP-1", opened_at="2026-01-01T00:00:00Z")
    fields.update(kw)
    pos = Position(**fields)
    om.positions = [pos]
    return om, pos, events


# ── partial fill ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("hedge", [False, True])
@pytest.mark.parametrize("direction,sl,tp1", [("LONG", 95.0, 110.0), ("SHORT", 105.0, 90.0)])
def test_partial_fill_keeps_a_stop_and_retargets_remainder(hedge, direction, sl, tp1):
    ex = FakeExchange(3.0, side=direction.lower())
    om, pos, events = make(ex, hedge=hedge, direction=direction, sl=sl, tp1=tp1)

    assert om.reconcile() == []

    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 3.0, sl)]
    assert pos.sl_order_id in ex.orders and pos.sl == sl
    assert ex.placed("TAKE_PROFIT_MARKET") == [("TAKE_PROFIT_MARKET", 3.0, tp1)]
    assert pos.tp1_order_id in ex.orders
    assert pos.tp1_hit is False and "tp1_hit" not in events


def test_partial_fill_is_stable_on_next_cycle():
    ex = FakeExchange(3.0)
    om, pos, _ = make(ex)
    om.reconcile()
    orders = dict(ex.orders)
    assert pos.sl_order_id in orders
    om.reconcile()
    assert ex.orders == orders and om.positions == [pos]


def test_small_partial_fill_retargets_actual_remainder():
    """4.0 of 5.0 left is above the 70% line; the new TP must still be 4.0."""
    ex = FakeExchange(4.0)
    om, _, _ = make(ex)
    om.reconcile()
    assert ex.placed("TAKE_PROFIT_MARKET") == [("TAKE_PROFIT_MARKET", 4.0, 110.0)]


def test_hedge_remainder_is_read_from_the_same_side():
    ex = FakeExchange(3.0)
    om, _, _ = make(ex, hedge=True)
    om.client.get_open_positions.side_effect = lambda *_a: [
        {"symbol": CCXT, "side": "short", "contracts": 1.0},
        {"symbol": CCXT, "side": "long", "contracts": 3.0}]
    om.reconcile()
    assert ex.placed("TAKE_PROFIT_MARKET") == [("TAKE_PROFIT_MARKET", 3.0, 110.0)]


def test_position_left_by_the_old_bug_recovers_after_restart():
    """State persisted by the old code: tp1_hit set, both ids stale."""
    ex = FakeExchange(3.0, live=())
    om, pos, _ = make(ex, tp1_hit=True)
    om.reconcile()
    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 3.0, 95.0)]
    assert ex.placed("TAKE_PROFIT_MARKET") == [("TAKE_PROFIT_MARKET", 3.0, 110.0)]
    assert pos.tp1_hit is False


def test_full_fill_still_records_close_and_cancels_sl():
    ex = FakeExchange(0.0)
    om, pos, _ = make(ex)
    assert om.reconcile() == [pos]
    assert pos.exit_price == 110.0
    assert om.positions == [] and "SL-1" in ex.cancelled


# ── -2021 on the SL repair ───────────────────────────────────────────────────

def test_partial_fill_then_sl_repair_2021_leaves_nothing_open():
    """The reported sequence: partial fill, SL gone, next repair gets -2021."""
    ex = FakeExchange(3.0)
    om, pos, _ = make(ex)
    om.reconcile()
    ex.orders.pop(pos.sl_order_id)
    ex.unreachable = {"STOP_MARKET"}
    # returned -> the caller syncs the close to the lifecycle and the breaker
    assert om.reconcile() == [pos]
    assert ex.market == [3.0]
    assert ex.contracts == 0.0 and om.positions == []


def test_fallback_close_uses_full_size_when_positions_read_fails():
    """No remainder known: send the full size, never a guessed half."""
    ex = FakeExchange(5.0)
    om, pos, _ = make(ex, tp1_hit=True)
    ex.positions_fail = True
    assert om._fallback_close(pos, 95.0, "SL_POLL") is True
    assert ex.market == [5.0]


@pytest.mark.parametrize("report_filled", [True, False])
def test_fallback_close_never_exceeds_tracked_size(report_filled):
    """Contracts added outside the bot are not the bot's to close."""
    ex = FakeExchange(8.0)
    ex.report_filled = report_filled
    om, pos, _ = make(ex)
    assert om._fallback_close(pos, 95.0, "SL_POLL") is True
    assert ex.market == [5.0] and om.positions == []


@pytest.mark.parametrize("report_filled", [True, False])
def test_partly_filled_market_close_keeps_sl_and_tracking(report_filled):
    """Accepted is not filled: the rest must stay protected and be retried."""
    ex = FakeExchange(5.0)
    ex.unreachable = {"TAKE_PROFIT_MARKET"}
    ex.market_fill, ex.report_filled = 0.6, report_filled
    om, pos, events = make(ex)
    assert om.reconcile() == []
    assert ex.contracts == 2.0
    assert om.positions == [pos] and pos.sl_order_id in ex.orders
    assert "position_closed" not in events

    ex.market_fill = 1.0
    assert om.reconcile() == [pos]
    assert ex.contracts == 0.0 and om.positions == []


def test_unconfirmed_market_close_keeps_sl_and_tracking():
    """No fill amount in the response and no position read: assume still open."""
    ex = FakeExchange(5.0)
    ex.report_filled = False
    ex.positions_fail = ex.lookup_fails = True
    om, pos, _ = make(ex)
    assert om._fallback_close(pos, 95.0, "SL_POLL") is False
    assert om.positions == [pos] and "SL-1" in ex.orders


# ── single TP vanished with price already past it ────────────────────────────

@pytest.mark.parametrize("tp1_order_id", ["TP-1", "UNREACHABLE"])
def test_tp_unreachable_takes_profit_at_market(tp1_order_id):
    ex = FakeExchange(5.0)
    ex.unreachable = {"TAKE_PROFIT_MARKET"}
    om, pos, _ = make(ex, tp1_order_id=tp1_order_id)
    assert om.reconcile() == [pos]
    assert ex.market == [5.0] and om.positions == []
    assert pos.exit_reason == "TP_REPAIR_UNREACHABLE"
    assert "SL-1" in ex.cancelled


def test_tp_unreachable_failed_close_keeps_sl_and_retries():
    ex = FakeExchange(5.0)
    ex.unreachable = {"TAKE_PROFIT_MARKET"}
    ex.reject_market = True
    om, pos, _ = make(ex)
    assert om.reconcile() == []
    assert om.positions == [pos] and "SL-1" in ex.orders

    ex.unreachable, ex.reject_market = set(), False   # price came back below TP
    om.reconcile()
    assert ex.market == []
    assert ex.placed("TAKE_PROFIT_MARKET") == [("TAKE_PROFIT_MARKET", 5.0, 110.0)]


# ── remainder: live SL/TP follow the open quantity ───────────────────────────

def test_new_sl_is_live_before_the_old_one_is_cancelled():
    ex = FakeExchange(3.0)
    om, pos, _ = make(ex)
    om.reconcile()
    assert ex.events.index(("place", pos.sl_order_id)) < ex.events.index(("cancel", "SL-1"))
    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 3.0, 95.0)]
    assert "SL-1" not in ex.orders


@pytest.mark.parametrize("failure", ["rejected", "unreachable"])
def test_failed_sl_replacement_keeps_the_old_sl(failure):
    ex = FakeExchange(3.0)
    setattr(ex, failure, {"STOP_MARKET"})
    om, pos, _ = make(ex)
    assert om.reconcile() == []
    assert pos.sl_order_id == "SL-1" and "SL-1" in ex.orders
    assert "SL-1" not in ex.cancelled and ex.market == []

    setattr(ex, failure, set())                     # retried on the next cycle
    om.reconcile()
    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 3.0, 95.0)]
    assert "SL-1" not in ex.orders


@pytest.mark.parametrize("reason", ["MAX_HOLD", "REVERSE", "manual"])
def test_partial_market_close_resizes_sl_and_live_tp(reason):
    ex = FakeExchange(5.0, live=("SL-1", "TP-1"))
    ex.market_fill = 0.6
    om, pos, _ = make(ex)
    assert om._fallback_close(pos, 105.0, reason) is False
    assert om.reconcile() == []
    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 2.0, 95.0)]
    assert ex.placed("TAKE_PROFIT_MARKET") == [("TAKE_PROFIT_MARKET", 2.0, 110.0)]
    assert set(ex.orders) == {pos.sl_order_id, pos.tp1_order_id}


def test_old_sl_that_could_not_be_cancelled_is_retried():
    ex = FakeExchange(3.0)
    ex.cancel_fail = {"SL-1"}
    om, pos, _ = make(ex)
    om.reconcile()
    new_sl = pos.sl_order_id
    assert new_sl != "SL-1" and {new_sl, "SL-1"} <= set(ex.orders)

    ex.cancel_fail = set()
    om.reconcile()
    assert "SL-1" not in ex.orders and pos.sl_order_id == new_sl


def test_close_also_cancels_an_old_sl_left_behind():
    ex = FakeExchange(3.0)
    ex.cancel_fail = {"SL-1"}
    om, pos, _ = make(ex)
    om.reconcile()
    ex.cancel_fail = set()
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is True
    assert ex.orders == {}


def test_full_size_orders_are_left_alone():
    ex = FakeExchange(5.0, live=("SL-1", "TP-1"))
    om, _, _ = make(ex)
    om.reconcile()
    assert ex.events == []


def test_unknown_live_quantity_keeps_the_old_sl():
    ex = FakeExchange(3.0)
    ex.show_qty = False
    om, pos, _ = make(ex)
    om.reconcile()
    assert pos.sl_order_id == "SL-1" and "SL-1" in ex.orders


def test_position_closed_while_resizing_leaves_no_order_behind():
    """Kill switch / manual close run on the API thread."""
    ex = FakeExchange(3.0)
    om, pos, _ = make(ex)
    place = ex.create_order

    def close_during_sl_placement(sym, type_, *a, **k):
        if type_ == "STOP_MARKET":
            om._fallback_close(pos, 105.0, "KILL_SWITCH")
        return place(sym, type_, *a, **k)

    ex.create_order = close_during_sl_placement
    om.reconcile()
    assert om.positions == [] and ex.orders == {}


def test_resize_during_close_bookkeeping_leaves_no_order_behind():
    """reconcile resizes while the API thread's close is recording its PnL."""
    ex = FakeExchange(8.0, live=("SL-1", "TP-1"))   # 3 outside: sweeper stays away
    om, pos, _ = make(ex)
    live_qty = om._algo_rows(ex.fapiPrivateGetOpenAlgoOrders({}))

    def resize_meanwhile(*_a, **_k):
        om._resize_single_target_orders(
            pos, live_qty, [{"symbol": CCXT, "side": "long", "contracts": 3.0}])
        return {"ok": False}

    om.client.fetch_realized_pnl.side_effect = resize_meanwhile
    assert om._fallback_close(pos, 105.0, "KILL_SWITCH") is True
    assert ex.orders == {}


def test_resized_sl_with_a_lost_response_is_adopted():
    ex = FakeExchange(3.0)
    ex.lost_resize_response = True
    om, pos, _ = make(ex)
    om.reconcile()
    assert pos.sl_order_id == "SL-1" and "SL-1" in ex.orders

    ex.lost_resize_response = False
    om.reconcile()
    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 3.0, 95.0)]
    assert pos.sl_order_id in ex.orders and "SL-1" not in ex.orders


def test_lost_resize_is_adopted_after_a_further_fill():
    ex = FakeExchange(4.0)
    ex.lost_resize_response = True
    om, pos, _ = make(ex)
    om.reconcile()
    ex.lost_resize_response = False
    ex.contracts = 2.0
    om.reconcile()
    om.reconcile()
    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 2.0, 95.0)]
    assert "SL-1" not in ex.orders


def test_new_sl_id_is_on_disk_before_the_old_sl_is_cancelled(tmp_path):
    ex = FakeExchange(3.0)
    om, pos, _ = make(ex)
    om._state_dir, om._state_file = tmp_path, tmp_path / "order_manager_positions.json"
    cancel, saved = ex.cancel_order, []

    def spy(oid, sym):
        saved.append(json.loads(om._state_file.read_text())["positions"][0])
        return cancel(oid, sym)

    ex.cancel_order = spy
    om.reconcile()
    assert saved[0]["sl_order_id"] == pos.sl_order_id
    assert saved[0]["stale_order_ids"] == ["SL-1"]


def test_algo_read_failure_does_not_resize():
    ex = FakeExchange(3.0, live=("SL-1", "TP-1"))
    ex.fapiPrivateGetOpenAlgoOrders = MagicMock(side_effect=TimeoutError("timed out"))
    om, _, _ = make(ex)
    om.reconcile()
    assert ex.events == []


# ── remainder: step size ─────────────────────────────────────────────────────

def test_remainder_is_not_truncated_one_step_short():
    """0.3 - 0.1 is 0.19999999999999998; truncating to step 0.1 would protect 0.1."""
    ex = FakeExchange(10.3, live=("SL-1", "TP-1"))   # 10.0 of it is not the bot's
    ex.step, ex.market_fill = 0.1, 1 / 3
    om, pos, _ = make(ex, size=0.3)
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is False
    om.reconcile()
    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 0.2, 95.0)]
    assert ex.placed("TAKE_PROFIT_MARKET") == [("TAKE_PROFIT_MARKET", 0.2, 110.0)]


def test_remainder_below_one_step_keeps_the_old_sl():
    ex = FakeExchange(0.04)
    ex.step = 0.1
    om, pos, _ = make(ex)
    om.reconcile()
    assert pos.sl_order_id == "SL-1" and "SL-1" in ex.orders


# ── remainder: contracts added outside the bot ───────────────────────────────

@pytest.mark.parametrize("report_filled", [True, False])
def test_retry_closes_only_what_the_bot_still_owns(report_filled):
    """Tracked 5, exchange 8: 3 filled, so the retry is 2, not 5."""
    ex = FakeExchange(8.0)
    ex.market_fill, ex.report_filled = 0.6, report_filled
    om, pos, _ = make(ex)
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is False
    ex.market_fill = 1.0
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is True
    assert ex.market == [5.0, 2.0] and ex.contracts == 3.0


def test_contracts_added_after_a_partial_tp_are_not_the_bots():
    ex = FakeExchange(3.0)
    om, pos, _ = make(ex)
    om.reconcile()
    ex.contracts = 6.0                              # 3 added by hand
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is True
    assert ex.market == [3.0] and ex.contracts == 3.0


@pytest.mark.parametrize("next_call", ["reconcile", "fallback"])
def test_close_that_filled_without_a_response_is_not_sent_again(next_call):
    ex = FakeExchange(8.0)
    ex.lost_response = True
    om, pos, events = make(ex)
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is False
    ex.lost_response = False
    if next_call == "reconcile":
        assert om.reconcile() == [pos]
    else:
        assert om._fallback_close(pos, 105.0, "MAX_HOLD") is True
    assert ex.market == [5.0] and ex.contracts == 3.0
    assert om.positions == [] and ex.orders == {}
    assert events.count("position_closed") == 1
    assert pos.pnl_usdt == pytest.approx(25.0) and pos.exit_reason == "MAX_HOLD"


def test_lost_response_and_failed_position_read_does_not_close_twice():
    ex = FakeExchange(8.0)
    ex.lost_response = ex.positions_fail = True
    om, pos, _ = make(ex)
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is False
    ex.lost_response = ex.positions_fail = False
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is True
    assert ex.market == [5.0] and ex.contracts == 3.0


def test_unconfirmed_close_is_not_repeated_until_it_can_be_looked_up():
    ex = FakeExchange(8.0)
    ex.lost_response = ex.lookup_fails = True
    om, pos, _ = make(ex)
    om._fallback_close(pos, 105.0, "MAX_HOLD")
    assert om._fallback_close(pos, 105.0, "KILL_SWITCH") is False
    assert om.reconcile() == []
    assert ex.market == [5.0] and "SL-1" in ex.orders and om.positions == [pos]

    ex.lookup_fails = False
    assert om.reconcile() == [pos]
    assert ex.market == [5.0]


def test_unconfirmed_close_does_not_block_the_sl_repair_close():
    """No outside contracts: resending is safe, holding a bare position is not."""
    ex = FakeExchange(5.0, live=("SL-1", "TP-1"))
    ex.lost_request = ex.lookup_fails = True
    om, pos, _ = make(ex)
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is False
    ex.lost_request = False
    ex.orders.pop("SL-1")
    ex.unreachable = {"STOP_MARKET"}
    assert om.reconcile() == [pos]
    assert ex.market == [5.0] and ex.contracts == 0.0


def test_resend_after_an_unconfirmed_partial_close_books_the_first_part():
    ex = FakeExchange(5.0, live=("SL-1", "TP-1"))
    ex.market_fill, ex.lost_response, ex.lookup_fails = 0.6, True, True
    om, pos, _ = make(ex)
    om._fallback_close(pos, 104.0, "MAX_HOLD")      # 3 @ 104 = +12
    ex.market_fill, ex.lost_response = 1.0, False
    assert om._fallback_close(pos, 102.0, "MAX_HOLD") is True   # 2 @ 102 = +4
    assert ex.market == [5.0, 2.0]
    assert pos.pnl_usdt == pytest.approx(16.0)


def test_execution_status_unknown_is_not_a_reject():
    """ccxt raises OperationFailed, not NetworkError, for -1006."""
    ex = FakeExchange(8.0)
    om, pos, _ = make(ex)
    send = ex.create_order

    def unknown_status(*a, **k):
        send(*a, **k)
        raise ccxt.OperationFailed('binance {"code":-1006,"msg":"Execution status unknown."}')

    ex.create_order = unknown_status
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is False
    ex.create_order = send
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is True
    assert ex.market == [5.0] and ex.contracts == 3.0


def test_slow_lookup_does_not_erase_a_newer_unconfirmed_close():
    ex = FakeExchange(8.0)
    ex.lost_request = True
    om, pos, _ = make(ex)
    om._fallback_close(pos, 105.0, "MAX_HOLD")      # never arrived
    ex.lost_request, ex.lost_response = False, True
    lookup = ex.fetch_order

    def other_thread_closes_meanwhile(*a, **k):
        ex.fetch_order = lookup
        out = om._fallback_close(pos, 105.0, "KILL_SWITCH")
        assert out is False
        ex.lost_response = False
        raise ccxt.OrderNotFound("-2013")

    ex.fetch_order = other_thread_closes_meanwhile
    om._fallback_close(pos, 105.0, "MAX_HOLD")
    om.reconcile()
    assert ex.market == [5.0] and ex.contracts == 3.0


def test_close_that_never_arrived_is_sent_again():
    ex = FakeExchange(8.0)
    ex.lost_request = True
    om, pos, _ = make(ex)
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is False
    ex.lost_request = False
    ex.contracts = 5.0                              # outside contracts closed by hand
    om.reconcile()
    assert ex.events[0] == ("place", pos.tp1_order_id)          # only the missing TP
    assert "SL-1" in ex.orders                                  # still sized for 5
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is True
    assert ex.market == [5.0]


def test_sl_fill_after_a_close_that_never_arrived_is_a_loss():
    ex = FakeExchange(5.0, live=("SL-1", "TP-1"))
    ex.lost_request = True
    om, pos, _ = make(ex)
    om._fallback_close(pos, 105.0, "MAX_HOLD")
    ex.contracts = 0.0
    ex.orders.pop("SL-1")
    assert om.reconcile() == [pos]
    assert pos.pnl_usdt == pytest.approx(-25.0)


@pytest.mark.parametrize("lost", [False, True])
def test_reconcile_during_a_close_does_not_book_the_fill_twice(lost):
    """The API thread's close fills 3; reconcile sees it before the response."""
    ex = FakeExchange(5.0, live=("SL-1", "TP-1"))
    ex.market_fill = 0.6
    om, pos, _ = make(ex)
    send = ex.create_order

    def reconcile_before_response(sym, type_, *a, **k):
        out = send(sym, type_, *a, **k)
        if type_ == "market":
            om.reconcile()
            if lost:
                raise ccxt.RequestTimeout("timed out")
        return out

    ex.create_order = reconcile_before_response
    assert om._fallback_close(pos, 105.0, "manual") is False
    ex.create_order, ex.market_fill = send, 1.0
    om.reconcile()
    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 2.0, 95.0)]
    assert om._fallback_close(pos, 105.0, "manual") is True
    assert ex.market == [5.0, 2.0] and ex.contracts == 0.0


def test_stale_position_read_does_not_hide_a_filled_close():
    """reconcile read 8 contracts, then the API thread's close fills unseen."""
    ex = FakeExchange(8.0, live=("SL-1", "TP-1"))
    om, pos, _ = make(ex)

    def close_after_the_read():
        ex.lost_response = True
        om._fallback_close(pos, 105.0, "KILL_SWITCH")
        ex.lost_response = False
        ex.fetch_open_orders = lambda *_a: []
        return []

    ex.fetch_open_orders = close_after_the_read
    assert om.reconcile() == [pos]
    assert ex.market == [5.0] and ex.contracts == 3.0


def test_rejected_close_does_not_shrink_what_the_bot_owns():
    ex = FakeExchange(8.0)
    ex.reject_market = True
    om, pos, _ = make(ex)
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is False
    ex.contracts, ex.reject_market = 5.0, False     # 3 outside contracts closed by hand
    assert om._fallback_close(pos, 105.0, "MAX_HOLD") is True
    assert ex.market == [5.0]


def test_owned_quantity_survives_a_restart(tmp_path):
    ex = FakeExchange(8.0)
    ex.market_fill = 0.6
    om, pos, _ = make(ex)
    om._state_dir, om._state_file = tmp_path, tmp_path / "order_manager_positions.json"
    om._fallback_close(pos, 105.0, "MAX_HOLD")
    json.loads(om._state_file.read_text())

    again = OrderManager(om.client, dry_run=False, state_dir=str(tmp_path))
    ex.market_fill = 1.0
    assert again._fallback_close(again.positions[0], 105.0, "MAX_HOLD") is True
    assert ex.market == [5.0, 2.0] and ex.contracts == 3.0


# ── remainder: fallback PnL when the exchange read fails ─────────────────────

@pytest.mark.parametrize("direction,sl,tp1", [("LONG", 95.0, 110.0), ("SHORT", 105.0, 90.0)])
def test_fallback_pnl_counts_the_part_filled_at_tp(direction, sl, tp1):
    """4 of 5 at TP (+40) and 1 at SL (-5) is +35, not -25."""
    ex = FakeExchange(1.0, side=direction.lower())
    om, pos, _ = make(ex, direction=direction, sl=sl, tp1=tp1)
    om.reconcile()
    ex.contracts = 0.0
    ex.orders.pop(pos.sl_order_id)
    assert om.reconcile() == [pos]
    assert pos.pnl_source == "estimated" and pos.exit_price == sl
    assert pos.pnl_usdt == pytest.approx(35.0)


def test_fallback_pnl_counts_a_partial_market_close_at_its_price():
    ex = FakeExchange(5.0, live=("SL-1", "TP-1"))
    ex.market_fill = 0.6
    om, pos, _ = make(ex)
    om._fallback_close(pos, 104.0, "MAX_HOLD")      # 3 @ 104 = +12
    ex.market_fill = 1.0
    assert om._fallback_close(pos, 102.0, "MAX_HOLD") is True   # 2 @ 102 = +4
    assert pos.pnl_usdt == pytest.approx(16.0)


def test_exchange_pnl_still_wins_over_the_estimate():
    ex = FakeExchange(1.0)
    om, pos, _ = make(ex)
    om.reconcile()
    om.client.fetch_realized_pnl.return_value = {"ok": True, "net": 33.3}
    om._fallback_close(pos, 95.0, "SL_POLL")
    assert pos.pnl_usdt == 33.3 and pos.pnl_source == "exchange"


# ── remainder: -2021 close -> reconcile -> breaker ───────────────────────────

@pytest.mark.parametrize("entrypoint", ["bot_runner", "cli"])
@pytest.mark.parametrize("leg,pnl", [("STOP_MARKET", -25.0), ("TAKE_PROFIT_MARKET", 50.0)])
def test_2021_close_reaches_the_breaker_exactly_once(entrypoint, leg, pnl, monkeypatch):
    """Real reconcile, lifecycle, breaker and STEP5 reporting; only I/O is faked."""
    from backend import bot_runner
    from engine.lifecycle import PositionLifecycle
    from engine.safe_orchestrator import SafeOrchestrator
    from engine.safety.breaker import CircuitBreaker
    from main import _cli_reconcile_sync

    ex = FakeExchange(5.0, live=("SL-1",) if leg == "TAKE_PROFIT_MARKET" else ("TP-1",))
    ex.unreachable = {leg}
    om, _, _ = make(ex)

    orch = SafeOrchestrator.__new__(SafeOrchestrator)
    orch.lifecycle = PositionLifecycle()
    orch.breaker = CircuitBreaker(starting_balance=1000.0)
    orch._journal_record_exit = MagicMock()
    orch.lifecycle.open_position(SYM, "LONG", 100.0, 5.0, 95.0, 110.0, None)

    def cycle():
        if entrypoint == "cli":
            _cli_reconcile_sync(orch, om, {"operation": {"dry_run": False}},
                                logging.getLogger("test"))
        else:
            runner = bot_runner.BotRunner()
            runner.orch = orch
            monkeypatch.setattr(bot_runner, "db",
                                SimpleNamespace(record_trade_close=AsyncMock()))
            asyncio.run(runner._persist_closes(om.reconcile()))
        orch._report_closed_to_breaker([])          # STEP5 of the same cycle

    cycle()
    cycle()

    assert [t["pnl"] for t in orch.breaker.trades_today] == [pytest.approx(pnl)]
    assert ex.contracts == 0.0 and orch.lifecycle.open_positions() == []


# ── two-target behaviour is unchanged (passes before and after the fix) ──────

def test_two_target_partial_still_moves_sl_to_breakeven():
    ex = FakeExchange(2.5, live=("SL-1", "TP2-1"))
    om, pos, events = make(ex, tp2=120.0, tp2_order_id="TP2-1")
    om.reconcile()
    assert pos.tp1_hit is True and "tp1_hit" in events
    assert ex.cancelled == ["SL-1"] and pos.sl == 100.0
    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 2.5, 100.0)]
    assert ex.placed("TAKE_PROFIT_MARKET") == []


def test_two_target_orders_are_not_resized():
    ex = FakeExchange(2.5, live=("SL-1", "TP2-1"))  # fake reports 5.0 for both
    om, _, _ = make(ex, tp2=120.0, tp2_order_id="TP2-1", tp1_hit=True)
    om.reconcile()
    assert ex.events == []


def test_two_target_ignores_an_unreadable_algo_quantity():
    ex = FakeExchange(2.5, live=("SL-1", "TP2-1"))
    ex.fapiPrivateGetOpenAlgoOrders = lambda _p: [
        {"algoId": oid, "symbol": "ETHUSDT", "quantity": "n/a"} for oid in ex.orders]
    om, pos, _ = make(ex, tp2=120.0, tp2_order_id="TP2-1")
    om.reconcile()
    assert pos.tp1_hit is True


def test_two_target_fallback_pnl_still_uses_full_size():
    ex = FakeExchange(0.0, live=("TP2-1",))
    om, pos, _ = make(ex, tp2=120.0, tp2_order_id="TP2-1", tp1_hit=True)
    om.reconcile()
    assert pos.pnl_usdt == -25.0


def test_two_target_fallback_after_tp1_still_closes_half():
    ex = FakeExchange(2.5, live=("SL-1", "TP2-1"))
    om, pos, _ = make(ex, tp2=120.0, tp2_order_id="TP2-1", tp1_hit=True)
    om._fallback_close(pos, 95.0, "SL_POLL")
    assert ex.market == [2.5]


def test_two_target_unreachable_tp1_still_parks_sentinel():
    ex = FakeExchange(5.0, live=("SL-1", "TP2-1"))
    ex.unreachable = {"TAKE_PROFIT_MARKET"}
    om, pos, _ = make(ex, tp2=120.0, tp2_order_id="TP2-1")
    om.reconcile()
    om.reconcile()
    assert pos.tp1_order_id == "UNREACHABLE"
    assert ex.market == [] and om.positions == [pos]
