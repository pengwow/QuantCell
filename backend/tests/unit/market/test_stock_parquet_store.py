"""A 股 parquet 存储：幂等合并、去重保留新值、footer 统计与原子替换。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest

from market.cn_a import parquet_store

INSTRUMENT = "600519.XSHG"


@pytest.fixture()
def root(tmp_path):
    return tmp_path


def _ts(day: str) -> int:
    return int(datetime.fromisoformat(f"{day}T00:00:00+08:00").timestamp() * 1_000_000_000)


def _frame(day: str, close: float) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "timestamp": _ts(day),
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "volume": 1000,
                "amount": 1000 * close,
                "source": "akshare_tx",
            }
        ]
    )


def test_save_is_idempotent_and_keeps_latest(root):
    added = parquet_store.save_bars(INSTRUMENT, _frame("2026-11-02", 100), base_dir=root)
    assert added == 1

    # 同一天重下：不算新增，值被新值覆盖
    added = parquet_store.save_bars(INSTRUMENT, _frame("2026-11-02", 111), base_dir=root)
    assert added == 0

    frame = parquet_store.read_bars(INSTRUMENT, base_dir=root)
    assert len(frame) == 1
    assert float(frame.iloc[0]["close"]) == 111.0
    assert parquet_store.trading_date(int(frame.iloc[0]["timestamp"])) == "2026-11-02"


def test_merges_and_sorts(root):
    parquet_store.save_bars(INSTRUMENT, _frame("2026-11-03", 103), base_dir=root)
    parquet_store.save_bars(INSTRUMENT, _frame("2026-11-02", 102), base_dir=root)

    frame = parquet_store.read_bars(INSTRUMENT, base_dir=root)
    assert [parquet_store.trading_date(int(v)) for v in frame["timestamp"]] == ["2026-11-02", "2026-11-03"]


def test_meta_and_storage_from_footer(root):
    parquet_store.save_bars(INSTRUMENT, _frame("2026-11-02", 100), base_dir=root)
    parquet_store.save_bars(INSTRUMENT, _frame("2026-11-10", 110), base_dir=root)
    parquet_store.save_bars("300750.XSHE", _frame("2026-11-02", 200), base_dir=root)

    meta = parquet_store.get_meta(INSTRUMENT, base_dir=root)
    assert meta is not None
    assert meta["total_rows"] == 2
    assert meta["file_count"] == 1
    assert meta["earliest_date"] == "2026-11-02"
    assert meta["latest_date"] == "2026-11-10"
    assert meta["storage_type"] == "parquet"

    storage = parquet_store.get_storage(base_dir=root)
    assert storage["total_bytes"] > 0
    assert storage["watermarks"][0]["symbol_count"] == 2
    assert storage["watermarks"][0]["total_rows"] == 3


def test_decimal_input_after_float_file(root):
    """回归：provider 传 Decimal 行时，与既有 float64 文件合并不能变成 object 列。"""
    from decimal import Decimal

    parquet_store.save_bars(INSTRUMENT, _frame("2026-11-02", 100), base_dir=root)
    decimal_frame = pd.DataFrame(
        [
            {
                "timestamp": _ts("2026-11-03"),
                "open": Decimal("101.5"),
                "high": Decimal("102.5"),
                "low": Decimal("100.5"),
                "close": Decimal("102"),
                "volume": Decimal(2000),
                "amount": Decimal(204000),
                "source": "akshare_tx",
            }
        ]
    )
    assert parquet_store.save_bars(INSTRUMENT, decimal_frame, base_dir=root) == 1

    frame = parquet_store.read_bars(INSTRUMENT, base_dir=root)
    assert len(frame) == 2
    assert frame["open"].dtype == "float64"
    assert float(frame.iloc[1]["close"]) == 102.0


def test_missing_file_is_empty_not_error(root):
    frame = parquet_store.read_bars(INSTRUMENT, base_dir=root)
    assert frame.empty
    assert parquet_store.get_meta(INSTRUMENT, base_dir=root) is None


def test_no_temp_file_left_behind(root):
    parquet_store.save_bars(INSTRUMENT, _frame("2026-11-02", 100), base_dir=root)
    path = parquet_store.instrument_path(INSTRUMENT, base_dir=root)
    assert path.exists()
    assert list(Path(path.parent).glob("*.tmp")) == []
