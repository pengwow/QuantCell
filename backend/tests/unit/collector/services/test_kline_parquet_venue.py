"""crypto K 线按 Venue 读取：显式 OKX 时绝不回落到 Binance 旧布局。"""

from __future__ import annotations

import pandas as pd
import pytest

from collector.services.kline_parquet_service import get_kline_data
from quality import parquet_provider
from utils.parquet_layout import crypto_kline_path, legacy_crypto_kline_path


def _write(path, close: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "timestamp": [1_704_067_200_000_000_000],
            "open": [close],
            "high": [close],
            "low": [close],
            "close": [close],
            "volume": [1.0],
        }
    ).to_parquet(path, index=False)


@pytest.fixture
def source_root(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_provider, "get_source_data_dir", lambda: tmp_path)
    return tmp_path


def test_explicit_venue_reads_its_own_file(source_root):
    _write(legacy_crypto_kline_path(source_root, "spot", "1h", "BTCUSDT"), 42.0)
    _write(crypto_kline_path(source_root, "BINANCE", "spot", "1h", "BTCUSDT"), 100.0)
    _write(crypto_kline_path(source_root, "OKX", "spot", "1h", "BTCUSDT"), 200.0)

    okx = get_kline_data("BTCUSDT", "1h", "crypto", venue="okx")
    binance = get_kline_data("BTCUSDT", "1h", "crypto", venue="BINANCE")

    assert okx["kline_data"][0]["close"] == 200.0
    assert binance["kline_data"][0]["close"] == 100.0


def test_foreign_venue_does_not_read_legacy_layout(source_root):
    _write(legacy_crypto_kline_path(source_root, "spot", "1h", "ETHUSDT"), 42.0)

    okx = get_kline_data("ETHUSDT", "1h", "crypto", venue="OKX")

    assert okx["success"] is True
    assert okx["kline_data"] == []
    assert "OKX" in okx["message"]


def test_legacy_layout_still_readable_for_binance_and_unqualified_reads(source_root):
    _write(legacy_crypto_kline_path(source_root, "spot", "1h", "ETHUSDT"), 42.0)

    binance = get_kline_data("ETHUSDT", "1h", "crypto", venue="BINANCE")
    unqualified = get_kline_data("ETHUSDT", "1h", "crypto")

    assert binance["kline_data"][0]["close"] == 42.0
    assert unqualified["kline_data"][0]["close"] == 42.0
