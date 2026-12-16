"""OKX v5 签名 REST 与成交/持仓解析测试（全部 mock，不联网）。"""

import json

import pytest

from exchange.okx.rest import (
    OkxApiError,
    OkxRestClient,
    build_signed_okx_adapter,
    fill_to_trade,
    position_to_rust,
    sign_headers,
)


def test_sign_headers_matches_okx_hmac_vector():
    # 固定 timestamp 的基线签名（HMAC-SHA256 → base64），防止签名原文顺序漂移
    headers = sign_headers(
        api_key="k",
        api_secret="s",
        passphrase="p",
        method="GET",
        request_path="/api/v5/trade/fills?instType=SWAP",
        body="",
        timestamp="2020-01-01T00:00:00.000Z",
        testnet=True,
    )
    assert headers["OK-ACCESS-KEY"] == "k"
    assert headers["OK-ACCESS-PASSPHRASE"] == "p"
    assert headers["OK-ACCESS-TIMESTAMP"] == "2020-01-01T00:00:00.000Z"
    assert headers["OK-ACCESS-SIGN"] == "v9uB/39iuZbOQSNvFN8sTTTQCBinbNsOuBo7tj4T4YA="
    assert headers["x-simulated-trading"] == "1"


def test_sign_headers_live_has_no_simulated_flag():
    headers = sign_headers(
        api_key="k",
        api_secret="s",
        passphrase="p",
        method="GET",
        request_path="/api/v5/account/positions",
        timestamp="2020-01-01T00:00:00.000Z",
        testnet=False,
    )
    assert "x-simulated-trading" not in headers


class _FakeResp:
    def __init__(self, payload: dict):
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeOpener:
    def __init__(self, payload: dict):
        self._payload = payload
        self.last_request = None

    def open(self, req, timeout):
        self.last_request = req
        return _FakeResp(self._payload)


def _client_with(payload: dict):
    client = OkxRestClient("k", "s", "p", testnet=True)
    fake = _FakeOpener(payload)
    client._opener = fake
    return client, fake


def test_fetch_fills_builds_signed_demo_request():
    client, fake = _client_with({"code": "0", "msg": "", "data": [{"instId": "BTC-USDT-SWAP"}]})

    rows = client.fetch_fills("BTC-USDT-SWAP", since_ms=1700000000000, limit=100)

    assert rows == [{"instId": "BTC-USDT-SWAP"}]
    req = fake.last_request
    assert req.full_url == (
        "https://www.okx.com/api/v5/trade/fills?instType=SWAP&instId=BTC-USDT-SWAP&begin=1700000000000&limit=100"
    )
    assert req.headers["Ok-access-key"] == "k"
    assert req.headers["Ok-access-passphrase"] == "p"
    assert req.headers["X-simulated-trading"] == "1"


def test_api_error_code_raises():
    client, _ = _client_with({"code": "50111", "msg": "Invalid OK-ACCESS-KEY"})
    with pytest.raises(OkxApiError) as exc:
        client.fetch_orders_pending()
    assert exc.value.code == "50111"


def test_fill_to_trade_maps_venue_fields():
    trade = fill_to_trade(
        {
            "instId": "BTC-USDT-SWAP",
            "tradeId": "9988",
            "ordId": "123",
            "clOrdId": "qc-1",
            "side": "sell",
            "posSide": "net",
            "fillPx": "50000",
            "fillSz": "0.2",
            "fee": "-10",
            "feeCcy": "USDT",
            "pnl": "25.5",
            "ts": "1700000000123",
        }
    )
    assert trade["trade_id"] == "okx:BTC-USDT-SWAP:9988"
    assert trade["symbol"] == "BTC-USDT-SWAP"
    assert trade["client_order_id"] == "qc-1"
    assert trade["order_id"] == "123"
    assert trade["side"] == "sell"
    assert trade["position_side"] == "both"
    assert float(trade["qty"]) == pytest.approx(0.2)
    assert trade["commission"] == pytest.approx(10.0)
    assert trade["realized_pnl"] == "25.5"
    assert trade["time_ms"] == 1700000000123


def test_position_to_rust_maps_enrichment_fields():
    position = position_to_rust(
        {
            "instId": "BTC-USDT-SWAP",
            "pos": "2",
            "avgPx": "50000",
            "markPx": "50100",
            "upl": "200",
            "margin": "1000",
            "lever": "5",
            "breakEvenPrice": "50050",
            "liqPx": "45000",
        }
    )
    assert position["symbol"] == "BTC-USDT-SWAP"
    assert position["quantity"] == "2"
    assert position["avg_entry_price"] == "50000"
    assert position["mark_price"] == "50100"
    assert position["initial_margin"] == "1000"
    assert position["leverage"] == "5"
    assert position["break_even_price"] == "50050"
    assert position["liquidation_price"] == "45000"


def test_build_signed_okx_adapter_requires_passphrase():
    with pytest.raises(ValueError, match="passphrase"):
        build_signed_okx_adapter("k", "s", "")
