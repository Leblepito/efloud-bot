"""Single-target (tp2=None) positions while the exchange still shows contracts.

Bug: reconcile read "TP1 id missing + contracts <= 70% of size" as TP1 filled.
For tp2=None that path assumes a full close and cancelled the stop, so a partly
filled TP left the remainder bare. Follow-on: with tp1_hit set, a -2021 on the
SL repair closed size/2 instead of the real remainder and dropped tracking.

The fake exchange keeps contracts and open orders, so the assertions are about
what is left on the exchange, not about which helper was called.
"""
from unittest.mock import MagicMock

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
        self.unreachable = set()                    # order types that get -2021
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
        return [{"algoId": oid, "symbol": "ETHUSDT"} for oid in self.orders]

    def amount_to_precision(self, _s, amount):
        return str(amount)

    def price_to_precision(self, _s, price):
        return str(price)

    # writes
    def create_order(self, _sym, type_, _side, amount, params=None):
        if type_ == "market":
            if self.reject_market:
                raise Exception('binance {"code":-2022,"msg":"ReduceOnly Order is rejected."}')
            self.market.append(amount)
            filled = round(amount * self.market_fill, 8)
            self.contracts = round(self.contracts - filled, 8)
            return {"id": "MKT", "filled": filled if self.report_filled else None}
        if type_ in self.unreachable:
            raise UNREACHABLE
        self._n += 1
        oid = f"NEW-{self._n}"
        self.orders[oid] = (type_, amount, params["stopPrice"])
        return {"id": oid}

    def cancel_order(self, oid, _sym):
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
    client.fetch_realized_pnl.return_value = {"ok": False}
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
def test_partial_fill_keeps_sl_and_retargets_remainder(hedge, direction, sl, tp1):
    ex = FakeExchange(3.0, side=direction.lower())
    om, pos, events = make(ex, hedge=hedge, direction=direction, sl=sl, tp1=tp1)

    assert om.reconcile() == []

    assert "SL-1" in ex.orders and ex.cancelled == []
    assert pos.sl_order_id == "SL-1" and pos.sl == sl
    assert ex.placed("TAKE_PROFIT_MARKET") == [("TAKE_PROFIT_MARKET", 3.0, tp1)]
    assert pos.tp1_order_id in ex.orders
    assert pos.tp1_hit is False and "tp1_hit" not in events


def test_partial_fill_is_stable_on_next_cycle():
    ex = FakeExchange(3.0)
    om, pos, _ = make(ex)
    om.reconcile()
    orders = dict(ex.orders)
    assert "SL-1" in orders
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
    ex.orders.pop("SL-1", None)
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
    assert om.positions == [pos] and "SL-1" in ex.orders
    assert "position_closed" not in events

    ex.market_fill = 1.0
    assert om.reconcile() == [pos]
    assert ex.contracts == 0.0 and om.positions == []


def test_unconfirmed_market_close_keeps_sl_and_tracking():
    """No fill amount in the response and no position read: assume still open."""
    ex = FakeExchange(5.0)
    ex.report_filled = False
    ex.positions_fail = True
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


# ── two-target behaviour is unchanged (passes before and after the fix) ──────

def test_two_target_partial_still_moves_sl_to_breakeven():
    ex = FakeExchange(2.5, live=("SL-1", "TP2-1"))
    om, pos, events = make(ex, tp2=120.0, tp2_order_id="TP2-1")
    om.reconcile()
    assert pos.tp1_hit is True and "tp1_hit" in events
    assert ex.cancelled == ["SL-1"] and pos.sl == 100.0
    assert ex.placed("STOP_MARKET") == [("STOP_MARKET", 2.5, 100.0)]
    assert ex.placed("TAKE_PROFIT_MARKET") == []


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
