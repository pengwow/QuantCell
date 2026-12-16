"""商品期货 / 全期货 parquet 读写。

合约日线与 CFFEX 共用布局 ``futures/{venue}/klines/1d/{raw}.parquet``；
主力连续另存 ``futures/{venue}/main/{product}.parquet``（不伪装成具体合约）。
存储层实现仍复用 ``market.common.parquet_bars``，本模块只做路径与列口径。
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from market.common import parquet_bars
from utils import get_source_data_dir

from .share import ALL_FUTURES_VENUES

COLUMNS = (*parquet_bars.COLUMNS, *parquet_bars.FUTURES_EXTRA_COLUMNS)
MAIN_COLUMNS = (*COLUMNS, "contract", "roll_flag")
INTERVAL = "1d"
MARKET_TZ = ZoneInfo("Asia/Shanghai")
_ASSET_DIR = "futures"


def _base(base_dir: Path | None) -> Path:
    return Path(base_dir) if base_dir is not None else Path(get_source_data_dir())


def instrument_path(instrument_id: str, interval: str = INTERVAL, base_dir: Path | None = None) -> Path:
    return parquet_bars.instrument_path(
        instrument_id, asset_dir=_ASSET_DIR, interval=interval, base_dir=_base(base_dir)
    )


def read_bars(instrument_id: str, interval: str = INTERVAL, base_dir: Path | None = None) -> pd.DataFrame:
    return parquet_bars.read_bars(
        instrument_id, asset_dir=_ASSET_DIR, interval=interval, base_dir=_base(base_dir), columns=COLUMNS
    )


def save_bars(instrument_id: str, frame: pd.DataFrame, interval: str = INTERVAL, base_dir: Path | None = None) -> int:
    return parquet_bars.save_bars(
        instrument_id,
        frame,
        asset_dir=_ASSET_DIR,
        interval=interval,
        base_dir=_base(base_dir),
        columns=COLUMNS,
    )


def ns_to_trade_date(timestamp_ns: int) -> str:
    return parquet_bars.trading_date(timestamp_ns, MARKET_TZ)


def day_to_ns(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=MARKET_TZ).timestamp() * 1_000_000_000)


def get_meta(instrument_id: str, interval: str = INTERVAL, base_dir: Path | None = None) -> dict | None:
    return parquet_bars.get_meta(
        instrument_id,
        asset_dir=_ASSET_DIR,
        market="futures",
        tz=MARKET_TZ,
        interval=interval,
        base_dir=_base(base_dir),
    )


def list_instruments(
    interval: str = INTERVAL,
    base_dir: Path | None = None,
    venues: tuple[str, ...] = ALL_FUTURES_VENUES,
) -> list[str]:
    return parquet_bars.list_instruments(
        asset_dir=_ASSET_DIR, interval=interval, base_dir=_base(base_dir), venues=venues
    )


def get_storage(
    interval: str = INTERVAL,
    base_dir: Path | None = None,
    venues: tuple[str, ...] = ALL_FUTURES_VENUES,
) -> dict:
    return parquet_bars.get_storage(
        asset_dir=_ASSET_DIR, tz=MARKET_TZ, interval=interval, base_dir=_base(base_dir), venues=venues
    )


# =================== 主力连续 ===================


def main_path(venue: str, product: str, base_dir: Path | None = None) -> Path:
    return _base(base_dir) / _ASSET_DIR / str(venue).upper() / "main" / f"{str(product).lower()}.parquet"


def read_main_series(venue: str, product: str, base_dir: Path | None = None) -> pd.DataFrame:
    path = main_path(venue, product, base_dir)
    if not path.exists():
        return pd.DataFrame(columns=list(MAIN_COLUMNS))
    frame = pd.read_parquet(path)
    if "timestamp" in frame.columns:
        frame["timestamp"] = parquet_bars._normalize_ns(frame["timestamp"])
        frame = frame.sort_values("timestamp").reset_index(drop=True)
    return frame


def save_main_series(venue: str, product: str, frame: pd.DataFrame, base_dir: Path | None = None) -> int:
    """整表重写主力连续（临时文件 + 原子替换），返回写入行数。"""
    if frame is None or frame.empty:
        return 0
    path = main_path(venue, product, base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    incoming = frame.copy()
    incoming["timestamp"] = parquet_bars._normalize_ns(incoming["timestamp"])
    for column in MAIN_COLUMNS:
        if column not in incoming.columns:
            incoming[column] = None
    for column in ("open", "high", "low", "close", "volume", "amount", *parquet_bars.FUTURES_EXTRA_COLUMNS):
        incoming[column] = pd.to_numeric(incoming[column], errors="coerce").astype("float64")
    incoming["roll_flag"] = pd.to_numeric(incoming["roll_flag"], errors="coerce").fillna(0).astype("int64")
    incoming["source"] = incoming["source"].astype("string").fillna("")
    incoming["contract"] = incoming["contract"].astype("string").fillna("")
    incoming = incoming[list(MAIN_COLUMNS)].sort_values("timestamp").reset_index(drop=True)
    temp = path.with_suffix(".parquet.tmp")
    incoming.to_parquet(temp, engine="pyarrow", compression="snappy", index=False)
    os.replace(temp, path)
    return len(incoming)


def list_main_series(venue: str | None = None, base_dir: Path | None = None) -> list[dict[str, str]]:
    """已生成的主力连续序列；``venue`` 为空时扫六所。"""
    root = _base(base_dir) / _ASSET_DIR
    venues = (str(venue).strip().upper(),) if venue else ALL_FUTURES_VENUES
    items: list[dict[str, str]] = []
    for name in venues:
        directory = root / name / "main"
        if not directory.is_dir():
            continue
        for file in sorted(directory.glob("*.parquet")):
            items.append({"venue": name, "product": file.stem, "main_id": f"{file.stem}.{name}"})
    return items
