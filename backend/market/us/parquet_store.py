"""美股日线 parquet 存储（qfq 前复权）；通用实现见 market.common.parquet_bars。

路径：{data}/source/stock/{venue}/klines/1d/{ticker}.parquet（与 cn_a 共用 asset_dir=stock，venue 区分）。
保留 get_source_data_dir 模块级导入作为测试 patch 点（与 cn_a 同）。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from market.common import parquet_bars
from market.us.calendar import US_TZ, us_trading_date
from utils import get_source_data_dir  # 本模块属性保留为测试 patch 点

INTERVAL = "1d"
_ASSET_DIR = "stock"
_MARKET = "us"
#: 本市场占用的 venue 目录：与 A 股共用 asset_dir=stock，统计时必须按 venue 过滤
_VENUES: tuple[str, ...] = ("XNYS", "XNAS")


def _base(base_dir: Path | None) -> Path:
    return Path(base_dir) if base_dir is not None else Path(get_source_data_dir())


def instrument_path(instrument_id: str, interval: str = INTERVAL, base_dir: Path | None = None) -> Path:
    return parquet_bars.instrument_path(
        instrument_id, asset_dir=_ASSET_DIR, interval=interval, base_dir=_base(base_dir)
    )


def read_bars(instrument_id: str, interval: str = INTERVAL, base_dir: Path | None = None) -> pd.DataFrame:
    return parquet_bars.read_bars(instrument_id, asset_dir=_ASSET_DIR, interval=interval, base_dir=_base(base_dir))


def save_bars(instrument_id: str, frame: pd.DataFrame, interval: str = INTERVAL, base_dir: Path | None = None) -> int:
    return parquet_bars.save_bars(
        instrument_id, frame, asset_dir=_ASSET_DIR, interval=interval, base_dir=_base(base_dir)
    )


def list_instruments(interval: str = INTERVAL, base_dir: Path | None = None) -> list[str]:
    return parquet_bars.list_instruments(
        asset_dir=_ASSET_DIR, interval=interval, base_dir=_base(base_dir), venues=_VENUES
    )


def trading_date(timestamp_ns: int) -> str:
    return us_trading_date(timestamp_ns)


def get_meta(instrument_id: str, interval: str = INTERVAL, base_dir: Path | None = None) -> dict | None:
    return parquet_bars.get_meta(
        instrument_id, asset_dir=_ASSET_DIR, market=_MARKET, tz=US_TZ, interval=interval, base_dir=_base(base_dir)
    )


def get_storage(interval: str = INTERVAL, base_dir: Path | None = None) -> dict:
    return parquet_bars.get_storage(
        asset_dir=_ASSET_DIR, tz=US_TZ, interval=interval, base_dir=_base(base_dir), venues=_VENUES
    )
