"""collector.services.product_factory 单元测试。

覆盖工厂创建与各 market fetcher 的数据库查询逻辑：
- ProductListFactory.create_fetcher: 合法/非法市场与加密货币类型
- 各 Fetcher.fetch_products: 无 db 降级 + 有 db 查询（MagicMock 模拟查询链）
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from collector.services.product_factory import (
    CryptoFutureProductListFetcher,
    CryptoSpotProductListFetcher,
    FuturesProductListFetcher,
    ProductListFactory,
    StockProductListFetcher,
)


def make_instrument(**overrides):
    item = MagicMock()
    item.instrument_id = "BTCUSDT.BINANCE"
    item.raw_symbol = "BTCUSDT"
    item.name = "BTC/USDT"
    item.venue = "BINANCE"
    item.instrument_class = "spot"
    item.base = "BTC"
    item.quote = "USDT"
    item.currency = "CNY"
    item.board = "主板"
    item.underlying = None
    for key, value in overrides.items():
        setattr(item, key, value)
    return item


def make_db_query(rows, total=1):
    """构造可复用的查询链 mock：db.query(...) -> filter() -> offset() -> limit() -> all()。"""
    db = MagicMock()
    query = db.query.return_value
    query.filter.return_value = query
    query.offset.return_value = query
    query.limit.return_value = query
    query.count.return_value = total
    query.all.return_value = rows
    return db


# =================== 工厂 ===================


class TestProductListFactory:
    def test_create_stock(self):
        assert isinstance(ProductListFactory.create_fetcher("stock"), StockProductListFetcher)

    def test_create_futures(self):
        assert isinstance(ProductListFactory.create_fetcher("futures"), FuturesProductListFetcher)

    def test_create_crypto_spot(self):
        assert isinstance(ProductListFactory.create_fetcher("crypto", "spot"), CryptoSpotProductListFetcher)

    def test_create_crypto_future(self):
        assert isinstance(ProductListFactory.create_fetcher("crypto", "future"), CryptoFutureProductListFetcher)

    def test_invalid_crypto_type_raises(self):
        with pytest.raises(ValueError, match="无效的加密货币类型"):
            ProductListFactory.create_fetcher("crypto", "bogus")

    def test_invalid_market_type_raises(self):
        with pytest.raises(ValueError, match="无效的市场类型"):
            ProductListFactory.create_fetcher("bogus")

    def test_crypto_without_crypto_type_raises(self):
        with pytest.raises(ValueError, match="无效的加密货币类型"):
            ProductListFactory.create_fetcher("crypto", None)


# =================== Stock / Futures ===================


class TestStockFetcher:
    def test_no_db_returns_failure(self):
        result = StockProductListFetcher().fetch_products(db=None)
        assert result["success"] is False
        assert "数据库会话未初始化" in result["message"]

    def test_fetch_products_maps_stock_instrument(self):
        db = make_db_query(
            [make_instrument(instrument_id="600519.XSHG", raw_symbol="600519", name="贵州茅台", venue="XSHG")],
            total=1,
        )
        result = StockProductListFetcher().fetch_products(db=db, exchange="xshg", limit=5)
        assert result["success"] is True
        assert result["total"] == 1
        assert result["products"][0]["symbol"] == "600519"
        assert result["products"][0]["name"] == "贵州茅台"
        assert result["products"][0]["exchange"] == "xshg"
        assert result["products"][0]["board"] == "主板"


class TestFuturesFetcher:
    def test_no_db_returns_failure(self):
        assert FuturesProductListFetcher().fetch_products(db=None)["success"] is False

    def test_fetch_products_maps_futures_instrument(self):
        db = make_db_query(
            [make_instrument(instrument_id="IF2512.CFFEX", raw_symbol="IF2512", name="IF2512", venue="CFFEX", underlying="IF")],
            total=1,
        )
        result = FuturesProductListFetcher().fetch_products(db=db)
        assert result["success"] is True
        assert result["total"] == 1
        assert result["products"][0]["symbol"] == "IF2512"
        assert result["products"][0]["underlying"] == "IF"


# =================== Crypto Spot ===================


class TestCryptoSpotFetcher:
    def test_no_db_returns_failure(self):
        assert CryptoSpotProductListFetcher().fetch_products(db=None)["success"] is False

    def test_fetch_products_with_quote_filter(self):
        db = make_db_query([make_instrument()], total=1)
        with patch("config.get_config", return_value="USDT"):
            result = CryptoSpotProductListFetcher().fetch_products(db=db, exchange="binance")
        assert result["total"] == 1
        assert result["products"][0]["icon"] == "C"
        assert result["products"][0]["quote"] == "USDT"
        assert result["products"][0]["exchange"] == "binance"


# =================== Crypto Future ===================


class TestCryptoFutureFetcher:
    def test_no_db_returns_failure(self):
        assert CryptoFutureProductListFetcher().fetch_products(db=None)["success"] is False

    def test_fetch_products_with_db(self):
        db = make_db_query(
            [make_instrument(instrument_id="BTCUSDT-PERP.BINANCE", instrument_class="swap")],
            total=1,
        )
        result = CryptoFutureProductListFetcher().fetch_products(db=db)
        assert result["total"] == 1
        assert result["products"][0]["icon"] == "CF"
        assert result["products"][0]["exchange"] == "binance"
