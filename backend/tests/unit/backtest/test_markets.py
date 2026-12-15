"""回测市场能力描述符与选择解析矩阵。"""

import pytest

from backtest.markets import (
    MarketSelectionError,
    get_capabilities,
    infer_asset_class,
    resolve_selection,
)


def test_capabilities_only_exposes_cffex_if_for_futures():
    caps = {item["key"]: item for item in get_capabilities()["asset_classes"]}
    assert caps["crypto"]["status"] == "ready"
    assert caps["stock"]["status"] == "ready"
    assert caps["futures"]["status"] == "ready"
    assert caps["futures"]["venues"] == ["CFFEX"]
    assert caps["futures"]["instrument_classes"][0]["market"] == "cffex_if"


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


def test_cffex_index_futures_resolve_with_futures_rules():
    selection = resolve_selection(
        "futures",
        "CFFEX",
        ["IF2512.CFFEX", "IH2512.CFFEX", "IC2512.CFFEX", "IM2512.CFFEX"],
    )
    assert selection.market == "cffex_if"
    assert selection.currency == "CNY"
    assert selection.instrument_class == "futures"


@pytest.mark.parametrize("instrument_id", ["T2512.CFFEX", "IF0.CFFEX", "IF888.CFFEX", "IF2512.SHFE"])
def test_unsupported_futures_identities_rejected(instrument_id):
    venue = instrument_id.rsplit(".", 1)[1]
    with pytest.raises(MarketSelectionError):
        resolve_selection("futures", venue, [instrument_id])


def test_other_futures_venues_stay_disabled():
    with pytest.raises(MarketSelectionError, match="期货回测尚未接入"):
        resolve_selection("futures", "SHFE", ["RB2605.SHFE"])


@pytest.mark.parametrize(
    ("venue", "expected"),
    [("XSHG", "stock"), ("XSHE", "stock"), ("BINANCE", "crypto"), ("OKX", "crypto"), ("CFFEX", "futures")],
)
def test_infer_asset_class(venue, expected):
    assert infer_asset_class(venue) == expected


def test_unknown_venue_is_not_defaulted_to_crypto():
    with pytest.raises(MarketSelectionError, match="无法从 venue"):
        infer_asset_class("SIM")
