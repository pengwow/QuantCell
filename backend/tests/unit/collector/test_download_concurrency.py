"""下载链路并发化单测：日期层 / symbol 层 / interval 与归档层 / 参数穿透"""

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from collector.utils.task_manager import task_manager
from exchange.base import BaseCollector
from exchange.binance.downloader import BinanceDownloader


def _make_downloader(tmp_path: Path, max_workers: int) -> BinanceDownloader:
    return BinanceDownloader(
        save_dir=tmp_path,
        candle_type="spot",
        start="2024-01-01",
        end="2024-01-10",
        interval="1d",
        max_workers=max_workers,
        symbols=["BTCUSDT"],
        mode="inc",
    )


class TestDownloadDailyKlinesConcurrency:
    """日期层：Semaphore 并发 + gather 保序 + 进度单调 + T+1 跳过"""

    def _install_fake_klines(self, monkeypatch, holder: dict):
        """替换 get_daily_klines 为受控异步假实现，记录并发峰值与调用"""
        in_flight = {"n": 0}

        async def fake_get_daily_klines(self, symbol, timeframe, date):
            in_flight["n"] += 1
            holder["peak"] = max(holder.get("peak", 0), in_flight["n"])
            holder.setdefault("calls", []).append(date)
            await asyncio.sleep(0.05)
            in_flight["n"] -= 1
            # open_time 用 YYYYMMDD 整数，天然按日期可比大小
            return pd.DataFrame({"open_time": [int(date.replace("-", ""))], "close": [1.0]})

        monkeypatch.setattr(BinanceDownloader, "get_daily_klines", fake_get_daily_klines)

    def test_concurrent_peak_and_order(self, tmp_path, monkeypatch):
        holder: dict = {}
        self._install_fake_klines(monkeypatch, holder)
        dl = _make_downloader(tmp_path, max_workers=4)
        progress: list[int] = []

        df = asyncio.run(
            dl.download_daily_klines(
                "BTCUSDT",
                "1d",
                "2024-01-01",
                "2024-01-10",
                lambda s, c, t, st: progress.append(c),
            )
        )

        assert len(df) == 10
        assert progress == list(range(1, 11))  # 进度单调递增且完备
        assert holder["peak"] >= 2  # 确实并发了
        assert holder["peak"] <= 4  # 不超过上限
        assert df["open_time"].tolist() == sorted(df["open_time"].tolist())  # gather 保序

    def test_t_plus_one_archive_skipped(self, tmp_path, monkeypatch):
        holder: dict = {}
        self._install_fake_klines(monkeypatch, holder)
        tomorrow = (datetime.now(UTC).date() + timedelta(days=1)).strftime("%Y-%m-%d")
        dl = _make_downloader(tmp_path, max_workers=4)
        progress: list[int] = []

        df = asyncio.run(
            dl.download_daily_klines(
                "BTCUSDT",
                "1d",
                tomorrow,
                tomorrow,
                lambda s, c, t, st: progress.append(c),
            )
        )

        assert holder.get("calls", []) == []  # 未发出下载请求
        assert progress == [1]  # 进度仍照常推进
        assert df.empty


def test_task_manager_update_progress_thread_safe():
    """16 线程并发更新进度不炸不丢（update_progress 内含 DB 写与 WS 广播）"""
    task_id = task_manager.create_task(
        task_type="unit_test",
        exchange="binance",
        start="2024-01-01",
        end="2024-01-02",
        interval="1d",
        max_workers=4,
        candle_type="spot",
        symbols=["BTCUSDT"],
        save_dir=None,
        data_type="kline",
        market="spot",
    )

    def update(i: int) -> bool:
        return task_manager.update_progress(
            task_id=task_id,
            current=f"S{i}",
            completed=i,
            total=64,
            status=f"t{i}",
            symbol_progress=float(i),
            interval="1d",
        )

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(update, range(64)))

    assert all(results)


class _StubCollector(BaseCollector):
    """最小可实现 collector：验证 collect_data 的 threading 并发与计数语义"""

    def __init__(self, tmp_path: Path, symbol_count: int, max_workers: int):
        self._symbols = [f"S{i}" for i in range(symbol_count)]
        super().__init__(
            save_dir=tmp_path,
            start="2024-01-01",
            end="2024-01-02",
            interval="1d",
            max_workers=max_workers,
            max_collector_count=1,
            mode="inc",
        )

    def get_instrument_list(self):
        return self._symbols

    def normalize_symbol(self, symbol: str):
        return symbol

    def get_data(self, symbol, interval, start_datetime, end_datetime, progress_callback=None):
        raise NotImplementedError

    def _simple_collector(self, symbol: str, progress_callback=None):
        time.sleep(0.1)  # 模拟 I/O
        return self.NORMAL_FLAG


class TestCollectDataThreading:
    """symbol 层：threading 并发、计数器留在主进程、失败统计不丢"""

    def test_threads_concurrent_and_counters(self, tmp_path):
        c = _StubCollector(tmp_path, symbol_count=6, max_workers=3)
        holder = {"in_flight": 0, "peak": 0}
        lock = threading.Lock()
        orig = c._simple_collector

        def wrap(symbol, progress_callback=None):
            with lock:
                holder["in_flight"] += 1
                holder["peak"] = max(holder["peak"], holder["in_flight"])
            try:
                return orig(symbol, progress_callback)
            finally:
                with lock:
                    holder["in_flight"] -= 1

        c._simple_collector = wrap
        errors = c.collect_data()

        assert errors == []  # 无失败：loky 下计数器丢子进程会出错，threading 应正确
        assert holder["peak"] >= 2  # 并发确实发生

    def test_failed_symbols_counted(self, tmp_path):
        c = _StubCollector(tmp_path, symbol_count=4, max_workers=2)

        def flaky(symbol, progress_callback=None):
            time.sleep(0.01)
            return "FAILED" if symbol in ("S0", "S2") else c.NORMAL_FLAG

        c._simple_collector = flaky
        errors = c.collect_data()

        assert sorted(errors) == ["S0", "S2"]  # 失败符号完整回收


def _crypto_items(*specs):
    """(instrument_id, venue, raw, class) → CollectionInstrument 列表（不走 DB）。"""
    from collector.services.instrument_resolver import CollectionInstrument

    return [
        CollectionInstrument(
            instrument_id=instrument_id,
            asset_class="crypto",
            instrument_class=instrument_class,
            venue=venue,
            raw_symbol=raw,
        )
        for instrument_id, venue, raw, instrument_class in specs
    ]


def test_kline_intervals_parallel_and_param_passthrough(monkeypatch):
    """多 interval 并行 + max_workers 穿透到 GetData（此前写死 1 被无视）"""
    import collector.services.data_service as ds
    from collector.schemas.data import DownloadCryptoRequest

    class FakeTaskManager:
        def __init__(self):
            self.updates = []

        def update_progress(self, **kw):
            self.updates.append(kw)
            return True

    class FakeGetData:
        instances = []
        in_flight = {"n": 0}
        peak = 0

        def __init__(self, **kw):
            self.kw = kw
            FakeGetData.instances.append(self)
            assert kw["max_workers"] == 4  # 参数穿透断言

        def run(self, progress_callback=None, **_):
            FakeGetData.in_flight["n"] += 1
            FakeGetData.peak = max(FakeGetData.peak, FakeGetData.in_flight["n"])
            time.sleep(0.15)
            FakeGetData.in_flight["n"] -= 1

    fake_tm = FakeTaskManager()
    monkeypatch.setattr(ds, "GetData", FakeGetData)
    monkeypatch.setattr(ds, "task_manager", fake_tm)

    FakeGetData.instances = []
    FakeGetData.in_flight = {"n": 0}
    FakeGetData.peak = 0

    req = DownloadCryptoRequest(
        instrument_ids=["BTCUSDT.BINANCE", "ETHUSDT.BINANCE"],
        interval=["1h", "4h"],
        start="2024-01-01",
        end="2024-01-02",
        max_workers=4,
    )
    items = _crypto_items(
        ("BTCUSDT.BINANCE", "BINANCE", "BTCUSDT", "spot"),
        ("ETHUSDT.BINANCE", "BINANCE", "ETHUSDT", "spot"),
    )
    ds.DataService()._async_download_kline("t1", req, items)

    assert len(FakeGetData.instances) == 2
    assert FakeGetData.peak >= 2  # 两个 interval 并行
    assert fake_tm.updates  # 进度有推送


def test_kline_single_interval_still_works(monkeypatch):
    """单 interval 回归：不并发但也正常完成"""
    import collector.services.data_service as ds
    from collector.schemas.data import DownloadCryptoRequest

    class FakeTaskManager:
        def update_progress(self, **kw):
            return True

    class FakeGetData:
        def __init__(self, **kw):
            self.kw = kw

        def run(self, progress_callback=None, **_):
            progress_callback("BTCUSDT", 10, 10, 0, status="completed") if progress_callback else None

    monkeypatch.setattr(ds, "GetData", FakeGetData)
    monkeypatch.setattr(ds, "task_manager", FakeTaskManager())

    req = DownloadCryptoRequest(
        instrument_ids=["BTCUSDT.BINANCE"],
        interval=["1h"],
        start="2024-01-01",
        end="2024-01-02",
    )
    items = _crypto_items(("BTCUSDT.BINANCE", "BINANCE", "BTCUSDT", "spot"))
    ds.DataService()._async_download_kline("t2", req, items)  # 不抛异常即过


def test_archive_symbols_parallel_and_failures_isolated(monkeypatch):
    """归档 per-symbol 并行；单 symbol 失败不阻断其余；全部失败抛 RuntimeError"""
    import collector.services.data_collector as dc
    import collector.services.data_service as ds
    from collector.schemas.data import DownloadCryptoRequest

    class FakeTaskManager:
        def __init__(self):
            self.updates = []

        def update_progress(self, **kw):
            self.updates.append(kw)
            return True

    class FakeDataCollector:
        in_flight = {"n": 0}
        peak = 0

        def collect(self, *, data_type, market, symbols, intervals, start, end):
            FakeDataCollector.in_flight["n"] += 1
            FakeDataCollector.peak = max(FakeDataCollector.peak, FakeDataCollector.in_flight["n"])
            time.sleep(0.1)
            FakeDataCollector.in_flight["n"] -= 1
            # 实现按 per-symbol 单元素列表调 collect, 失败判断要按单 symbol 匹配
            if symbols[0].startswith("FAIL"):
                raise RuntimeError("boom")

    fake_tm = FakeTaskManager()
    monkeypatch.setattr(dc, "DataCollector", FakeDataCollector)
    monkeypatch.setattr(ds, "task_manager", fake_tm)

    FakeDataCollector.in_flight = {"n": 0}
    FakeDataCollector.peak = 0

    # 部分失败：其余 symbol 仍要完成
    req = DownloadCryptoRequest(
        instrument_ids=["OK1.BINANCE", "FAILSYM.BINANCE", "OK2.BINANCE"],
        interval=[],
        start="2024-01-01",
        end="2024-01-02",
        data_type="aggTrades",
    )
    items = _crypto_items(
        ("OK1.BINANCE", "BINANCE", "OK1", "spot"),
        ("FAILSYM.BINANCE", "BINANCE", "FAILSYM", "spot"),
        ("OK2.BINANCE", "BINANCE", "OK2", "spot"),
    )
    ds.DataService()._async_download_other("t3", req, items)

    assert FakeDataCollector.peak >= 2  # 并行发生
    final = [u for u in fake_tm.updates if u["current"] == "完成"]
    assert final and "失败: FAILSYM" in final[-1]["status"]
    assert any(u["current"] == "OK1.BINANCE" and "下载完成" in u["status"] for u in fake_tm.updates)

    # 子任务行必须是 per-symbol 坐标(1/1)，不能把任务级累计值写进 symbol 明细行，
    # 否则前端聚合出"状态已完成但总进度 66.7%"的假象（历史上真实踩坑）
    ok1_row = next(u for u in fake_tm.updates if u["current"] == "OK1.BINANCE" and "下载完成" in u["status"])
    assert (ok1_row["completed"], ok1_row["total"]) == (1, 1)

    # 全部失败：抛 RuntimeError 交给外层 fail_task
    req_all_fail = DownloadCryptoRequest(
        instrument_ids=["FAILSYM.BINANCE", "FAILSYM2.BINANCE"],
        interval=[],
        start="2024-01-01",
        end="2024-01-02",
        data_type="aggTrades",
    )
    fail_items = _crypto_items(
        ("FAILSYM.BINANCE", "BINANCE", "FAILSYM", "spot"),
        ("FAILSYM2.BINANCE", "BINANCE", "FAILSYM2", "spot"),
    )
    with pytest.raises(RuntimeError):
        ds.DataService()._async_download_other("t4", req_all_fail, fail_items)
