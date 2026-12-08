"""股票采集适配器的纯单元测试；路由层用例见 test_download_entry.py。"""

from __future__ import annotations

import pytest

from collector.services import stock_collection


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
