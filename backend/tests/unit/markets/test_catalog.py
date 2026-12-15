"""市场目录事实测试。"""

import pytest

from markets.catalog import (
    ASSET_CLASSES,
    MarketSelectionError,
    asset_class_spec,
    get_asset_catalog,
    infer_asset_class,
    instrument_class_spec,
)


def test_catalog_has_three_asset_classes():
    catalog = {item["key"]: item for item in get_asset_catalog()}
    assert set(catalog) == {"crypto", "stock", "futures"}


def test_crypto_venues_and_classes():
    crypto = asset_class_spec("crypto")
    assert [item.key for item in crypto.venues] == ["BINANCE", "OKX"]
    assert [item.key for item in crypto.instrument_classes] == ["spot", "swap"]
    swap = instrument_class_spec("crypto", "swap")
    assert (swap.currency, swap.settle, swap.supports_margin) == ("USDT", "usd_margin", True)


def test_stock_equity_metadata():
    stock = asset_class_spec("stock")
    equity = stock.instrument_classes[0]
    assert (equity.key, equity.currency, equity.requires_active_spec) == ("equity", "CNY", True)
    assert equity.intervals == ("1d",)


def test_futures_metadata_is_declared_but_capability_disabled():
    futures = asset_class_spec("futures")
    item = futures.instrument_classes[0]
    assert (item.key, item.currency, item.requires_daily_settlement) == ("futures", "CNY", True)
    assert item.intervals == ("1d",)


@pytest.mark.parametrize(
    ("venue", "expected"),
    [
        ("BINANCE", "crypto"),
        ("okx", "crypto"),
        ("XSHG", "stock"),
        ("XSHE", "stock"),
        ("CFFEX", "futures"),
    ],
)
def test_infer_asset_class(venue, expected):
    assert infer_asset_class(venue) == expected


def test_infer_asset_class_rejects_unknown_venue():
    with pytest.raises(MarketSelectionError, match="无法从 venue") as exc:
        infer_asset_class("SIM")
    assert exc.value.code == "unknown_venue"


def test_asset_class_spec_rejects_unknown():
    with pytest.raises(MarketSelectionError) as exc:
        asset_class_spec("forex")
    assert exc.value.code == "unknown_asset_class"


def test_instrument_class_spec_rejects_cross_asset_class():
    with pytest.raises(MarketSelectionError) as exc:
        instrument_class_spec("crypto", "equity")
    assert exc.value.code == "unknown_instrument_class"


def test_asset_catalog_does_not_expose_feature_status():
    for item in get_asset_catalog():
        assert "status" not in item
        assert all("status" not in venue for venue in item["venues"])


def test_venue_currency_overrides_stock_usd():
    """美股两所计价 USD，其余股票 venue 沿用 instrument_class 的 CNY。"""
    stock = next(item for item in get_asset_catalog() if item["key"] == "stock")
    by_key = {venue["key"]: venue["currency"] for venue in stock["venues"]}
    assert by_key["XNYS"] == "USD" and by_key["XNAS"] == "USD"
    assert by_key["XSHG"] == "CNY" and by_key["BJSE"] == "CNY"


def test_asset_classes_are_unique():
    keys = [item.key for item in ASSET_CLASSES]
    assert len(keys) == len(set(keys))
