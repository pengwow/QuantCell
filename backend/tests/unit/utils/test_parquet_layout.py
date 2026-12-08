"""Venue 分区 K 线路径契约测试。"""

from pathlib import Path

import pytest

from utils.parquet_layout import (
    AmbiguousKlineFile,
    canonical_venue,
    crypto_kline_dir,
    crypto_kline_files,
    crypto_kline_path,
    find_crypto_kline_file,
    kline_market,
    legacy_crypto_kline_path,
)

ROOT = Path("/data/source")


def test_venue_canonicalized_from_downloader_name():
    assert canonical_venue("binance") == "BINANCE"
    assert canonical_venue("binance_spot") == "BINANCE"
    assert canonical_venue("okx_futures") == "OKX"
    with pytest.raises(ValueError):
        canonical_venue("")


def test_market_segment_matches_existing_directories():
    assert kline_market("spot") == "spot"
    assert kline_market("um") == "future"
    assert kline_market("cm") == "future"


def test_same_raw_different_venues_never_collide():
    binance = crypto_kline_path(ROOT, "binance", "spot", "1h", "BTCUSDT")
    okx = crypto_kline_path(ROOT, "okx", "spot", "1h", "BTCUSDT")
    assert binance == ROOT / "crypto/BINANCE/spot/klines/1h/BTCUSDT.parquet"
    assert okx == ROOT / "crypto/OKX/spot/klines/1h/BTCUSDT.parquet"
    assert binance != okx


def test_empty_interval_rejected():
    with pytest.raises(ValueError):
        crypto_kline_dir(ROOT, "binance", "spot", "")


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return path


def test_find_prefers_explicit_venue(tmp_path: Path):
    target = _touch(crypto_kline_path(tmp_path, "OKX", "spot", "1h", "BTCUSDT"))
    _touch(crypto_kline_path(tmp_path, "BINANCE", "spot", "1h", "BTCUSDT"))
    assert find_crypto_kline_file(tmp_path, "spot", "1h", "BTCUSDT", venue="okx") == target


def test_find_without_venue_is_unique_or_ambiguous(tmp_path: Path):
    binance = _touch(crypto_kline_path(tmp_path, "BINANCE", "spot", "1h", "ETHUSDT"))
    assert find_crypto_kline_file(tmp_path, "spot", "1h", "ETHUSDT") == binance

    _touch(crypto_kline_path(tmp_path, "OKX", "spot", "1h", "BTCUSDT"))
    _touch(crypto_kline_path(tmp_path, "BINANCE", "spot", "1h", "BTCUSDT"))
    with pytest.raises(AmbiguousKlineFile) as excinfo:
        find_crypto_kline_file(tmp_path, "spot", "1h", "BTCUSDT")
    assert excinfo.value.venues == ["BINANCE", "OKX"]


def test_legacy_layout_still_readable(tmp_path: Path):
    legacy = _touch(legacy_crypto_kline_path(tmp_path, "spot", "1h", "BTCUSDT"))
    assert find_crypto_kline_file(tmp_path, "spot", "1h", "BTCUSDT") == legacy
    assert find_crypto_kline_file(tmp_path, "spot", "1h", "BTCUSDT", venue="OKX") == legacy
    assert find_crypto_kline_file(tmp_path, "spot", "4h", "MISSING") is None


def test_crypto_kline_files_covers_venues_and_legacy(tmp_path: Path):
    new = _touch(crypto_kline_path(tmp_path, "OKX", "spot", "1h", "BTCUSDT"))
    old = _touch(legacy_crypto_kline_path(tmp_path, "spot", "15m", "ETHUSDT"))
    _touch(tmp_path / "crypto/OKX/future/klines/1h/BTCUSDT.parquet")
    assert sorted(crypto_kline_files(tmp_path, "spot")) == sorted([new, old])
