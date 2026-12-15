"""通用股票/证券日线 parquet 存储。

路径目录（asset_dir）、时区与 market 名均由调用方传入；路径布局为：

    {source_data_dir}/{asset_dir}/{venue}/klines/{interval}/{raw_symbol}.parquet

- 文件即标的：venue 来自 `instrument_id` 后缀，文件名是 raw symbol；
- 列：`timestamp`(UTC 纳秒, int64) + open/high/low/close/volume/amount(float64) + source；
  读端按调用方传入的市场时区还原交易日；
- 写入是「读旧文件 → 合并去重（timestamp 保留新值）→ 临时文件 → 原子替换」，
  同一标的并发下载用进程内锁串行化；
- 不做 `_meta.json`：行数 / 日期区间从 parquet footer 现算（与加密 K 线池同一口径），
  避免 meta 与文件内容不一致。
"""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow.parquet as pq
from zoneinfo import ZoneInfo

from utils import get_source_data_dir

COLUMNS = ("timestamp", "open", "high", "low", "close", "volume", "amount", "source")
# 期货扩展列只由期货存储显式启用；若追加到通用股票列，全空列会被质量检查
# 当成股票缺失值，也会无谓重写所有股票 Parquet schema。
FUTURES_EXTRA_COLUMNS = ("open_interest", "settle", "pre_settle", "turnover")

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _root(base_dir: Path | None, asset_dir: str) -> Path:
    return (Path(base_dir) if base_dir else get_source_data_dir()) / asset_dir


def _split(instrument_id: str) -> tuple[str, str]:
    """`600519.XSHG` → (`XSHG`, `600519`)；`BRK.B.XNYS` → (`XNYS`, `BRK.B`)。

    用 rpartition 取最后一段为 venue：美股份额类 ticker 内部含点（BRK.B），
    partition 会误拆。cn_a 代码无内部点，rpartition 行为不变。
    """
    raw, _, venue = str(instrument_id).rpartition(".")
    if not raw or not venue:
        raise ValueError(f"非法 instrument_id: {instrument_id!r}（应为 SYMBOL.VENUE）")
    return venue, raw


def instrument_path(
    instrument_id: str,
    *,
    asset_dir: str,
    interval: str = "1d",
    base_dir: Path | None = None,
) -> Path:
    venue, raw = _split(instrument_id)
    return _root(base_dir, asset_dir) / venue / "klines" / interval / f"{raw}.parquet"


def _path_lock(path: Path) -> threading.Lock:
    key = str(path)
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _normalize_ns(values: pd.Series) -> pd.Series:
    """时间戳统一到纳秒（存量文件可能有 ms/us；按量级判，不按路径硬编）。"""
    ts = pd.to_numeric(values, errors="coerce")
    vmax = float(ts.max()) if len(ts) else 0.0
    if vmax and vmax < 1e14:
        ts = ts * 1_000_000  # ms
    elif vmax and vmax < 1e17:
        ts = ts * 1_000  # us
    return ts.round().astype("int64")


def read_bars(
    instrument_id: str,
    *,
    asset_dir: str,
    interval: str = "1d",
    base_dir: Path | None = None,
    columns: tuple[str, ...] = COLUMNS,
) -> pd.DataFrame:
    """读该标的全部日线；文件不存在返回空表（调用方按「没数据」处理）。"""
    path = instrument_path(instrument_id, asset_dir=asset_dir, interval=interval, base_dir=base_dir)
    if not path.exists():
        return pd.DataFrame(columns=list(columns))
    df = pd.read_parquet(path)
    if "timestamp" in df.columns:
        df["timestamp"] = _normalize_ns(df["timestamp"])
        df = df.sort_values("timestamp").reset_index(drop=True)
    return df


def save_bars(
    instrument_id: str,
    frame: pd.DataFrame,
    *,
    asset_dir: str,
    interval: str = "1d",
    base_dir: Path | None = None,
    columns: tuple[str, ...] = COLUMNS,
) -> int:
    """合并写入（按 timestamp 去重、保留新值），返回新增行数。

    `frame` 至少含 timestamp + OHLCV；`amount`/`source` 与 `columns` 中
    其余扩展列缺省留空。`columns` 必须包含通用基础列。
    """
    if frame is None or frame.empty:
        return 0
    path = instrument_path(instrument_id, asset_dir=asset_dir, interval=interval, base_dir=base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)

    incoming = frame.copy()
    incoming["timestamp"] = _normalize_ns(incoming["timestamp"])
    for col in columns:
        if col not in incoming.columns:
            incoming[col] = None
    # 上游（AKShare provider）给的是 Decimal：不转 float 会变成 object 列，
    # 与既有 float64 文件 concat 后 pyarrow 直接拒绝写入
    for col in ("open", "high", "low", "close", "volume", "amount", *FUTURES_EXTRA_COLUMNS):
        if col in columns:
            incoming[col] = pd.to_numeric(incoming[col], errors="coerce").astype("float64")
    incoming["source"] = incoming["source"].astype("string").fillna("")
    incoming = incoming[list(columns)]

    with _path_lock(path):
        if path.exists():
            existing = pd.read_parquet(path)
            existing["timestamp"] = _normalize_ns(existing["timestamp"])
            # 股票更新时移除早期误写入的全空期货列；不删除其他未知扩展列。
            if columns == COLUMNS:
                existing = existing.drop(columns=[col for col in FUTURES_EXTRA_COLUMNS if col in existing.columns])
            before = set(existing["timestamp"].tolist())
        else:
            existing = pd.DataFrame(columns=list(columns))
            before = set()

        # 先去重（keep="last" = 本次新值）再排序：sort_values 默认非稳定排序，
        # 先排后去重会让「保留最后一行」落在旧值上
        combined = (
            pd.concat([existing, incoming], ignore_index=True)
            .drop_duplicates(subset=["timestamp"], keep="last")
            .sort_values("timestamp")
            .reset_index(drop=True)
        )
        added = len(set(combined["timestamp"].tolist()) - before)
        # 即使没有新增交易日也要重写：同一天重下可能是修正值（close 变了），
        # 早退会把新值丢掉。单文件很小，重写成本可接受。
        # 临时文件 + 原子替换：中断不会留下半截 parquet
        temp = path.with_suffix(".parquet.tmp")
        combined.to_parquet(temp, engine="pyarrow", compression="snappy", index=False)
        os.replace(temp, path)
    return added


def list_instruments(
    *,
    asset_dir: str,
    interval: str = "1d",
    base_dir: Path | None = None,
    venues: tuple[str, ...] | None = None,
) -> list[str]:
    """已落盘的标的 instrument_id（按字母序）。

    `venues` 用于同一 asset_dir 下多个市场共存时按交易所过滤（如 stock 下的沪深京 vs 美股），
    不传则扫全部 venue 目录。
    """
    root = _root(base_dir, asset_dir)
    if not root.exists():
        return []
    if venues is None:
        venue_dirs = sorted(p for p in root.iterdir() if p.is_dir())
    else:
        venue_dirs = [root / venue for venue in sorted(venues) if (root / venue).is_dir()]
    out: list[str] = []
    for venue_dir in venue_dirs:
        kline_dir = venue_dir / "klines" / interval
        if not kline_dir.is_dir():
            continue
        for file in sorted(kline_dir.glob("*.parquet")):
            out.append(f"{file.stem}.{venue_dir.name}")
    return out


def trading_date(timestamp_ns: int, tz: ZoneInfo) -> str:
    """UTC 纳秒 → 交易日（指定市场时区）日期。"""
    return datetime.fromtimestamp(int(timestamp_ns) / 1_000_000_000, tz=UTC).astimezone(tz).date().isoformat()


def _file_stats(path: Path) -> dict[str, Any]:
    """footer 级统计：行数 + timestamp 列 min/max（不读整表）。"""
    pf = pq.ParquetFile(path)
    meta = pf.metadata
    rows = meta.num_rows
    index = pf.schema_arrow.get_field_index("timestamp")
    earliest = latest = None
    if index >= 0:
        for group_index in range(meta.num_row_groups):
            stats = meta.row_group(group_index).column(index).statistics
            if stats is None or stats.min is None:
                continue
            earliest = stats.min if earliest is None else min(earliest, stats.min)
            latest = stats.max if latest is None else max(latest, stats.max)
    return {"rows": rows, "earliest_ns": earliest, "latest_ns": latest, "bytes": path.stat().st_size}


def get_meta(
    instrument_id: str,
    *,
    asset_dir: str,
    market: str,
    tz: ZoneInfo,
    interval: str = "1d",
    base_dir: Path | None = None,
) -> dict[str, Any] | None:
    path = instrument_path(instrument_id, asset_dir=asset_dir, interval=interval, base_dir=base_dir)
    if not path.exists():
        return None
    stats = _file_stats(path)
    if not stats["rows"] or stats["earliest_ns"] is None:
        return None
    return {
        "symbol": instrument_id,
        "kind": "kline",
        "market": market,
        "earliest_date": trading_date(stats["earliest_ns"], tz),
        "latest_date": trading_date(stats["latest_ns"], tz),
        "total_rows": stats["rows"],
        "file_count": 1,
        "corrupt_dates": [],
        "updated_at": datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat(),
        "storage_type": "parquet",
        "bytes": stats["bytes"],
    }


def get_storage(
    *,
    asset_dir: str,
    tz: ZoneInfo,
    interval: str = "1d",
    base_dir: Path | None = None,
    venues: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """存储用量：parquet 文件总字节 + 行数 + 标的数（没有文件时全 0，不补假行）。

    `venues` 与 `list_instruments` 同义：同一 asset_dir 下按交易所过滤，避免 A 股与美股混算。
    """
    root = _root(base_dir, asset_dir)
    total_bytes = total_rows = 0
    symbols = 0
    earliest: int | None = None
    latest: int | None = None
    if root.exists():
        patterns = (
            [f"{venue}/klines/{interval}/*.parquet" for venue in venues]
            if venues is not None
            else [f"*/klines/{interval}/*.parquet"]
        )
        for pattern in patterns:
            for path in root.glob(pattern):
                stats = _file_stats(path)
                total_bytes += stats["bytes"]
                total_rows += stats["rows"]
                symbols += 1
                if stats["earliest_ns"] is not None:
                    earliest = stats["earliest_ns"] if earliest is None else min(earliest, stats["earliest_ns"])
                    latest = stats["latest_ns"] if latest is None else max(latest, stats["latest_ns"])
    return {
        "storage": [{"kind": "kline", "bytes": total_bytes}] if total_bytes else [],
        "total_bytes": total_bytes,
        "watermarks": (
            [
                {
                    "kind": "kline",
                    "symbol_count": symbols,
                    "total_rows": total_rows,
                    "earliest_date": trading_date(earliest, tz),
                    "latest_date": trading_date(latest, tz),
                    "storage_type": "parquet",
                }
            ]
            if total_rows and earliest is not None
            else []
        ),
    }
