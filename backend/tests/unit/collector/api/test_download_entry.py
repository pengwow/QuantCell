"""统一采集入口 POST /data/download：按 asset_class 路由，未接入类别不建假任务。"""

from __future__ import annotations

import pytest
from fastapi import BackgroundTasks, HTTPException

from collector.api import data as data_api
from collector.schemas.data import DownloadCryptoRequest


def _request(asset_class: str, **overrides) -> DownloadCryptoRequest:
    payload = {"symbols": ["BTC/USDT"], "interval": ["15m"], "asset_class": asset_class, **overrides}
    return DownloadCryptoRequest(**payload)


def test_stock_and_futures_return_501_not_a_fake_task(monkeypatch):
    called = {"crypto": 0}

    def _boom(*_args, **_kwargs):
        called["crypto"] += 1
        raise AssertionError("未接入类别不应该走到加密下载路径")

    monkeypatch.setattr(data_api, "download_crypto", _boom)

    for asset in ("stock", "futures"):
        with pytest.raises(HTTPException) as exc:
            data_api.download_data(_request(asset), BackgroundTasks())
        assert exc.value.status_code == 501
        assert exc.value.detail == f"adapter_not_ready: {asset}"
    assert called["crypto"] == 0


def test_crypto_delegates_to_existing_path(monkeypatch):
    seen = {}

    def _fake(request, background_tasks):
        seen["asset_class"] = request.asset_class
        seen["background"] = isinstance(background_tasks, BackgroundTasks)
        return {"code": 0, "message": "ok", "data": {"task_id": "t-1"}}

    monkeypatch.setattr(data_api, "download_crypto", _fake)
    result = data_api.download_data(_request("crypto"), BackgroundTasks())
    assert result["data"]["task_id"] == "t-1"
    assert seen == {"asset_class": "crypto", "background": True}


def test_default_asset_class_is_crypto():
    assert DownloadCryptoRequest(symbols=["BTC/USDT"], interval=["15m"]).asset_class == "crypto"


def test_task_params_carry_asset_class(monkeypatch):
    """任务落库参数必须带 asset_class，任务列表按类别过滤靠它。"""
    from collector.services import data_service as svc_mod

    captured = {}

    class _FakeTaskManager:
        def create_task(self, task_type, **kwargs):
            captured["task_type"] = task_type
            captured["kwargs"] = kwargs
            return "task-1"

    monkeypatch.setattr(svc_mod, "task_manager", _FakeTaskManager())
    service = svc_mod.DataService.__new__(svc_mod.DataService)
    service.create_download_task(_request("crypto"))

    assert captured["kwargs"]["asset_class"] == "crypto"
    assert captured["kwargs"]["data_type"] == "kline"
