"""kline_storage_stats：首页「行情数据源」读数只来自真实 parquet 文件。"""

from datetime import datetime

import pandas as pd

from collector.services import kline_storage_stats


def test_reads_crypto_and_stock_parquet(tmp_path, monkeypatch):
    us = pd.Timestamp("2026-01-01 00:00:00").value // 1000  # 微秒（crypto 历史文件口径）
    ns = pd.Timestamp("2026-01-02 00:00:00").value  # 纳秒（stock 口径）
    spot = tmp_path / "crypto" / "spot" / "klines" / "1h" / "BTCUSDT.parquet"
    stock = tmp_path / "stock" / "XSHG" / "klines" / "1d" / "600519.parquet"
    for path, stamps in ((spot, [us, us + 3_600_000_000]), (stock, [ns])):
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"timestamp": stamps}).to_parquet(path, index=False)

    monkeypatch.setattr(kline_storage_stats, "get_source_data_dir", lambda: tmp_path)
    stats = kline_storage_stats.get_kline_storage_stats()

    assert stats["bar_count"] == 3
    assert stats["symbols"] == 2
    assert stats["latest_at"] == datetime.fromtimestamp(ns / 1e9).isoformat()
    tables = {t["table"]: t for t in stats["tables"]}
    assert tables["crypto/spot"]["bar_count"] == 2
    assert tables["stock"]["symbols"] == 1
    assert tables["crypto/future"]["bar_count"] == 0
