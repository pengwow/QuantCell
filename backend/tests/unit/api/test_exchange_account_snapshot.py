"""账户快照端点纯函数检查（无网络）：Rust dict 契约归一化与估值的边界行为。

带密钥段（余额/持仓/委托/成交）已切 Rust 签名直连，样本按
SignedBinanceAdapter 的 Rust dict 契约构造；ccxt 仅保留公共行情。
"""

import collector.api.exchanges as mod
from exchange.axon_exchange_adapter import SignedBinanceAdapter


def test_norm_order_maps_native_status_and_symbol():
    """Rust OpenOrder dict 归一：连写 symbol 转 DB 形态、币安原生大写状态映射 ccxt 小写语义"""
    o = mod._norm_order(
        {
            "symbol": "BTCUSDT",
            "order_id": "1",
            "side": "buy",
            "order_type": "MARKET",
            "price": "100",
            "quantity": "2",
            "filled_qty": "1",
            "status": "FILLED",
            "time_ms": 123,
        }
    )
    assert o["pair"] == "BTC/USDT" and o["qty"] == 2.0 and o["type"] == "market"
    assert o["status"] == "closed" and o["filled"] == 1.0 and o["id"] == "1"

    # 部分成交：PARTIALLY_FILLED → open（filled>0 由前端 mapOrderStatus 定格 partial）
    o2 = mod._norm_order(
        {
            "symbol": "BTCUSDT",
            "order_id": "2",
            "side": "sell",
            "order_type": "LIMIT",
            "price": "100",
            "quantity": "2",
            "filled_qty": "0.5",
            "status": "PARTIALLY_FILLED",
            "time_ms": 124,
        }
    )
    assert o2["status"] == "open" and o2["type"] == "limit"

    # 未知/终态状态兜底 canceled（EXPIRED / REJECTED 等）
    o3 = mod._norm_order({"symbol": "BTCUSDT", "order_id": "3", "side": "buy", "status": "EXPIRED", "time_ms": 125})
    assert o3["status"] == "canceled"


def test_norm_position_skips_empty_and_core_fields():
    assert mod._norm_position({"quantity": 0}) is None
    p = mod._norm_position(
        {
            "symbol": "ETHUSDT",
            "side": "Sell",
            "quantity": 0.5,
            "leverage": "5",
            "avg_entry_price": "3200",
            "mark_price": "3100",
            "unrealized_pnl": "20",
            "initial_margin": "62",
            "liquidation_price": "3480",
        }
    )
    assert p is not None
    # Rust Position：quantity 为绝对值，方向由 side（Buy/Sell）表达；连写 symbol 转 DB 形态
    assert p["symbol"] == "ETH/USDT" and p["side"] == "short"
    # 引擎直出字段逐项透出；maintMargin/marginRatio 引擎未透出（前者 0，后者 None → 前端显示 —）
    assert p["qty"] == 0.5 and p["leverage"] == 5.0 and p["notional"] == 1550.0
    assert p["entry"] == 3200.0 and p["mark"] == 3100.0 and p["unrealized"] == 20.0
    assert p["initialMargin"] == 62.0 and p["liqPrice"] == 3480.0
    assert p["maintMargin"] == 0.0 and p["marginRatio"] is None


def test_balance_rows_valuation_and_quote_price_one():
    prices = {"BTC": 96000.0}
    # Rust 签名余额：dict[currency, {available, locked}]
    rows = mod._balance_rows(
        {"BTC": {"available": 1.0, "locked": 1.0}, "USDT": {"available": 100.0, "locked": 50.0}},
        "USDT",
        prices,
    )
    by_ccy = {r["currency"]: r for r in rows}
    assert by_ccy["BTC"]["valueUsdt"] == 192_000.0
    assert by_ccy["USDT"]["priceUsdt"] == 1.0 and by_ccy["USDT"]["valueUsdt"] == 150.0
    assert rows[0]["currency"] == "BTC"  # 按估值降序


def test_futures_totals_from_quote_row_and_positions():
    """Rust 余额 dict 无账户级汇总报文：钱包余额=quote 行 available+locked，浮盈自持仓求和"""
    t = mod._futures_account_totals(
        {"USDT": {"available": 80.0, "locked": 20.0}},
        [{"unrealized": 5.0}, {"unrealized": -2.0}],
        "USDT",
    )
    assert t == {
        "walletBalanceUsdt": 100.0,
        "unrealizedUsdt": 3.0,
        "equityUsdt": 103.0,
        "availableUsdt": 80.0,
        "usedUsdt": 20.0,
    }
    assert mod._futures_account_totals({}, [], "USDT") is None


def test_resolve_credentials_by_env():
    cfg = {"live_api_key": "L", "api_key": "legacy", "testnet_api_key": "T"}
    assert mod._resolve_credentials(cfg, "live")[0] == "L"
    assert mod._resolve_credentials({}, "live")[0] == ""  # 无 live 密钥不得回退拿 testnet
    assert mod._resolve_credentials(cfg, "testnet")[0] == "T"


def test_norm_trading_mode_three_ways():
    """spot/futures/margin 三档；margin 不得被吞成 spot（杠杆钱包口径）"""
    assert mod._norm_trading_mode("spot") == "spot"
    assert mod._norm_trading_mode("future") == "future"
    assert mod._norm_trading_mode("futures") == "future"
    assert mod._norm_trading_mode("margin") == "margin"
    assert mod._norm_trading_mode("MARGIN") == "margin"
    assert mod._norm_trading_mode("junk") == "spot"


def test_snapshot_cache_hit_and_refresh(monkeypatch):
    """命中缓存秒回（fetchedAt 为旧值）；refresh=1 绕过缓存强拉；空态不写缓存"""
    mod._SNAPSHOT_CACHE.clear()
    mod._ACTIVE_KEYS.clear()

    calls = {"n": 0}

    def fake_build(exchange_id, eff_env):
        calls["n"] += 1
        return {"configured": True, "fetchedAt": 1000 * calls["n"], "exchange": exchange_id, "env": eff_env}

    monkeypatch.setattr(mod, "_build_snapshot", fake_build)

    first = mod.get_exchange_account_snapshot("binance", "testnet").data
    assert calls["n"] == 1 and first["fetchedAt"] == 1000
    assert mod._SNAPSHOT_CACHE[("binance", "testnet")]["configured"] is True

    # 二次请求：命中缓存，不触发拉取，fetchedAt 仍为旧值
    second = mod.get_exchange_account_snapshot("binance", "testnet").data
    assert calls["n"] == 1 and second["fetchedAt"] == 1000
    assert mod._ACTIVE_KEYS == {("binance", "testnet")}

    # refresh=1：强制拉新，缓存同步更新
    third = mod.get_exchange_account_snapshot("binance", "testnet", refresh=True).data
    assert calls["n"] == 2 and third["fetchedAt"] == 2000
    assert mod._SNAPSHOT_CACHE[("binance", "testnet")]["fetchedAt"] == 2000


def test_signed_adapter_wrapper_forwards_to_rust_engine():
    """Python 包装方法 → Rust 引擎方法面的转发契约（余额三读数）。

    get_balance 走 /api/v3/account 且经交易域路由（合约 base URL 服务不了
    该路径），合约/现货余额必须分别转发 get_futures_balance / get_spot_balance；
    _collect_account 的 safe() 会吞转发层 AttributeError/404 并在页面表现为
    数据段静默为空，此测试把三个转发钉死，方法名或域错配在这里直接失败。
    """
    from unittest.mock import MagicMock

    adapter = SignedBinanceAdapter("k", "s")  # 构造不触网；拒空凭证
    rust = MagicMock()
    adapter._adapter = rust
    assert adapter.fetch_futures_balance() is rust.get_futures_balance.return_value
    assert adapter.fetch_spot_balance() is rust.get_spot_balance.return_value
    # 各自只许命中一个明确域，禁止任何 ccxt get_balance 时代的一揽子回退
    rust.get_futures_balance.assert_called_once_with()
    rust.get_spot_balance.assert_called_once_with()


def test_snapshot_empty_state_not_cached(monkeypatch):
    """paper 空态响应即时、不写缓存

    SystemConfigBusiness 在 exchanges.py 内为函数内延迟导入（防循环依赖），
    monkeypatch 必须打在导入源 settings.models 上，每次 import 都能拿到假类。
    """
    import settings.models as settings_models

    mod._SNAPSHOT_CACHE.clear()
    monkeypatch.setattr(
        settings_models,
        "SystemConfigBusiness",
        type(
            "SB",
            (),
            {"get_all_flattened_by_prefix": staticmethod(lambda p: {"binance": {"trading_environment": "paper"}})},
        ),
    )
    mod.get_exchange_account_snapshot("binance")
    assert ("binance", "paper") not in mod._SNAPSHOT_CACHE
    assert mod.get_exchange_account_snapshot("binance").data["configured"] is False
    mod._SNAPSHOT_CACHE.clear()
