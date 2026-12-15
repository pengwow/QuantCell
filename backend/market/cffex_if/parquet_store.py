"""CFFEX IF 官方日线 Parquet：futures/CFFEX/klines/1d/{raw}.parquet。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from zoneinfo import ZoneInfo

from market.common import parquet_bars
from utils import get_source_data_dir

COLUMNS = (*parquet_bars.COLUMNS, *parquet_bars.FUTURES_EXTRA_COLUMNS)
INTERVAL = "1d"
MARKET_TZ = ZoneInfo("Asia/Shanghai")
_ASSET_DIR = "futures"
_MARKET = "cffex_if"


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


def get_meta(instrument_id: str, interval: str = INTERVAL, base_dir: Path | None = None) -> dict | None:
    return parquet_bars.get_meta(
        instrument_id,
        asset_dir=_ASSET_DIR,
        market=_MARKET,
        tz=MARKET_TZ,
        interval=interval,
        base_dir=_base(base_dir),
    )
