"""Exchange Adapter — axon_quant.exchange 交易所适配器

包装 axon_quant.exchange 的 BinanceSession / OkxSession（ability 四域 Session 面），
提供统一的交易所接口。

设计文档: docs/compose/specs/2026-06-24-core-trading-engine-design.md
"""

from __future__ import annotations

from typing import Any

from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

# axon_quant 导入（可选）
try:
    from axon_quant.exchange import (
        BinanceSession as _BinanceSession,
    )
    from axon_quant.exchange import (
        ExchangeConfig as _ExchangeConfig,
    )
    from axon_quant.exchange import (
        ExchangeId as _ExchangeId,
    )
    from axon_quant.exchange import (
        binance_testnet_config as _binance_testnet_config,
    )
    from axon_quant.exchange import (
        create_session as _create_session,
    )
    from axon_quant.exchange import (
        okx_testnet_config as _okx_testnet_config,
    )

    AXON_AVAILABLE = True
except ImportError:
    AXON_AVAILABLE = False
    _BinanceSession = None
    _create_session = None
    _ExchangeConfig = None
    _ExchangeId = None
    _binance_testnet_config = None
    _okx_testnet_config = None


class ExchangeAdapter:
    """交易所适配器

    包装 axon_quant.exchange 的 BinanceSession / OkxSession，
    提供统一的交易所接口。

    Args:
        exchange_id: 交易所 ID ("binance" 或 "okx")
        testnet: 是否使用测试网
        api_key: API Key（可选，优先使用环境变量）
        api_secret: API Secret（可选，优先使用环境变量）

    Example:
        >>> adapter = ExchangeAdapter("binance", testnet=True)
        >>> adapter.connect()
        >>> ticker = adapter.get_ticker("BTCUSDT")
        >>> adapter.disconnect()
    """

    def __init__(
        self,
        exchange_id: str = "binance",
        testnet: bool = True,
        api_key: str | None = None,
        api_secret: str | None = None,
    ):
        """初始化交易所适配器

        Args:
            exchange_id: 交易所 ID ("binance" 或 "okx")
            testnet: 是否使用测试网
            api_key: API Key（可选）
            api_secret: API Secret（可选）
        """
        if not AXON_AVAILABLE:
            msg = "axon_quant.exchange 不可用，请安装 axon_quant: pip install axon_quant"
            raise RuntimeError(msg)

        self._exchange_id = exchange_id
        self._testnet = testnet
        self._adapter = None

        # 创建适配器配置
        if exchange_id == "binance":
            if testnet:
                config = _binance_testnet_config()
            else:
                # 主网 UM 期货：URL 与既有 testnet 路径对应的主网域一致；
                # ExchangeConfig 必填 api_key/api_secret（Rust #[new] 无默认）
                config = _ExchangeConfig(
                    exchange_id=_ExchangeId.Binance,
                    api_key=api_key or "",
                    api_secret=api_secret or "",
                    rest_base_url="https://fapi.binance.com",
                    ws_url="wss://fstream.binance.com/ws",
                    testnet=False,
                )
        elif exchange_id == "okx":
            if testnet:
                config = _okx_testnet_config()
            else:
                # 主网 v5 公共域；注意枚举名是 Okx（修复历史 .OKX AttributeError）
                config = _ExchangeConfig(
                    exchange_id=_ExchangeId.Okx,
                    api_key=api_key or "",
                    api_secret=api_secret or "",
                    rest_base_url="https://www.okx.com",
                    ws_url="wss://ws.okx.com:8443/ws/v5",
                    testnet=False,
                )
        else:
            msg = f"不支持的交易所: {exchange_id}"
            raise ValueError(msg)
        # 统一走 provider 工厂（Session 面），"binance"/"okx" 合法性由
        # 上方分支与工厂双重校验
        self._adapter = _create_session(exchange_id, config)

        logger.info(f"ExchangeAdapter 已创建: {exchange_id}, testnet={testnet}")

    def connect(self) -> None:
        """连接交易所"""
        if self._adapter:
            self._adapter.connect()
            logger.info(f"已连接到 {self._exchange_id}")

    def disconnect(self) -> None:
        """断开交易所连接"""
        if self._adapter:
            self._adapter.disconnect()
            logger.info(f"已断开 {self._exchange_id}")

    def get_ticker(self, symbol: str) -> dict[str, Any]:
        """获取行情

        Args:
            symbol: 交易对符号（如 "BTCUSDT"）

        Returns:
            行情字典
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.get_ticker(symbol)

    def place_order(self, order_dict: dict[str, Any]) -> dict[str, Any]:
        """下单

        Args:
            order_dict: 订单字典，包含:
                - symbol: 交易对符号
                - side: "Buy" 或 "Sell"
                - type: "limit" 或 "market"
                - quantity: 数量
                - price: 价格（限价单必填）
                - tif: 有效期（默认 "GTC"）

        Returns:
            订单结果字典
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.place_order(order_dict)

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        """撤单

        Args:
            order_id: 订单 ID

        Returns:
            撤单结果字典
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.cancel_order(order_id)

    def get_balance(self) -> dict[str, Any]:
        """获取余额

        Returns:
            余额字典
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.get_balance()

    def get_positions(self) -> list[dict[str, Any]]:
        """获取持仓

        Returns:
            持仓列表
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.get_positions()

    def subscribe(self, symbols: list[str]) -> None:
        """订阅行情

        Args:
            symbols: 交易对列表
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        self._adapter.subscribe(symbols)

    def get_depth(self, symbol: str) -> dict[str, Any]:
        """获取深度

        Args:
            symbol: 交易对符号

        Returns:
            深度字典
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.get_depth(symbol)

    def set_leverage(self, symbol: str, leverage: int) -> None:
        """设置杠杆

        Args:
            symbol: 交易对符号
            leverage: 杠杆倍数
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        self._adapter.set_leverage(symbol, leverage)

    def set_margin_type(self, symbol: str, margin_type: str) -> None:
        """设置保证金类型

        Args:
            symbol: 交易对符号
            margin_type: "isolated" 或 "cross"
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        self._adapter.set_margin_type(symbol, margin_type)

    def set_position_mode(self, hedge_mode: bool) -> None:
        """设置持仓模式

        Args:
            hedge_mode: 是否对冲模式
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        self._adapter.set_position_mode(hedge_mode)

    def get_account_info(self) -> dict[str, Any]:
        """获取账户信息

        Returns:
            账户信息字典
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.get_account_info()

    def get_funding_rate(self, symbol: str) -> dict[str, Any]:
        """获取资金费率

        Args:
            symbol: 交易对符号

        Returns:
            资金费率字典
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.get_funding_rate(symbol)

    def get_open_interest(self, symbol: str) -> dict[str, Any]:
        """获取持仓量

        Args:
            symbol: 交易对符号

        Returns:
            持仓量字典
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.get_open_interest(symbol)

    def get_long_short_ratio(self, symbol: str) -> dict[str, Any]:
        """获取多空比

        Args:
            symbol: 交易对符号

        Returns:
            多空比字典
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.get_long_short_ratio(symbol)

    def get_leverage_brackets(self, symbol: str) -> dict[str, Any]:
        """获取杠杆档位

        Args:
            symbol: 交易对符号

        Returns:
            杠杆档位字典
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        return self._adapter.get_leverage_brackets(symbol)

    def fetch_ohlcv(self, symbol: str, interval: str, limit: int = 500) -> list[dict[str, Any]]:
        """获取历史 K 线（用于因子预热 / KlineBuffer 加载历史）

        Args:
            symbol: 交易对符号（如 "BTCUSDT"）
            interval: K 线周期（"1m"/"5m"/"15m"/"1h"/"4h"/"1d"）
            limit: 返回根数（交易所上限通常 1000）

        Returns:
            list[dict]: 每根含 ``timestamp``（毫秒）/``open``/``high``/``low``/
            ``close``/``volume``。与 axon_quant KlineBuffer 预热的口径一致
            （KlineBuffer 把 timestamp 乘以 1e6 转纳秒）。

        Raises:
            RuntimeError: 适配器未创建
            Exception: 底层 REST 请求失败；记录日志后原样抛出，由调用方决定降级
        """
        if not self._adapter:
            msg = "交易所未连接"
            raise RuntimeError(msg)
        try:
            return self._adapter.fetch_ohlcv(symbol, interval, limit)
        except Exception as e:
            logger.error(f"获取历史 K 线失败: {symbol} {interval} limit={limit}: {e}")
            raise


class ExchangeAdapterProxy:
    """交易所适配器代理

    当 axon_quant 不可用时提供空实现。
    """

    def __init__(
        self,
        exchange_id: str = "binance",
        testnet: bool = True,
    ):
        self._available = AXON_AVAILABLE
        if self._available:
            try:
                self._adapter = ExchangeAdapter(exchange_id, testnet)
            except Exception as e:
                logger.error(f"创建 ExchangeAdapter 失败: {e}")
                self._available = False
                self._adapter = None
        else:
            self._adapter = None
            logger.warning("axon_quant.exchange 不可用，使用空实现")

    @property
    def available(self) -> bool:
        """axon_quant.exchange 是否可用"""
        return self._available

    def connect(self) -> None:
        """连接交易所"""
        if self._available and self._adapter:
            self._adapter.connect()

    def disconnect(self) -> None:
        """断开交易所连接"""
        if self._available and self._adapter:
            self._adapter.disconnect()

    def get_ticker(self, symbol: str) -> dict[str, Any]:
        """获取行情"""
        if not self._available or not self._adapter:
            return {}
        return self._adapter.get_ticker(symbol)

    def place_order(self, order_dict: dict[str, Any]) -> dict[str, Any]:
        """下单"""
        if not self._available or not self._adapter:
            return {"error": "exchange not available"}
        return self._adapter.place_order(order_dict)

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        """撤单"""
        if not self._available or not self._adapter:
            return {"error": "exchange not available"}
        return self._adapter.cancel_order(order_id)

    def get_balance(self) -> dict[str, Any]:
        """获取余额"""
        if not self._available or not self._adapter:
            return {}
        return self._adapter.get_balance()

    def get_positions(self) -> list[dict[str, Any]]:
        """获取持仓"""
        if not self._available or not self._adapter:
            return []
        return self._adapter.get_positions()

    def subscribe(self, symbols: list[str]) -> None:
        """订阅行情"""
        if self._available and self._adapter:
            self._adapter.subscribe(symbols)

    def get_depth(self, symbol: str) -> dict[str, Any]:
        """获取深度"""
        if not self._available or not self._adapter:
            return {}
        return self._adapter.get_depth(symbol)

    def fetch_ohlcv(self, symbol: str, interval: str, limit: int = 500) -> list[dict[str, Any]]:
        """获取历史 K 线（axon 不可用时返回空列表）"""
        if not self._available or not self._adapter:
            return []
        return self._adapter.fetch_ohlcv(symbol, interval, limit)


# ═══════════════════════════════════════════════════════════════════════════
# 签名 REST 直连（ccxt 迁移）：带密钥调用统一走 axon_quant Rust 引擎
# ═══════════════════════════════════════════════════════════════════════════

# 常见报价币后缀，用于 "BTCUSDT" → "BTC/USDT" 的反向拆分。
# 顺序敏感：长后缀优先匹配（BUSD 在 USDT/USD 前），避免前缀误吃。
_QUOTE_SUFFIXES = ("USDT", "USDC", "FDUSD", "BUSD", "TUSD", "USD", "ETH", "BTC", "BNB")


def db_symbol_to_rust(symbol: str) -> str:
    """DB 形态符号 → 交易所连写形态："BTC/USDT" → "BTCUSDT"。

    对已是连写大写的输入幂等（"btcusdt" → "BTCUSDT"）。
    """
    return symbol.replace("/", "").replace("-", "").upper()


def rust_symbol_to_db(symbol: str) -> str:
    """交易所连写形态 → DB 形态："BTCUSDT" → "BTC/USDT"。

    按报价币后缀白名单拆分；无法识别时原样返回并告警——调用方
    （成交回报落库）不应因符号拆分失败而丢弃数据。
    """
    normalized = symbol.replace("/", "").upper()
    for quote in _QUOTE_SUFFIXES:
        if normalized.endswith(quote) and len(normalized) > len(quote):
            return f"{normalized[: -len(quote)]}/{quote}"
    logger.warning(f"无法拆分交易所符号为 DB 形态，原样返回: {symbol}")
    return normalized


class SignedBinanceAdapter:
    """Binance USDT-M 合约签名 REST 直连薄包装（ccxt 迁移专用）。

    与 ExchangeAdapter（行情 wrapper）的区别：这里仅面向**带密钥的账户/交易
    端点**（成交、持仓、余额、撤单、资金流），方法名对齐抽象接口，返回值是
    axon_quant Rust 绑定的**原样 dict/list**（Decimal→str、时间戳为毫秒 int），
    不做任何 ccxt 形状兼容——消费方按新契约读字段。

    生命周期：构造后必须 `connect()`（内部完成时钟校准 + user stream 建立），
    用完 `close()` 释放 WS 资源。线程安全性同 Rust 侧（PyO3 内部互斥）。
    """

    def __init__(self, api_key: str, api_secret: str, *, testnet: bool = True, proxy_url: str | None = None):
        if not api_key or not api_secret:
            msg = "SignedBinanceAdapter 需要 api_key / api_secret，拒绝空凭证构造"
            raise ValueError(msg)
        if not AXON_AVAILABLE:
            msg = "axon_quant.exchange 不可用，请先 uv sync 安装 axon-quant"
            raise RuntimeError(msg)
        # 期货合约域名（live 链路先例，worker/strategy_manager.py URL 一致）。
        # fapi_base_url 必须显式传：Rust is_futures() 的 URL 启发只认 "binancefuture"
        # 子串，生产 rest/ws URL（fapi.binance.com / fstream.binance.com）不命中，
        # 缺省会判成现货 adapter、全部合约签名端点被 require_futures 拒绝
        rest = "https://testnet.binancefuture.com" if testnet else "https://fapi.binance.com"
        ws = "wss://stream.binancefuture.com/ws" if testnet else "wss://fstream.binance.com/ws"
        self._testnet = testnet
        self._adapter = _BinanceSession(
            _ExchangeConfig(
                exchange_id=_ExchangeId.Binance,
                api_key=api_key,
                api_secret=api_secret,
                rest_base_url=rest,
                ws_url=ws,
                testnet=testnet,
                proxy=proxy_url,
                fapi_base_url=rest,
            )
        )
        logger.info(f"SignedBinanceAdapter 已构造: testnet={testnet}")

    def connect(self) -> None:
        """连接交易所（REST ping + 时钟校准 + user data stream）"""
        self._adapter.connect()

    def close(self) -> None:
        """断开并释放 WebSocket / 监督任务"""
        self._adapter.disconnect()

    # ── 成交回报 ──

    def fetch_my_trades(
        self, symbol: str, since_ms: int | None = None, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """账户成交列表（Rust trade_id 形如 "binfut:BTCUSDT:123"）"""
        return self._adapter.fetch_my_trades(db_symbol_to_rust(symbol), since_ms, limit)

    # ── 持仓 / 余额 ──

    def fetch_positions(self) -> list[dict[str, Any]]:
        """合约持仓（含 leverage/mark_price/liquidation_price 等富化字段）"""
        return self._adapter.get_positions()

    def fetch_futures_balance(self) -> dict[str, Any]:
        """合约账户余额（/fapi/v2/balance，availableBalance→available、其余占用→locked）"""
        return self._adapter.get_futures_balance()

    def fetch_spot_balance(self) -> dict[str, Any]:
        """现货账户余额（固定走现货 base_url，与合约域隔离）"""
        return self._adapter.get_spot_balance()

    # ── 挂单 / 历史 / 撤单 ──

    def fetch_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """当前挂单；symbol=None 查全交易对（交易所权重更高，慎用）"""
        return self._adapter.get_open_orders(db_symbol_to_rust(symbol) if symbol else None)

    def fetch_order_history(self, symbol: str, limit: int | None = None) -> list[dict[str, Any]]:
        """历史订单（含已成交/已撤销），limit 上限 1000"""
        return self._adapter.fetch_order_history(db_symbol_to_rust(symbol), limit)

    def cancel_exchange_order(
        self,
        symbol: str,
        order_id: str | None = None,
        orig_client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """按交易所原生 orderId 或 clientOrderId 撤单（二选一）"""
        return self._adapter.cancel_exchange_order(db_symbol_to_rust(symbol), order_id, orig_client_order_id)

    # ── 资金流 ──

    def get_income(
        self,
        symbol: str | None = None,
        income_type: str | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """资金流水（REALIZED_PNL / FUNDING_FEE / COMMISSION 等，Decimal→str）"""
        return self._adapter.get_income(
            db_symbol_to_rust(symbol) if symbol else None,
            income_type,
            start_ms,
            end_ms,
            limit,
        )


def build_signed_binance_adapter(
    api_key: str,
    api_secret: str,
    *,
    testnet: bool = True,
    proxy_url: str | None = None,
) -> SignedBinanceAdapter:
    """构造签名直连适配器（worker / collector 带密钥调用的统一入口）。

    调用方负责凭证来源（策略参数 / 系统配置），本函数只做装配。
    """
    return SignedBinanceAdapter(api_key, api_secret, testnet=testnet, proxy_url=proxy_url)
