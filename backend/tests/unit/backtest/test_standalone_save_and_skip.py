"""standalone_downloader skip 检查口径自检。

历史 bug：_check_data_exists 用毫秒整型过滤纳秒列恒为 False → 已存在天数
重复下载；且检查目标应是回测实际读取的 source Parquet。落库副本已随
SQLite K 线表退役删除，这里只守护 parquet 口径。
"""

from datetime import datetime

import pandas as pd

from backtest.standalone_downloader import StandaloneDataDownloader

SIMPLE_TS_COL = 96  # 15m * 96 = 一整天


def _day_ns(date: str) -> list[int]:
    day = datetime.strptime(date, "%Y-%m-%d")
    return [int((day + pd.Timedelta(minutes=15) * i).timestamp() * 1_000_000_000) for i in range(SIMPLE_TS_COL)]


def test_check_data_exists_reads_source_parquet(tmp_path, monkeypatch):
    monkeypatch.setattr("utils.data_utils.get_source_data_dir", lambda: tmp_path)
    downloader = StandaloneDataDownloader()

    assert downloader._check_data_exists("ETHUSDT", "15m", "2026-05-01", "spot") is False

    file_path = tmp_path / "crypto" / "spot" / "klines" / "15m" / "ETHUSDT.parquet"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"timestamp": _day_ns("2026-05-01")}).to_parquet(file_path, index=False)

    assert downloader._check_data_exists("ETHUSDT", "15m", "2026-05-01", "spot") is True
    assert downloader._check_data_exists("ETHUSDT", "15m", "2026-05-02", "spot") is False


def test_check_data_exists_um_maps_to_future(tmp_path, monkeypatch):
    monkeypatch.setattr("utils.data_utils.get_source_data_dir", lambda: tmp_path)
    downloader = StandaloneDataDownloader()

    file_path = tmp_path / "crypto" / "future" / "klines" / "15m" / "ETHUSDT.parquet"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"timestamp": _day_ns("2026-05-01")}).to_parquet(file_path, index=False)

    assert downloader._check_data_exists("ETHUSDT", "15m", "2026-05-01", "um") is True
