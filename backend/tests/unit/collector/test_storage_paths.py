"""Venue 分区路径契约测试。"""

from pathlib import Path

import pytest

from collector.services.storage_paths import (
    crypto_deriv_path,
    crypto_kline_path,
    deriv_market,
    is_legacy_kline_path,
    kline_market,
    legacy_crypto_kline_path,
    stock_kline_path,
)

ROOT = Path("/data/source")


def test_crypto_spot_and_swap_paths_include_venue():
    assert crypto_kline_path(ROOT, "BTCUSDT.BINANCE", "1h", "spot") == (
        ROOT / "crypto/BINANCE/spot/klines/1h/BTCUSDT.parquet"
    )
    assert crypto_kline_path(ROOT, "btcusdt-perp.okx", "15m", "swap") == (
        ROOT / "crypto/OKX/future/klines/15m/BTCUSDT.parquet"
    )


def test_same_raw_different_venues_never_collide():
    assert crypto_kline_path(ROOT, "BTCUSDT.BINANCE", "1h", "spot") != crypto_kline_path(
        ROOT, "BTCUSDT.OKX", "1h", "spot"
    )


def test_deriv_path_uses_settle_market():
    assert deriv_market(None) == "um"
    assert deriv_market("USDT") == "um"
    assert deriv_market("coin") == "cm"
    assert crypto_deriv_path(ROOT, "BTCUSDT-PERP.BINANCE", "fundingRate", "USDT") == (
        ROOT / "crypto/BINANCE/fundingRate/um/BTCUSDT"
    )


def test_stock_path_is_venue_scoped():
    assert stock_kline_path(ROOT, "600000.XSHG") == ROOT / "stock/XSHG/klines/1d/600000.parquet"


def test_legacy_path_detection():
    legacy = legacy_crypto_kline_path(ROOT, "spot", "1h", "BTCUSDT")
    assert is_legacy_kline_path(ROOT, legacy) is True
    assert is_legacy_kline_path(ROOT, crypto_kline_path(ROOT, "BTCUSDT.BINANCE", "1h", "spot")) is False


def test_invalid_class_or_interval_rejected():
    with pytest.raises(ValueError):
        kline_market("equity")
    with pytest.raises(ValueError):
        crypto_kline_path(ROOT, "BTCUSDT.BINANCE", "", "spot")
