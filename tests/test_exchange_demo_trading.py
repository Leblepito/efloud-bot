"""BinanceClient testnet → Binance Demo Trading (demo-fapi), mainnet unchanged.

Binance's USD-M testnet is now its Demo Trading environment (demo-fapi.binance.com,
keys from demo.binance.com). ccxt's legacy sandbox mode still points futures at
testnet.binancefuture.com, which rejects private requests as deprecated — so a
futures testnet client must use ``enable_demo_trading(True)`` instead, and must
fail closed if any API host it would reach is not a Binance ``demo-`` host.

No network: ccxt only rewrites URLs at construction.
"""
from urllib.parse import urlparse

import ccxt
import pytest

from exchange import BinanceClient


def _hosts(client: BinanceClient) -> set:
    return {
        urlparse(u).hostname
        for u in client.exchange.urls["api"].values()
        if isinstance(u, str)
    }


def test_futures_testnet_uses_demo_trading_hosts_only():
    c = BinanceClient("k", "s", testnet=True, market_type="futures")
    hosts = _hosts(c)
    assert "demo-fapi.binance.com" in hosts
    assert all(h.startswith("demo-") and h.endswith(".binance.com") for h in hosts), hosts
    assert not c.exchange.isSandboxModeEnabled
    assert c.testnet is True


def test_futures_mainnet_hosts_unchanged():
    c = BinanceClient("k", "s", testnet=False, market_type="futures")
    assert c.exchange.urls["api"]["fapiPrivate"] == "https://fapi.binance.com/fapi/v1"
    assert not any(h.startswith("demo-") for h in _hosts(c))
    assert not c.exchange.isSandboxModeEnabled
    assert not c.exchange.options.get("enableDemoTrading")


def test_futures_testnet_fails_closed_if_demo_switch_leaves_non_demo_host(monkeypatch):
    # If a ccxt upgrade stops rewriting every host, a "testnet" client must not
    # silently talk to a real (mainnet) endpoint.
    monkeypatch.setattr(ccxt.binance, "enable_demo_trading", lambda self, enable: None)
    with pytest.raises(RuntimeError, match="demo"):
        BinanceClient("k", "s", testnet=True, market_type="futures")


def test_spot_testnet_keeps_sandbox_path():
    c = BinanceClient("k", "s", testnet=True, market_type="spot")
    assert c.exchange.isSandboxModeEnabled
