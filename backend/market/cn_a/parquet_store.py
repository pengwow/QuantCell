"""A 股日线 parquet 存储（raw 不复权）；通用实现见 market.common.parquet_bars。

路径布局与「数据管理」页一致：{data}/source/stock/{venue}/klines/1d/{code}.parquet

本模块保留 get_source_data_dir 的模块级导入与原有公开签名，既是 cn_a 的固定配置层，
也是测试 monkeypatch 的稳定目标（conftest 替换本模块的 get_source_data_dir）。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from zoneinfo import ZoneInfo

from market.common import parquet_bars
from utils import get_source_data_dir  # 本模块属性保留为测试 patch 点

INTERVAL = "1d"
MARKET_TZ = ZoneInfo("Asia/Shanghai")
COLUMNS = parquet_bars.COLUMNS
_ASSET_DIR = "stock"
_MARKET = "cn_a"
#: 本市场占用的 venue 目录：A 股与美股共用 asset_dir=stock，统计时必须按 venue 过滤
_VENUES: tuple[str, ...] = ("XSHG", "XSHE", "BJSE")


def _base(base_dir: Path | None) -> Path:
    """每个公开入口都在本模块内解析 source data dir，确保 patch 本模块名字生效。"""
    return Path(base_dir) if base_dir is not None else Path(get_source_data_dir())


def instrument_path(instrument_id: str, interval: str = INTERVAL, base_dir: Path | None = None) -> Path:
    return parquet_bars.instrument_path(
        instrument_id,
        asset_dir=_ASSET_DIR,
        interval=interval,
        base_dir=_base(base_dir),
    )


def read_bars(instrument_id: str, interval: str = INTERVAL, base_dir: Path | None = None) -> pd.DataFrame:
    return parquet_bars.read_bars(
        instrument_id,
        asset_dir=_ASSET_DIR,
        interval=interval,
        base_dir=_base(base_dir),
    )


def save_bars(
    instrument_id: str,
    frame: pd.DataFrame,
    interval: str = INTERVAL,
    base_dir: Path | None = None,
) -> int:
    return parquet_bars.save_bars(
        instrument_id,
        frame,
        asset_dir=_ASSET_DIR,
        interval=interval,
        base_dir=_base(base_dir),
    )


def list_instruments(interval: str = INTERVAL, base_dir: Path | None = None) -> list[str]:
    return parquet_bars.list_instruments(
        asset_dir=_ASSET_DIR,
        interval=interval,
        base_dir=_base(base_dir),
        venues=_VENUES,
    )


def trading_date(timestamp_ns: int) -> str:
    return parquet_bars.trading_date(timestamp_ns, MARKET_TZ)


def get_meta(
    instrument_id: str,
    interval: str = INTERVAL,
    base_dir: Path | None = None,
) -> dict | None:
    return parquet_bars.get_meta(
        instrument_id,
        asset_dir=_ASSET_DIR,
        market=_MARKET,
        tz=MARKET_TZ,
        interval=interval,
        base_dir=_base(base_dir),
    )


def get_storage(interval: str = INTERVAL, base_dir: Path | None = None) -> dict:
    return parquet_bars.get_storage(
        asset_dir=_ASSET_DIR,
        tz=MARKET_TZ,
        interval=interval,
        base_dir=_base(base_dir),
        venues=_VENUES,
    )
