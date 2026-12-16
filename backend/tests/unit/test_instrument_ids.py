"""InstrumentId 与 raw_symbol 边界契约。"""

import pytest

from instrument_ids import (
    InstrumentId,
    crypto_instrument_id,
    engine_instrument_key,
    raw_instrument_map,
    split_legacy_crypto_symbol,
    to_raw_symbol,
    to_venue_symbol,
)


@pytest.mark.parametrize(
    ("value", "symbol", "venue"),
    [
        ("BTCUSDT.BINANCE", "BTCUSDT", "BINANCE"),
        ("btcusdt-perp.binance", "BTCUSDT-PERP", "BINANCE"),
        ("600000.XSHG", "600000", "XSHG"),
        ("IF2512.CFFEX", "IF2512", "CFFEX"),
        ("BRK.B.XNYS", "BRK.B", "XNYS"),
        # 最后一个点之前都归 symbol；解析器不能猜测中间点是否“过多”。
        ("BTCUSDT.BINANCE.EXTRA", "BTCUSDT.BINANCE", "EXTRA"),
    ],
)
def test_parse_valid_instrument_id(value: str, symbol: str, venue: str) -> None:
    instrument_id = InstrumentId(value)
    assert instrument_id.symbol == symbol
    assert instrument_id.venue == venue
    assert str(instrument_id) == f"{symbol}.{venue}"
    assert instrument_id == f"{symbol}.{venue}"


@pytest.mark.parametrize(
    "value",
    ["", "BTCUSDT", ".BINANCE", "BTCUSDT.", "BTC USDT.BINANCE"],
)
def test_reject_invalid_instrument_id(value: str) -> None:
    with pytest.raises(ValueError):
        InstrumentId(value)


def test_crypto_mapping_distinguishes_spot_and_perp() -> None:
    spot = crypto_instrument_id("btc-usdt", "binance", "spot")
    perp = crypto_instrument_id("BTCUSDT", "BINANCE", "swap")
    assert str(spot) == "BTCUSDT.BINANCE"
    assert str(perp) == "BTCUSDT-PERP.BINANCE"
    assert spot != perp
    assert to_raw_symbol(spot) == "BTCUSDT"
    assert to_raw_symbol(perp) == "BTCUSDT"


def test_crypto_mapping_requires_explicit_venue() -> None:
    with pytest.raises(ValueError, match="venue"):
        crypto_instrument_id("BTCUSDT", "")


def test_raw_map_rejects_cross_venue_ambiguity() -> None:
    assert raw_instrument_map(["BTCUSDT.BINANCE", "ETHUSDT-PERP.BINANCE"]) == {
        "BTCUSDT": "BTCUSDT.BINANCE",
        "ETHUSDT": "ETHUSDT-PERP.BINANCE",
    }
    with pytest.raises(ValueError, match="同时映射"):
        raw_instrument_map(["BTCUSDT.BINANCE", "BTCUSDT.OKX"])


def test_engine_key_is_crypto_only() -> None:
    assert engine_instrument_key("BTCUSDT-PERP.BINANCE") == "BTC/USDT"
    with pytest.raises(ValueError, match="无法识别"):
        engine_instrument_key("600000.XSHG")


def test_okx_swap_venue_symbol_mapping() -> None:
    # 统一 ID 保持引擎可解析的 -PERP 身份；OKX 原生的 BASE-QUOTE-SWAP 只在边界转换
    assert to_venue_symbol("BTCUSDT-PERP.OKX") == "BTC-USDT-SWAP"
    assert to_venue_symbol("ethusdt-perp.okx") == "ETH-USDT-SWAP"
    assert to_venue_symbol("BTC-USDT-SWAP.OKX") == "BTC-USDT-SWAP"
    # 非 OKX 不受影响
    assert to_venue_symbol("BTCUSDT-PERP.BINANCE") == "BTCUSDT"


def test_legacy_pair_split_is_limited_to_crypto() -> None:
    assert split_legacy_crypto_symbol("BTC/USDT") == ("BTC", "USDT")
    assert split_legacy_crypto_symbol("eth-usdt") == ("ETH", "USDT")
    assert split_legacy_crypto_symbol("BTCUSDT-PERP") == ("BTC", "USDT")
    with pytest.raises(ValueError):
        split_legacy_crypto_symbol("IF2512.CFFEX")
    with pytest.raises(ValueError):
        split_legacy_crypto_symbol("600000")
