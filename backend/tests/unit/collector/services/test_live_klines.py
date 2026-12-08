"""实时 K 线拉取：按 instrument_id 选 Venue 与合约符号。"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from collector.services import live_klines


class _FakeExchange:
    instances: list[_FakeExchange] = []

    def __init__(self):
        self.calls: list[tuple[str, str, int]] = []
        self.proxies = {}
        _FakeExchange.instances.append(self)

    def fetchOHLCV(self, symbol, interval, limit=300):
        self.calls.append((symbol, interval, limit))
        return [[1_700_000_000_000, 1.0, 2.0, 0.5, 1.5, 10.0]]


@pytest.fixture(autouse=True)
def _reset_instances():
    _FakeExchange.instances = []
    yield
    _FakeExchange.instances = []


def _fetch(target: str):
    with (
        patch("ccxt.binance", _FakeExchange),
        patch("ccxt.okx", _FakeExchange),
        patch("collector.services.live_klines.get_binance_proxy", return_value=None),
    ):
        return live_klines.fetch_live_klines(target, "1h", limit=5)


@pytest.mark.parametrize(
    ("target", "symbol"),
    [
        ("BTCUSDT-PERP.OKX", "BTC/USDT:USDT"),  # 永续必须带结算币后缀
        ("BTCUSDT.BINANCE", "BTC/USDT"),
        ("BTCUSDT", "BTC/USDT"),  # 旧规则：裸 raw = Binance 现货
    ],
)
def test_market_symbol_by_identity(target: str, symbol: str):
    bars = _fetch(target)
    assert bars and bars[0]["close"] == 1.5
    assert _FakeExchange.instances[-1].calls == [(symbol, "1h", 5)]


def test_unknown_venue_returns_empty():
    assert _fetch("BTCUSDT.BYBIT") == []
    assert _FakeExchange.instances == []


def test_fetch_failure_is_empty_not_raised():
    class _Boom(_FakeExchange):
        def fetchOHLCV(self, symbol, interval, limit=300):
            raise RuntimeError("rate limited")

    with (
        patch("ccxt.binance", _Boom),
        patch("collector.services.live_klines.get_binance_proxy", return_value=None),
    ):
        assert live_klines.fetch_live_klines("BTCUSDT.BINANCE", "1h") == []
