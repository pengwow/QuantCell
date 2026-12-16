"""归档端点：asset_class 契约（crypto/stock/futures 都读 parquet）。"""

from __future__ import annotations

from datetime import datetime

import pandas as pd
import pytest

from collector.api import archive
from market.cn_a import parquet_store
from market.us import parquet_store as us_store
from market.us.calendar import us_date_to_utc_ns


class _FakeService:
    def get_watermark(self) -> dict:
        return {
            "watermarks": [{"kind": "kline", "symbol_count": 1, "total_rows": 10}],
            "storage": [{"kind": "kline", "bytes": 2048}],
            "total_bytes": 2048,
        }


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """把股票 parquet 根指到临时目录，测试不碰真实数据目录。"""
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture()
def us_stock_store(tmp_path, monkeypatch):
    """美股 parquet 根也指到临时目录（与 A 股同一 tmp_path，靠 venue 目录区分）。"""
    monkeypatch.setattr(us_store, "get_source_data_dir", lambda: tmp_path)
    return tmp_path


def _add_us_day(day: str, instrument: str = "AAPL.XNAS", close: float = 200.0) -> None:
    us_store.save_bars(
        instrument,
        pd.DataFrame(
            [
                {
                    "timestamp": us_date_to_utc_ns(day),
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1000,
                    "amount": None,
                    "source": "akshare_sina_us",
                }
            ]
        ),
    )


def _add_stock_day(day: str, instrument: str = "600519.XSHG", close: float = 100.0) -> None:
    """按落盘口径写入：交易日 00:00 CST == 前一日 16:00 UTC。"""
    ts = int(datetime.fromisoformat(f"{day}T00:00:00+08:00").timestamp() * 1_000_000_000)
    parquet_store.save_bars(
        instrument,
        pd.DataFrame(
            [
                {
                    "timestamp": ts,
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1000,
                    "amount": 1000 * close,
                    "source": "akshare_tx",
                }
            ]
        ),
    )


def test_futures_watermark_reads_parquet_store(tmp_path, monkeypatch):
    """期货归档根已接：空目录也要 supported=true（与 crypto/stock 同口径）。"""
    from market.cffex_if import parquet_store as cffex_store

    monkeypatch.setattr(cffex_store, "get_source_data_dir", lambda: tmp_path)
    payload = archive.get_watermark("futures")
    assert payload["supported"] is True
    assert payload["asset_class"] == "futures"
    assert payload["watermarks"] == []
    assert payload["storage"] == []
    assert payload["total_bytes"] == 0
    assert payload["storage_supported"] is True


def test_crypto_still_returns_real_watermark(monkeypatch):
    monkeypatch.setattr(archive, "_get_service", lambda: _FakeService())
    payload = archive.get_watermark("crypto")
    assert payload["supported"] is True
    assert payload["asset_class"] == "crypto"
    assert payload["total_bytes"] == 2048
    assert payload["watermarks"][0]["kind"] == "kline"


def test_stock_watermark_reports_rows_and_bytes(store):
    _add_stock_day("2026-11-02")
    _add_stock_day("2026-11-03")

    payload = archive.get_watermark("stock")

    assert payload["supported"] is True
    assert payload["asset_class"] == "stock"
    wm = payload["watermarks"][0]
    assert wm["kind"] == "kline"
    assert wm["symbol_count"] == 1
    assert wm["total_rows"] == 2
    assert wm["storage_type"] == "parquet"
    assert wm["earliest_date"] == "2026-11-02"
    assert wm["latest_date"] == "2026-11-03"
    # 股票已是 parquet：体积就是文件大小，不再有 SQLite 特例
    assert payload["storage_supported"] is True
    assert payload["storage"][0]["bytes"] > 0
    assert payload["total_bytes"] == payload["storage"][0]["bytes"]


def test_stock_watermark_empty_store(store):
    payload = archive.get_watermark("stock")
    assert payload["supported"] is True
    assert payload["watermarks"] == []
    assert payload["storage"] == []
    assert payload["total_bytes"] == 0


def test_stock_meta_reads_parquet(store):
    _add_stock_day("2026-11-02")
    _add_stock_day("2026-11-10")

    payload = archive.get_meta(kind="kline", market="cn_a", symbol="600519.XSHG", interval="1d", asset_class="stock")

    assert payload["supported"] is True
    meta = payload["meta"]
    assert meta["total_rows"] == 2
    assert meta["earliest_date"] == "2026-11-02"
    assert meta["latest_date"] == "2026-11-10"
    assert meta["file_count"] == 1
    assert meta["storage_type"] == "parquet"


def test_stock_meta_missing_symbol_is_supported_null(store):
    payload = archive.get_meta(kind="kline", market="cn_a", symbol="600519.XSHG", interval="1d", asset_class="stock")
    assert payload["supported"] is True
    assert payload["meta"] is None


def test_stock_symbols_and_data(store):
    _add_stock_day("2026-11-02")
    _add_stock_day("2026-11-03", instrument="300750.XSHE")

    symbols = archive.get_symbols(kind="kline", market="cn_a", interval="1d", asset_class="stock")
    assert symbols["symbols"] == ["300750.XSHE", "600519.XSHG"]

    start_ms = int(datetime.fromisoformat("2026-11-01T00:00:00+08:00").timestamp() * 1000)
    end_ms = int(datetime.fromisoformat("2026-11-04T00:00:00+08:00").timestamp() * 1000)
    data = archive.get_data(
        kind="kline",
        market="cn_a",
        symbol="600519.XSHG",
        start_time=start_ms,
        end_time=end_ms,
        limit=1000,
        offset=0,
        interval="1d",
        asset_class="stock",
    )
    assert data["total"] == 1
    row = data["rows"][0]
    assert row["close"] == 100.0
    # 出参毫秒，与归档行同单位；落盘 2026-11-02 00:00 CST
    assert row["timestamp"] == start_ms + 86_400_000
    assert data["truncated"] is False


def test_stock_rejects_non_kline_kind(store):
    with pytest.raises(archive.HTTPException) as exc:
        archive.get_symbols(kind="aggTrades", market="cn_a", interval=None, asset_class="stock")
    assert exc.value.status_code == 400


def test_stock_market_must_be_cn_a(store):
    with pytest.raises(archive.HTTPException) as exc:
        archive.get_data(
            kind="kline",
            market="spot",
            symbol="600519.XSHG",
            start_time=0,
            end_time=1,
            limit=1000,
            offset=0,
            interval=None,
            asset_class="stock",
        )
    assert exc.value.status_code == 400


def test_us_watermark_is_separate_from_cn_a(store, us_stock_store):
    """A 股与美股水位按 market 分开统计，不混算。"""
    _add_stock_day("2026-11-02")
    _add_us_day("2026-12-07")

    us = archive.get_watermark("stock", "us")
    assert us["market"] == "us"
    assert us["watermarks"][0]["total_rows"] == 1
    assert us["watermarks"][0]["earliest_date"] == "2026-12-07"

    cn = archive.get_watermark("stock", "cn_a")
    assert cn["watermarks"][0]["total_rows"] == 1
    assert cn["watermarks"][0]["earliest_date"] == "2026-11-02"


def test_us_symbols_and_data(store, us_stock_store):
    _add_us_day("2026-12-07")
    _add_us_day("2026-12-08")

    symbols = archive.get_symbols(kind="kline", market="us", interval="1d", asset_class="stock")
    assert symbols["symbols"] == ["AAPL.XNAS"]
    assert symbols["total"] == 1

    start_ms = int(datetime.fromisoformat("2026-12-01T00:00:00+00:00").timestamp() * 1000)
    end_ms = int(datetime.fromisoformat("2026-12-31T00:00:00+00:00").timestamp() * 1000)
    data = archive.get_data(
        kind="kline",
        market="us",
        symbol="AAPL.XNAS",
        start_time=start_ms,
        end_time=end_ms,
        limit=1000,
        offset=0,
        interval="1d",
        asset_class="stock",
    )
    assert data["total"] == 2
    # 美股没有成交额字段：空值原样返回，不伪造 0
    assert data["rows"][0]["amount"] is None


def test_unknown_stock_archive_market_400(store, us_stock_store):
    with pytest.raises(archive.HTTPException) as exc:
        archive.get_watermark("stock", "hk")
    assert exc.value.status_code == 400
