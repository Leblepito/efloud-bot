"""A close whose realized PnL Binance has not posted yet must not be booked as $0.

Bug (risk review of PR 388): the income read ran right after the close order. No
REALIZED_PNL row gave ok=True, net=0. The breaker counts 0 as "not a loss", so a
losing close erased the consecutive-loss count, and the "exchange" tag kept the
PnL audit from ever correcting it.
"""
import asyncio
from types import SimpleNamespace

import pytest

from backend.tests.test_operator_close_books_breaker import PATHS, bot  # noqa: F401
from exchange import BinanceClient


@pytest.fixture
def income(bot, monkeypatch):  # noqa: F811
    """Real fetch_realized_pnl on fake income rows; mark price 90, entry 100, size 5."""
    rows = []
    client = BinanceClient.__new__(BinanceClient)
    client.market_type = "futures"
    client.exchange = SimpleNamespace(
        market=lambda s: {"id": "ETHUSDT"},
        fapiPrivateGetIncome=lambda p: [
            r for r in rows if r["incomeType"] == p["incomeType"]])
    bot.om.client.fetch_realized_pnl = client.fetch_realized_pnl
    bot.om.client.get_price.side_effect = None
    bot.om.client.get_price.return_value = 90.0
    return rows


@pytest.mark.parametrize("close", PATHS)
def test_losing_close_extends_the_loss_streak(bot, income, close):  # noqa: F811
    bot.orch.breaker.consecutive_losses = 2
    asyncio.run(close())
    assert [t["pnl"] for t in bot.orch.breaker.trades_today] == [-50.0]
    assert bot.orch.breaker.consecutive_losses == 3


def test_audit_corrects_the_estimate_once_binance_posts_the_row(bot, income):  # noqa: F811
    asyncio.run(PATHS[1].values[0]())
    assert bot.pos.pnl_source == "estimated"
    assert bot.om.audit_realized_pnl() == 0  # still nothing: keep waiting
    assert bot.pos.pnl_usdt == -50.0

    income += [{"incomeType": "REALIZED_PNL", "income": "-49"},
               {"incomeType": "COMMISSION", "income": "-0.5"}]
    assert bot.om.audit_realized_pnl() == 1
    assert (bot.pos.pnl_source, bot.pos.pnl_usdt) == ("exchange", -49.5)


def test_flat_close_with_a_fee_still_counts_as_a_loss(bot, income):  # noqa: F811
    """Unchanged: a break-even exit with only a commission row is a small loss."""
    bot.om.client.get_price.return_value = 100.0
    income.append({"incomeType": "COMMISSION", "income": "-0.4"})
    bot.orch.breaker.consecutive_losses = 2
    asyncio.run(PATHS[1].values[0]())
    assert bot.orch.breaker.consecutive_losses == 3
    assert bot.orch.breaker.trades_today[-1]["pnl"] == pytest.approx(-0.4)


def _gone_from_exchange(bot, *live):  # noqa: F811
    bot.ex.contracts = 0.0
    bot.ex.orders = {oid: None for oid in live}
    bot.orch.breaker.consecutive_losses = 2
    assert bot.om.reconcile() == [bot.pos]
    return [t["pnl"] for t in bot.orch.breaker.trades_today]


def test_loss_with_sl_and_tp2_both_gone_is_not_a_tp2_win(bot, income):  # noqa: F811
    """Liquidation, or a close plus cancel-all in the Binance app: no order id says
    which leg filled. Assuming TP2 booked +100 here and hid a daily-loss trip."""
    assert _gone_from_exchange(bot) == [-50.0]
    assert bot.orch.breaker.consecutive_losses == 3


@pytest.mark.parametrize("live,exit_price,pnl", [
    (("TP-1", "TP2-1"), 95.0, -25.0), (("SL-1",), 120.0, 0.0)])
def test_one_missing_leg_still_names_the_exit(bot, income, live, exit_price, pnl):  # noqa: F811
    assert _gone_from_exchange(bot, *live) == [pnl]
    assert bot.pos.exit_price == exit_price


@pytest.mark.parametrize("live", [(), ("SL-1",)], ids=["price_bounced", "tp2_cancelled_by_hand"])
def test_an_unconfirmed_win_does_not_reset_the_loss_streak(bot, income, live):  # noqa: F811
    """The exit is a guess: a real loss looked like +15 (price back above entry) or
    +100 (TP2 assumed). Only the costs Binance posted may reach the breaker."""
    bot.om.client.get_price.return_value = 103.0
    income.append({"incomeType": "COMMISSION", "income": "-0.2"})
    assert _gone_from_exchange(bot, *live) == [pytest.approx(-0.2)]
    assert bot.orch.breaker.consecutive_losses == 3


@pytest.mark.parametrize("live", [(), ("SL-1",)], ids=["price_bounced", "tp2_cancelled_by_hand"])
def test_a_guessed_win_with_no_rows_at_all_keeps_the_loss_streak(bot, income, live):  # noqa: F811
    """The likely case: the exit commission is as late as the PnL row, so $0 is booked."""
    bot.om.client.get_price.return_value = 103.0
    assert _gone_from_exchange(bot, *live) == [0.0]
    assert bot.orch.breaker.consecutive_losses == 2


@pytest.mark.parametrize("close", PATHS)
@pytest.mark.parametrize("price", [103.0, RuntimeError("binance -1001")], ids=["win", "no_price"])
def test_operator_close_with_no_rows_keeps_the_loss_streak(bot, income, close, price):  # noqa: F811
    """Without a price the entry price is used, so a real loss looks flat."""
    bot.om.client.get_price.side_effect = [price] * 9
    bot.orch.breaker.consecutive_losses = 2
    asyncio.run(close())
    assert [t["pnl"] for t in bot.orch.breaker.trades_today] == [0.0]
    assert bot.orch.breaker.consecutive_losses == 2


def test_close_during_entry_with_no_rows_keeps_the_loss_streak(bot, income):  # noqa: F811
    bot.pos.exit_price, bot.pos.exit_reason = 103.0, "manual_mobile"
    bot.pos.pnl_unconfirmed, bot.pos.closed_at = True, "2026-12-25T00:00:00+00:00"
    bot.orch.breaker.consecutive_losses = 2
    bot.orch._book_close_during_entry(bot.pos, bot.orch.lifecycle.positions[0])
    assert len(bot.orch.breaker.trades_today) == 1
    assert bot.orch.breaker.consecutive_losses == 2


def test_a_funding_credit_does_not_turn_a_guessed_loss_into_a_win(bot, income):  # noqa: F811
    bot.om.client.get_price.return_value = 99.99
    income.append({"incomeType": "FUNDING_FEE", "income": "0.2"})
    assert _gone_from_exchange(bot) == [pytest.approx(0.15)]
    assert bot.orch.breaker.consecutive_losses == 2


def test_a_confirmed_win_still_resets_the_loss_streak(bot, income):  # noqa: F811
    income.append({"incomeType": "REALIZED_PNL", "income": "100"})
    assert _gone_from_exchange(bot, "SL-1") == [100.0]
    assert bot.orch.breaker.consecutive_losses == 0


def test_audit_books_a_real_win_once_binance_posts_the_row(bot, income):  # noqa: F811
    _gone_from_exchange(bot, "SL-1")
    assert (bot.pos.pnl_source, bot.pos.pnl_usdt) == ("estimated", 0.0)
    income.append({"incomeType": "REALIZED_PNL", "income": "100"})
    assert bot.om.audit_realized_pnl() == 1
    assert (bot.pos.pnl_source, bot.pos.pnl_usdt) == ("exchange", 100.0)


def test_failed_income_read_does_not_book_a_guessed_win(bot, income):  # noqa: F811
    bot.om.client.fetch_realized_pnl = lambda *a, **k: {"ok": False, "net": 0.0}
    assert _gone_from_exchange(bot, "SL-1") == [0.0]
    assert bot.pos.pnl_unconfirmed


def test_a_market_without_this_read_keeps_the_estimate(bot, income):  # noqa: F811
    """It would otherwise never book a win."""
    bot.om.client.fetch_realized_pnl = lambda *a, **k: {"ok": False, "unsupported": True}
    assert _gone_from_exchange(bot, "SL-1") == [100.0]
