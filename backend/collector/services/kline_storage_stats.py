"""本地 K 线 parquet 存储读数（首页「行情数据源」行）。

只统计真实文件：crypto spot/future 与 stock 的 parquet footer；不猜、不缓存
到 DB。调用方自带 60s 缓存，这里每次全量扫描（当前几十个文件、几十 MB）。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from utils import get_source_data_dir
from utils.parquet_layout import crypto_kline_files
from utils.timestamp_utils import to_nanoseconds

# 逻辑表名 → 市场；crypto 走 Venue 分区遍历（含旧布局兜底），stock 自带 Venue 段
_CRYPTO_MARKETS = {"crypto/spot": "spot", "crypto/future": "future"}
_STOCK_ROOT = ("stock",)


def _scan(files: list[Path]) -> tuple[int, set[str], int | None]:
    rows = 0
    symbols: set[str] = set()
    latest_ns: int | None = None
    for path in files:
        table = pq.read_table(path, columns=["timestamp"])
        rows += table.num_rows
        if table.num_rows == 0:
            continue
        symbols.add(path.stem)
        # 同一文件内时间戳单位一致，取原始最大值后只换算一次
        newest = to_nanoseconds(max(value for value in table.column("timestamp").to_pylist() if value is not None))
        latest_ns = newest if latest_ns is None else max(latest_ns, newest)
    return rows, symbols, latest_ns


def _files_under(root: Path) -> list[Path]:
    """兼容 crypto 的 `klines/{interval}/*.parquet` 与 stock 的 `{venue}/klines/1d/*.parquet`。"""
    if not root.exists():
        return []
    return [p for p in root.rglob("*.parquet") if p.is_file()]


def get_kline_storage_stats() -> dict[str, Any]:
    source = get_source_data_dir()
    tables: list[dict[str, Any]] = []
    latest_ns: int | None = None
    scans = {name: crypto_kline_files(source, market) for name, market in _CRYPTO_MARKETS.items()}
    scans["stock"] = _files_under(source.joinpath(*_STOCK_ROOT))
    for name, files in scans.items():
        rows, symbols, newest = _scan(files)
        tables.append(
            {
                "table": name,
                "bar_count": rows,
                "symbols": len(symbols),
                "latest_ts": newest,
            }
        )
        if newest is not None:
            latest_ns = newest if latest_ns is None else max(latest_ns, newest)

    return {
        "bar_count": sum(t["bar_count"] for t in tables),
        "symbols": sum(t["symbols"] for t in tables),
        "latest_at": datetime.fromtimestamp(latest_ns / 1e9).isoformat() if latest_ns else None,
        "tables": tables,
        "timestamp": datetime.now().isoformat(),
    }
