"""A scan must not close, or book, a position that is still live on the exchange.

Bug: when a scan saw the price past SL or TP before reconcile() saw the fill, it
closed the logical position at that price and booked the guess as a confirmed
result. reconcile() then found nothing to book the real PnL on, so a loss could
stay a win in the breaker. With the logical position gone the entry guard also
let a second entry through on a symbol that was still open on Binance.

Real run_cycle, lifecycle, breaker, order manager and runner; the exchange is fake.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest
import yaml

import main
from backend.bot_runner import BotRunner
from engine import SafeOrchestrator
from tests.test_single_target_partial_fill import SYM, FakeExchange, make

SIDES = {"LONG": (95.0, 110.0, 120.0, 90.0, 125.0), "SHORT": (105.0, 90.0, 80.0, 110.0, 75.0)}


@pytest.fixture(params=["LONG", "SHORT"])
def bot(request, tmp_path):
    return _bot(tmp_path, request.param)


def _bot(tmp_path, side, tp2=True, dry_run=False):
    sl, tp1, tp2_price, past_sl, past_tp2 = SIDES[side]
    tp2_price = tp2_price if tp2 else None
    ex = FakeExchange(5.0, side=side.lower(), live=("SL-1", "TP-1", "TP2-1"))
    om, pos, _ = make(ex, direction=side, sl=sl, tp1=tp1, tp2=tp2_price,
                      tp2_order_id="TP2-1" if tp2 else None)
    om.dry_run = dry_run
    with open("configs/config.phase2_1k.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cfg["operation"]["watch_only"] = True
    orch = SafeOrchestrator(cfg, state_dir=str(tmp_path), freshness_check=False,
                            persist=False, order_manager=om)
    orch.breaker.consecutive_losses = 2
    logical = orch.lifecycle.open_position(SYM, side, 100.0, 5.0, sl, tp1, tp2_price)
    runner = BotRunner()
    runner.notifier, runner.community = MagicMock(), MagicMock()
    runner.order_mgr, runner.client, runner.orch = om, om.client, orch
    om.on_position_change = runner._on_position_change
    return SimpleNamespace(ex=ex, om=om, pos=pos, orch=orch, logical=logical, runner=runner,
                           past_sl=past_sl, past_tp2=past_tp2)


def _scan(bot, price):
    idx = pd.date_range("2026-01-01", periods=300, freq="15min")
    df = pd.DataFrame({"open": price, "high": price, "low": price, "close": price,
                       "volume": 1.0}, index=idx)
    bot.orch.run_cycle(SYM, df, df, df, df, balance=1000.0)


def _booked(bot):
    return [t["pnl"] for t in bot.orch.breaker.trades_today]


@pytest.mark.parametrize("target", ["past_sl", "past_tp2"])
def test_the_exchange_result_is_booked_not_the_scan_price(bot, target):
    _scan(bot, getattr(bot, target))
    assert bot.logical.is_open and _booked(bot) == []

    bot.ex.contracts = 0.0
    bot.ex.orders = {}
    bot.om.client.fetch_realized_pnl.return_value = {"ok": True, "net": -20.0}
    bot.runner._reconcile_and_book()
    assert bot.orch.breaker.consecutive_losses == 3
    _scan(bot, 100.0)                       # books nothing more

    assert not bot.logical.is_open and _booked(bot) == [-20.0]
    assert bot.orch.breaker.trades_today[0]["trade_id"] == bot.pos.order_id


@pytest.mark.parametrize("side", SIDES)
def test_a_single_target_also_waits_for_the_exchange(tmp_path, side):
    bot = _bot(tmp_path, side, tp2=False)
    _scan(bot, bot.past_tp2)
    assert bot.logical.is_open and not bot.logical.tp1_hit and _booked(bot) == []


def test_tp1_still_takes_the_partial_and_moves_the_stop(bot):
    _scan(bot, bot.pos.tp1)
    assert bot.logical.is_open and bot.logical.tp1_hit
    _scan(bot, 100.0)                       # the moved stop is hit in the scan only
    assert bot.logical.is_open and _booked(bot) == []


# ── a leftover the exchange no longer has ────────────────────────────────────

def test_a_leftover_does_not_book_a_guessed_win(bot):
    bot.om.positions = []
    _scan(bot, bot.past_tp2)
    assert not bot.logical.is_open and _booked(bot) == [0.0]
    assert bot.orch.breaker.consecutive_losses == 2


def test_a_leftover_still_books_a_guessed_loss(bot):
    bot.om.positions = []
    _scan(bot, bot.past_sl)
    assert not bot.logical.is_open and _booked(bot) == [-50.0]
    assert bot.orch.breaker.consecutive_losses == 3


def test_dry_run_still_closes_and_books_at_the_scan_price(tmp_path):
    bot = _bot(tmp_path, "LONG", dry_run=True)
    _scan(bot, bot.past_tp2)
    assert not bot.logical.is_open and _booked(bot) == [125.0]
    assert bot.orch.breaker.consecutive_losses == 0


def test_a_cli_fallback_close_is_booked(tmp_path, monkeypatch):
    """The polling fallback closes on the exchange itself, after the scan."""
    bot = _bot(tmp_path, "LONG")
    bot.om.on_position_change = None                        # the CLI has no callback
    bot.om.client.get_price.return_value = bot.past_sl
    bot.om.client.fetch_realized_pnl.return_value = {"ok": True, "net": -20.0}
    monkeypatch.setattr(main, "_scan_sequential", lambda *_a: _scan(bot, bot.past_sl))
    cfg = {"operation": {"dry_run": False}, "timeframes": {"entry": "15m"}}
    universe = SimpleNamespace(resolve=lambda: [SYM])

    for _ in range(2):
        main.run_cycle(bot.orch, bot.om.client, bot.om, None, universe, cfg, 0)

    assert bot.ex.market == [5.0] and not bot.logical.is_open
    assert _booked(bot) == [-20.0]
