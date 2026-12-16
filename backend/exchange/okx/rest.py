"""OKX v5 签名 REST 薄客户端（应用层订单/成交同步用）。

为什么不用引擎 OkxSession：当前引擎绑定的 ``my_trades / open_orders /
order_history`` 仍是第二批缺口（见 axon-exchange session/okx.rs），而应用层
订单/成交落库只需要三个只读端点。这里用标准库 hmac/urllib 直接签名，
不引入新依赖，也不把 api_secret 交给日志。

Demo（testnet）通过 ``x-simulated-trading: 1`` 头区分，REST 域名与主网相同；
WS 域不同（wspap.okx.com），由 ExchangeConfig 的 ws_url 表达。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any

OKX_DEMO_REST_URL = "https://www.okx.com"
OKX_DEMO_WS_URL = "wss://wspap.okx.com:8443/ws/v5/public?brokerId=9999"

# 轮询端点（全部只读）
_ORDERS_PENDING_PATH = "/api/v5/trade/orders-pending"
_ORDERS_HISTORY_PATH = "/api/v5/trade/orders-history"
_FILLS_PATH = "/api/v5/trade/fills"
_POSITIONS_PATH = "/api/v5/account/positions"


class OkxApiError(RuntimeError):
    """OKX 返回非 0 code；code/msg 原样带回便于定位限频/参数错误。"""

    def __init__(self, code: str, message: str):
        super().__init__(f"OKX API error {code}: {message}")
        self.code = code
        self.msg = message


def _now_iso() -> str:
    """OKX 要求 ISO-8601 + 毫秒 + Z（UTC）。"""
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def sign_headers(
    *,
    api_key: str,
    api_secret: str,
    passphrase: str,
    method: str,
    request_path: str,
    body: str = "",
    timestamp: str,
    testnet: bool = True,
) -> dict[str, str]:
    """构造 OK-ACCESS-* 头；签名原文 = timestamp + METHOD + path(+query) + body。"""
    prehash = f"{timestamp}{method.upper()}{request_path}{body}"
    digest = hmac.new(api_secret.encode(), prehash.encode(), hashlib.sha256).digest()
    headers = {
        "OK-ACCESS-KEY": api_key,
        "OK-ACCESS-SIGN": base64.b64encode(digest).decode(),
        "OK-ACCESS-TIMESTAMP": timestamp,
        "OK-ACCESS-PASSPHRASE": passphrase,
        "Content-Type": "application/json",
    }
    if testnet:
        headers["x-simulated-trading"] = "1"
    return headers


class OkxRestClient:
    """OKX v5 只读签名客户端（orders/fills/positions）。

    仅方法级最小实现：不做重试、不做限流，调用方（LiveTradeSync）按
    10s tick 轮询并自负异常降级。
    """

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        passphrase: str,
        *,
        testnet: bool = True,
        base_url: str = OKX_DEMO_REST_URL,
        proxy_url: str | None = None,
    ):
        if not api_key or not api_secret or not passphrase:
            msg = "OkxRestClient 需要 api_key / api_secret / passphrase，拒绝空凭证构造"
            raise ValueError(msg)
        self._api_key = api_key
        self._api_secret = api_secret
        self._passphrase = passphrase
        self._testnet = testnet
        self._base_url = base_url.rstrip("/")
        proxy = {"http": proxy_url, "https": proxy_url} if proxy_url else {}
        # 与 pump_client 同口径：显式清代理，避免系统代理不在线时整条链路不可达
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxy))

    def _request(self, method: str, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
        request_path = f"{path}?{query}" if query else path
        body = ""
        headers = sign_headers(
            api_key=self._api_key,
            api_secret=self._api_secret,
            passphrase=self._passphrase,
            method=method,
            request_path=request_path,
            body=body,
            timestamp=_now_iso(),
            testnet=self._testnet,
        )
        req = urllib.request.Request(f"{self._base_url}{request_path}", headers=headers, method=method.upper())
        with self._opener.open(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not isinstance(payload, dict) or str(payload.get("code")) != "0":
            raise OkxApiError(str(payload.get("code")), str(payload.get("msg")))
        data = payload.get("data") or []
        return list(data) if isinstance(data, list) else []

    def fetch_orders_pending(self, inst_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """当前挂单（/trade/orders-pending，SWAP 域）。"""
        return self._request(
            "GET",
            _ORDERS_PENDING_PATH,
            {"instType": "SWAP", "instId": inst_id, "limit": limit},
        )

    def fetch_orders_history(self, inst_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """历史订单（/trade/orders-history，SWAP 域，最近 7 天）。"""
        return self._request(
            "GET",
            _ORDERS_HISTORY_PATH,
            {"instType": "SWAP", "instId": inst_id, "limit": limit},
        )

    def fetch_fills(
        self,
        inst_id: str | None = None,
        since_ms: int | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """成交流水（/trade/fills，SWAP 域）；since_ms 映射为 begin（毫秒）。"""
        return self._request(
            "GET",
            _FILLS_PATH,
            {"instType": "SWAP", "instId": inst_id, "begin": since_ms, "limit": limit},
        )

    def fetch_positions(self, inst_id: str | None = None) -> list[dict[str, Any]]:
        """账户持仓（/account/positions，SWAP 域）。"""
        return self._request("GET", _POSITIONS_PATH, {"instType": "SWAP", "instId": inst_id})


def fill_to_trade(fill: dict[str, Any]) -> dict[str, Any]:
    """OKX /trade/fills 行 → LiveTradeSync 消费的 Rust trade 形状。

    fill_id 归一为 ``okx:{instId}:{tradeId}``：引擎 OKX 成交号契约尚未定义
    （axon-exchange session/okx.rs my_trades 为第二批缺口），这里先固定应用层
    口径，待引擎补齐后对齐同一前缀。
    """
    inst_id = str(fill.get("instId") or "")
    trade_id = str(fill.get("tradeId") or "")
    price = fill.get("fillPx")
    qty = fill.get("fillSz")
    try:
        notional = float(price) * float(qty)
    except TypeError, ValueError:
        notional = 0.0
    pos_side = str(fill.get("posSide") or "").lower()
    return {
        "trade_id": f"okx:{inst_id}:{trade_id}" if inst_id and trade_id else "",
        "symbol": inst_id,
        "order_id": str(fill.get("ordId") or ""),
        "client_order_id": str(fill.get("clOrdId") or ""),
        "side": str(fill.get("side") or "").lower(),
        # OKX 净持仓模式返回 net；vocab 只有 long/short/both，归一到 both
        "position_side": "both" if pos_side in ("", "net") else pos_side,
        "price": price,
        "qty": qty,
        "quote_qty": f"{notional:.16g}",
        "commission": abs(float(fill.get("fee") or 0.0)),
        "commission_asset": str(fill.get("feeCcy") or "USDT"),
        "realized_pnl": fill.get("pnl"),
        # /trade/fills 不带 ordType；订单类型以订单历史为准，这里不猜
        "order_type": "MARKET",
        "time_ms": int(fill.get("ts") or 0),
    }


def position_to_rust(position: dict[str, Any]) -> dict[str, Any]:
    """OKX /account/positions 行 → LiveTradeSync 富化列使用的 Rust Position 形状。"""
    return {
        "symbol": str(position.get("instId") or ""),
        "quantity": position.get("pos"),
        "avg_entry_price": position.get("avgPx"),
        "mark_price": position.get("markPx"),
        "unrealized_pnl": position.get("upl"),
        "initial_margin": position.get("margin") or position.get("imr"),
        "leverage": position.get("lever"),
        "break_even_price": position.get("breakEvenPrice"),
        "liquidation_price": position.get("liqPx"),
    }


class OkxSignedAdapter:
    """对齐 SignedBinanceAdapter 的消费面：fetch_my_trades / fetch_positions。"""

    def __init__(self, client: OkxRestClient):
        self._client = client

    def fetch_my_trades(
        self, symbol: str, since_ms: int | None = None, limit: int | None = None
    ) -> list[dict[str, Any]]:
        fills = self._client.fetch_fills(symbol, since_ms=since_ms, limit=limit or 100)
        return [fill_to_trade(fill) for fill in fills]

    def fetch_positions(self) -> list[dict[str, Any]]:
        return [position_to_rust(position) for position in self._client.fetch_positions()]


def build_signed_okx_adapter(
    api_key: str,
    api_secret: str,
    passphrase: str,
    *,
    testnet: bool = True,
    proxy_url: str | None = None,
) -> OkxSignedAdapter:
    """构造 OKX 签名只读适配器（LiveTradeSync 的统一入口）。"""
    return OkxSignedAdapter(OkxRestClient(api_key, api_secret, passphrase, testnet=testnet, proxy_url=proxy_url))
