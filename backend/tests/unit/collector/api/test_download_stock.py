"""统一采集入口的股票分支：能力校验 + 任务创建 + 逐标的执行。"""

from __future__ import annotations

import pytest
from fastapi import BackgroundTasks, HTTPException

from collector.api import data as data_api
from collector.schemas.data import DownloadCryptoRequest
from collector.services import stock_collection


def _stock_request(**overrides) -> DownloadCryptoRequest:
    payload = {
        "symbols": ["600519.XSHG"],
        "asset_class": "stock",
        "data_type": "kline",
        "interval": ["1d"],
        "start": "2026-11-01",
        "end": "2026-12-01",
        **overrides,
    }
    return DownloadCryptoRequest(**payload)


def test_stock_creates_task_and_schedules_background(monkeypatch):
    calls: dict = {}

    def _fake_create(**kwargs):
        calls["create"] = kwargs
        return "stock-task-1"

    scheduled = {}

    def _fake_run(task_id, symbols, start, end):
        scheduled.update(task_id=task_id, symbols=symbols, start=start, end=end)

    monkeypatch.setattr(stock_collection, "create_stock_collection_task", _fake_create)
    monkeypatch.setattr(stock_collection, "run_stock_daily_collection", _fake_run)

    background = BackgroundTasks()
    result = data_api.download_data(_stock_request(), background)

    assert result.data["task_id"] == "stock-task-1"
    assert calls["create"]["symbols"] == ["600519.XSHG"]
    # BackgroundTasks 只是排队，不会在这里执行；断言它挂上了股票执行器
    assert background.tasks and background.tasks[0].func is _fake_run


def test_stock_rejects_unsupported_interval_and_kind(monkeypatch):
    for overrides in ({"interval": ["1m"]}, {"data_type": "aggTrades"}):
        with pytest.raises(HTTPException) as exc:
            data_api.download_data(_stock_request(**overrides), BackgroundTasks())
        assert exc.value.status_code == 400


def test_stock_requires_date_range():
    with pytest.raises(HTTPException) as exc:
        data_api.download_data(_stock_request(start=None, end=None), BackgroundTasks())
    assert exc.value.status_code == 400
    assert "start" in exc.value.detail


def test_futures_still_501():
    with pytest.raises(HTTPException) as exc:
        data_api.download_data(_stock_request(asset_class="futures"), BackgroundTasks())
    assert exc.value.status_code == 501


def test_validate_stock_request_normalizes_default_interval():
    assert stock_collection.validate_stock_request(data_type="kline", intervals=[]) == "1d"
    assert stock_collection.validate_stock_request(data_type="kline", intervals=["1d"]) == "1d"


def test_run_stock_daily_collection_counts_failures(monkeypatch):
    updated: list[tuple] = []
    finished: dict = {}

    class _FakeManager:
        def start_task(self, task_id):
            finished["started"] = task_id

        def update_progress(self, task_id, **kwargs):
            updated.append((task_id, kwargs["completed"], kwargs["failed"]))
            return True

        def complete_task(self, task_id):
            finished["completed"] = task_id
            return True

        def fail_task(self, task_id, message):
            finished["failed"] = message
            return True

    def _fake_download(db, instrument_id, start, end):
        if instrument_id == "000001.XSHE":
            raise ValueError("不支持")
        return {"rows_added": 5, "rows_fetched": 5}

    monkeypatch.setattr(stock_collection, "task_manager", _FakeManager())
    monkeypatch.setattr(stock_collection, "download_cn_a_daily", _fake_download)

    summary = stock_collection.run_stock_daily_collection(
        "task-1", ["600519.XSHG", "000001.XSHE"], "2026-11-01", "2026-12-01"
    )

    assert summary["succeeded"] == 1
    assert summary["failed"] == 1
    assert summary["rows_added"] == 5
    assert updated == [("task-1", 1, 0), ("task-1", 2, 1)]
    assert finished["completed"] == "task-1"
