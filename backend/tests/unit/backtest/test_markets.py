"""回测市场能力描述符与选择解析矩阵。"""

import pytest

from backtest.markets import (
    MarketSelectionError,
    get_capabilities,
    infer_asset_class,
    resolve_selection,
)


def test_capabilities_mark_stock_ready_and_futures_disabled():
    caps = {item["key"]: item for item in get_capabilities()["asset_classes"]}
    assert caps["crypto"]["status"] == "ready"
    assert caps["stock"]["status"] == "ready"
    assert caps["futures"]["status"] == "disabled"
    assert caps["futures"]["disabled_reason"] == "futures_backtest_not_ready"


def test_crypto_single_venue_and_class_is_resolved():
    spot = resolve_selection("crypto", "BINANCE", ["BTCUSDT.BINANCE"])
    assert (spot.instrument_class, spot.currency, spot.settle) == ("spot", "USDT", None)

    swap = resolve_selection("crypto", "OKX", ["BTCUSDT-PERP.OKX"])
    assert (swap.instrument_class, swap.currency, swap.settle) == ("swap", "USDT", "usd_margin")


def test_crypto_mixed_spot_and_swap_rejected():
    with pytest.raises(MarketSelectionError, match="混合"):
        resolve_selection("crypto", "BINANCE", ["BTCUSDT.BINANCE", "ETHUSDT-PERP.BINANCE"])


def test_stock_main_board_resolves_to_equity_with_cny():
    selection = resolve_selection("stock", "XSHG", ["600000.XSHG", "601318.XSHG"])
    assert (selection.instrument_class, selection.currency) == ("equity", "CNY")


@pytest.mark.parametrize("instrument_id", ["688001.XSHG", "300001.XSHE"])
def test_stock_rejects_non_main_board(instrument_id):
    with pytest.raises(MarketSelectionError, match="不支持"):
        resolve_selection("stock", instrument_id.rsplit(".", 1)[1], [instrument_id])


def test_stock_rejects_venue_mismatch():
    with pytest.raises(MarketSelectionError, match="venue"):
        resolve_selection("stock", "XSHE", ["600000.XSHG"])


def test_futures_always_rejected():
    with pytest.raises(MarketSelectionError, match="期货回测尚未接入"):
        resolve_selection("futures", "CFFEX", ["IF2512.CFFEX"])


@pytest.mark.parametrize(
    ("venue", "expected"),
    [("XSHG", "stock"), ("XSHE", "stock"), ("BINANCE", "crypto"), ("OKX", "crypto"), ("CFFEX", "futures")],
)
def test_infer_asset_class(venue, expected):
    assert infer_asset_class(venue) == expected


def test_unknown_venue_is_not_defaulted_to_crypto():
    with pytest.raises(MarketSelectionError, match="无法从 venue"):
        infer_asset_class("SIM")
