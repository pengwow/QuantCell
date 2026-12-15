"""美股采集适配器单测：能力校验 / 单只失败不中断 / 全历史窗口 / 协作式取消。"""

from __future__ import annotations

import pytest

from collector.services import us_collection


class _FakeSession:
    """替身 session：run 循环只用到 commit。"""

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def commit(self):
        return None


class _FakeManager:
    def __init__(self, cancel_after: int | None = None):
        self.started: str | None = None
        self.completed: str | None = None
        self.failed: str | None = None
        self.progress: list[tuple] = []
        self._calls = 0
        self._cancel_after = cancel_after

    def start_task(self, task_id):
        self.started = task_id
        return True

    def update_progress(self, task_id, **kwargs):
        self.progress.append((kwargs["completed"], kwargs["failed"]))
        self._calls += 1
        return True

    def complete_task(self, task_id):
        self.completed = task_id
        return True

    def fail_task(self, task_id, message):
        self.failed = message
        return True

    def is_cancelled(self, task_id):
        return self._cancel_after is not None and self._calls >= self._cancel_after


@pytest.fixture()
def quiet(monkeypatch):
    """跳过代理设置与真实 session（网络/DB 都不碰）。"""
    monkeypatch.setattr(us_collection, "apply_akshare_proxy", lambda: None)
    monkeypatch.setattr(us_collection, "SessionLocal", _FakeSession)
    monkeypatch.setattr(us_collection, "clear_summary_cache", lambda: None)


def test_validate_us_request_rejects_window_and_inc():
    with pytest.raises(us_collection.UsAdapterNotReady):
        us_collection.validate_us_request(data_type="kline", intervals=["1d"], has_window=True, mode="full")
    with pytest.raises(us_collection.UsAdapterNotReady):
        us_collection.validate_us_request(data_type="kline", intervals=["1d"], has_window=False, mode="inc")
    with pytest.raises(us_collection.UsAdapterNotReady):
        us_collection.validate_us_request(data_type="aggTrades", intervals=[], has_window=False, mode="full")
    with pytest.raises(us_collection.UsAdapterNotReady):
        us_collection.validate_us_request(data_type="kline", intervals=["1m"], has_window=False, mode="full")


def test_validate_us_request_accepts_full_daily():
    assert us_collection.validate_us_request(data_type="kline", intervals=[], has_window=False, mode="full") == "1d"
    assert us_collection.validate_us_request(data_type="kline", intervals=["1d"], has_window=False, mode="full") == "1d"


def test_run_collection_continues_after_single_failure(monkeypatch, quiet):
    manager = _FakeManager()
    ok = {"rows_added": 10, "rows_fetched": 10}

    def fake_download(db, instrument_id, start, end):
        if instrument_id == "BAD.XNAS":
            raise ValueError("新浪返回空数据")
        return ok

    monkeypatch.setattr(us_collection, "task_manager", manager)
    monkeypatch.setattr(us_collection, "download_us_daily", fake_download)

    summary = us_collection.run_us_daily_collection("task-1", ["AAPL.XNAS", "BAD.XNAS"])
    assert summary["succeeded"] == 1 and summary["failed"] == 1
    assert "BAD.XNAS" in summary["errors"][0]
    assert manager.completed == "task-1"
    assert manager.progress == [(1, 0), (2, 1)]


def test_run_collection_records_full_history_bounds(monkeypatch, quiet):
    seen = {}
    manager = _FakeManager()
    monkeypatch.setattr(us_collection, "task_manager", manager)
    monkeypatch.setattr(
        us_collection,
        "download_us_daily",
        lambda db, instrument_id, start, end: seen.update(start=start, end=end) or {"rows_added": 1, "rows_fetched": 1},
    )

    us_collection.run_us_daily_collection("task-2", ["AAPL.XNAS"])
    # 永远从固定起点抓全历史：qfq 每次重算复权因子，写局部窗口会让基准混杂
    assert seen["start"] == us_collection.US_HISTORY_START == "1900-01-01"
    assert seen["end"] >= "2026-01-01"


def test_run_collection_fails_when_every_symbol_fails(monkeypatch, quiet):
    manager = _FakeManager()
    monkeypatch.setattr(us_collection, "task_manager", manager)

    def _boom(db, instrument_id, start, end):
        raise OSError("网络断了")

    monkeypatch.setattr(us_collection, "download_us_daily", _boom)
    summary = us_collection.run_us_daily_collection("task-3", ["AAPL.XNAS", "MSFT.XNAS"])
    assert summary["succeeded"] == 0 and summary["failed"] == 2
    assert manager.completed is None and "全部标的失败" in manager.failed


def test_run_collection_stops_on_cancel(monkeypatch, quiet):
    manager = _FakeManager(cancel_after=1)  # 完成 1 只后被请求取消
    monkeypatch.setattr(us_collection, "task_manager", manager)
    monkeypatch.setattr(
        us_collection,
        "download_us_daily",
        lambda db, instrument_id, start, end: {"rows_added": 1, "rows_fetched": 1},
    )

    summary = us_collection.run_us_daily_collection("task-4", ["AAPL.XNAS", "MSFT.XNAS", "NVDA.XNAS"])
    assert summary["succeeded"] == 1
    assert manager.completed is None
    assert "用户取消" in manager.failed
