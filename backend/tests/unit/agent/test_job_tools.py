"""AsyncJobTool 长任务模式单测（spec: unify-agent-tool-integration Task 5）。

mock 底层 manager/service 入口，断言：
- submit_* 立即返回 job_id、不等待任务完成；
- job_status 三个任务域的状态流转归一化；
- job_result 未完成拒绝、超长截断；
- AsyncJobTool 基类不被自动发现注册。
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import agent.tools.jobs as jobs
from agent.tools import create_registry
from agent.tools.jobs import (
    RESULT_MAX_CHARS,
    AsyncJobTool,
    JobResultTool,
    JobStatusTool,
    SubmitArchiveDownloadTool,
    SubmitBacktestTool,
    SubmitRlTrainTool,
)


def _run(coro):
    return asyncio.run(coro)


def _payload(out: str) -> dict:
    return json.loads(out)


class TestSubmitBacktest:
    def test_returns_job_id_immediately(self, monkeypatch):
        """submit 只调用一次任务创建入口并直接返回 job_id，不轮询、不等待完成。"""
        calls = []

        def fake_run_backtest(request):
            calls.append(request)
            return SimpleNamespace(data={"task_id": "bt-001", "status": "pending"})

        monkeypatch.setattr("backtest.routes.run_backtest", fake_run_backtest)
        out = _run(
            SubmitBacktestTool().execute(
                strategy_name="SmaCross",
                instrument_ids=["BTCUSDT.BINANCE"],
                start_time="2023-01-01 00:00:00",
                end_time="2023-12-31 23:59:59",
            )
        )
        payload = _payload(out)
        assert payload["job_id"] == "bt-001"
        assert payload["kind"] == "backtest"
        # 提交即 pending：结果不来自任务完成后的状态
        assert payload["status"] == "pending"
        assert "job_status" in payload["message"]
        # 任务创建入口只被调用一次，没有任何等待/轮询
        assert len(calls) == 1
        from backtest.schemas import BacktestRunRequest

        assert isinstance(calls[0], BacktestRunRequest)
        assert calls[0].strategy_config.strategy_name == "SmaCross"
        assert calls[0].backtest_config.instrument_ids == ["BTCUSDT.BINANCE"]

    def test_http_exception_maps_to_business_error(self, monkeypatch):
        def boom(request):
            raise HTTPException(status_code=400, detail="LLM 策略回测必须提供 replay 记录")

        monkeypatch.setattr("backtest.routes.run_backtest", boom)
        out = _run(
            SubmitBacktestTool().execute(
                strategy_name="llm_strategy",
                instrument_ids=["BTCUSDT.BINANCE"],
                start_time="2023-01-01 00:00:00",
                end_time="2023-12-31 23:59:59",
            )
        )
        assert out.startswith("错误[business]:")
        assert "replay" in out

    def test_unexpected_exception_maps_to_internal_error(self, monkeypatch):
        def boom(request):
            raise RuntimeError("db down")

        monkeypatch.setattr("backtest.routes.run_backtest", boom)
        out = _run(
            SubmitBacktestTool().execute(
                strategy_name="SmaCross",
                instrument_ids=["BTCUSDT.BINANCE"],
                start_time="2023-01-01 00:00:00",
                end_time="2023-12-31 23:59:59",
            )
        )
        assert out.startswith("错误[internal]:")
        assert "db down" in out

    def test_metadata(self):
        tool = SubmitBacktestTool()
        assert tool.long_running is True
        assert tool.risk_level == "write"
        assert tool.idempotent is False


class TestSubmitRlTrain:
    def test_returns_job_id(self, monkeypatch):
        captured = {}

        def fake_submit(config, **kwargs):
            captured["config"] = config
            return "rltrain_abc123"

        monkeypatch.setattr("services.rl_task_runner.submit_train_task", fake_submit)
        out = _run(
            SubmitRlTrainTool().execute(instrument_id="BTCUSDT-PERP.BINANCE", total_timesteps=5000)
        )
        payload = _payload(out)
        assert payload["job_id"] == "rltrain_abc123"
        assert payload["kind"] == "rl_train"
        config = captured["config"]
        # 身份进 config，raw symbol / candle_type 由 ID 派生
        assert config.instrument_id == "BTCUSDT-PERP.BINANCE"
        assert config.symbol == "BTCUSDT"
        assert config.candle_type == "future"
        assert config.total_timesteps == 5000
        # 默认值与 REST /rl/train/async 的 TrainRequest 口径一致
        assert config.algorithm == "ppo"
        assert config.walk_forward is True


class TestSubmitArchiveDownload:
    def test_returns_job_id(self, monkeypatch):
        from collector.services.archive_service import ArchiveService

        captured = {}

        def fake_create(self, **kwargs):
            captured.update(kwargs)
            return "dl-001"

        monkeypatch.setattr(ArchiveService, "create_download_task", fake_create)
        out = _run(
            SubmitArchiveDownloadTool().execute(
                symbols=["BTCUSDT"],
                kind="aggTrades",
                market="spot",
                start_date="2024-01-01",
                end_date="2024-01-31",
            )
        )
        payload = _payload(out)
        assert payload["job_id"] == "dl-001"
        assert payload["kind"] == "archive_download"
        from exchange.binance.archive.kinds import ArchiveKind, MarketType

        assert captured["kind"] is ArchiveKind.AGG_TRADES
        assert captured["market"] is MarketType.SPOT
        assert captured["symbols"] == ["BTCUSDT"]

    def test_invalid_kind_business_error(self):
        out = _run(
            SubmitArchiveDownloadTool().execute(
                symbols=["BTCUSDT"],
                kind="not_a_kind",
                market="spot",
                start_date="2024-01-01",
                end_date="2024-01-31",
            )
        )
        assert out.startswith("错误[business]:")

    def test_kline_kind_missing_interval_business_error(self, monkeypatch):
        """K 线类缺 interval：底层 create_download_task 抛 ValueError → business。"""
        from collector.services.archive_service import ArchiveService

        def boom(self, **kwargs):
            raise ValueError("kind=markPriceKlines requires interval")

        monkeypatch.setattr(ArchiveService, "create_download_task", boom)
        out = _run(
            SubmitArchiveDownloadTool().execute(
                symbols=["BTCUSDT"],
                kind="markPriceKlines",
                market="um",
                start_date="2024-01-01",
                end_date="2024-01-31",
            )
        )
        assert out.startswith("错误[business]:")
        assert "interval" in out


class TestJobStatus:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("pending", "pending"),
            ("running", "running"),
            ("completed", "success"),
            ("failed", "failed"),
            ("stopped", "cancelled"),
        ],
    )
    def test_backtest_status_flow(self, monkeypatch, raw, expected):
        """backtest_tasks 表状态逐档流转，归一化为统一枚举。"""
        monkeypatch.setattr(jobs, "_get_backtest_task", lambda job_id: {"status": raw, "strategy_name": "SmaCross"})
        out = _run(JobStatusTool().execute(kind="backtest", job_id="bt-1"))
        payload = _payload(out)
        assert payload["status"] == expected
        assert payload["raw_status"] == raw

    def test_rl_train_status_from_runner(self, monkeypatch):
        fake_task = SimpleNamespace(snapshot=lambda: {"status": "running", "stage": "learning", "progress": 0.4})
        monkeypatch.setattr("services.rl_task_runner.get_task", lambda task_id: fake_task)
        out = _run(JobStatusTool().execute(kind="rl_train", job_id="rltrain_1"))
        payload = _payload(out)
        assert payload["status"] == "running"
        assert payload["progress"] == 0.4

    def test_rl_train_done_normalized_success(self, monkeypatch):
        fake_task = SimpleNamespace(snapshot=lambda: {"status": "done", "model_path": "/m.zip"})
        monkeypatch.setattr("services.rl_task_runner.get_task", lambda task_id: fake_task)
        out = _run(JobStatusTool().execute(kind="rl_train", job_id="rltrain_1"))
        assert _payload(out)["status"] == "success"

    def test_archive_status_from_task_manager(self, monkeypatch):
        from collector.utils.task_manager import task_manager

        monkeypatch.setattr(
            task_manager,
            "get_task",
            lambda task_id: {"status": "completed", "progress": {"percentage": 100, "current": "BTCUSDT"}},
        )
        out = _run(JobStatusTool().execute(kind="archive_download", job_id="dl-1"))
        payload = _payload(out)
        assert payload["status"] == "success"
        assert payload["progress"] == 100

    def test_not_found(self, monkeypatch):
        from collector.utils.task_manager import task_manager

        monkeypatch.setattr(task_manager, "get_task", lambda task_id: None)
        out = _run(JobStatusTool().execute(kind="archive_download", job_id="nope"))
        assert out.startswith("错误[not_found]:")

    def test_unknown_kind(self):
        out = _run(JobStatusTool().execute(kind="bogus", job_id="x"))
        assert out.startswith("错误[invalid_params]:")

    def test_metadata(self):
        tool = JobStatusTool()
        assert tool.risk_level == "read"
        assert tool.long_running is False


class TestJobResult:
    def test_truncates_overlong_result(self, monkeypatch):
        monkeypatch.setattr(jobs, "_get_backtest_task", lambda job_id: {"status": "completed"})
        huge = {"metrics": {"blob": "x" * (RESULT_MAX_CHARS * 2)}}
        monkeypatch.setattr("backtest.service.BacktestService.get_inline_summary", lambda self, tid: huge)
        out = _run(JobResultTool().execute(kind="backtest", job_id="bt-1"))
        assert len(out) <= RESULT_MAX_CHARS + len("\n[结果超长已截断，原长度 字符，完整结果请走 REST 详情接口]") + 12
        assert "截断" in out

    def test_incomplete_task_business_error(self, monkeypatch):
        monkeypatch.setattr(jobs, "_get_backtest_task", lambda job_id: {"status": "running"})
        out = _run(JobResultTool().execute(kind="backtest", job_id="bt-1"))
        assert out.startswith("错误[business]:")
        assert "尚未完成" in out

    def test_backtest_result_payload(self, monkeypatch):
        monkeypatch.setattr(jobs, "_get_backtest_task", lambda job_id: {"status": "completed"})
        summary = {"id": "bt-1", "status": "completed", "metrics": {"total_return": 0.12}}
        monkeypatch.setattr("backtest.service.BacktestService.get_inline_summary", lambda self, tid: summary)
        out = _run(JobResultTool().execute(kind="backtest", job_id="bt-1"))
        assert _payload(out)["metrics"]["total_return"] == 0.12

    def test_rl_train_result_model_path(self, monkeypatch):
        snap = {"status": "done", "model_path": "/data/models/m.zip", "meta_path": "/data/models/m.json"}
        fake_task = SimpleNamespace(snapshot=lambda: snap)
        monkeypatch.setattr("services.rl_task_runner.get_task", lambda task_id: fake_task)
        out = _run(JobResultTool().execute(kind="rl_train", job_id="rltrain_1"))
        payload = _payload(out)
        assert payload["model_path"] == "/data/models/m.zip"

    def test_rl_train_failed_result_business_error(self, monkeypatch):
        fake_task = SimpleNamespace(snapshot=lambda: {"status": "error", "error": "CUDA OOM"})
        monkeypatch.setattr("services.rl_task_runner.get_task", lambda task_id: fake_task)
        out = _run(JobResultTool().execute(kind="rl_train", job_id="rltrain_1"))
        assert out.startswith("错误[business]:")
        assert "CUDA OOM" in out

    def test_archive_result_payload(self, monkeypatch):
        from collector.utils.task_manager import task_manager

        task = {
            "status": "completed",
            "task_type": "archive_agg_trades",
            "params": {"symbols": ["BTCUSDT"]},
            "progress": {"percentage": 100},
        }
        monkeypatch.setattr(task_manager, "get_task", lambda task_id: task)
        out = _run(JobResultTool().execute(kind="archive_download", job_id="dl-1"))
        payload = _payload(out)
        assert payload["task_type"] == "archive_agg_trades"
        assert payload["params"]["symbols"] == ["BTCUSDT"]


class TestRegistryIntegration:
    def test_concrete_tools_registered_base_not(self):
        """jobs.py 被自动发现：5 个具体类注册，AsyncJobTool 基类被 _is_abstract 跳过。"""
        registry = create_registry()
        for name in ("submit_backtest", "submit_rl_train", "submit_archive_download", "job_status", "job_result"):
            assert registry.has(name), f"工具 {name} 未注册"
        # 基类不得出现在注册表（既不以类名注册，也不以实例注册）
        assert "AsyncJobTool" not in registry._tools
        assert all(type(t) is not AsyncJobTool for t in registry._tools.values())

    def test_submit_tools_flagged_long_running(self):
        registry = create_registry()
        for name in ("submit_backtest", "submit_rl_train", "submit_archive_download"):
            tool = registry.get(name)
            assert tool.long_running is True
            assert tool.risk_level == "write"
            assert isinstance(tool, AsyncJobTool)
        for name in ("job_status", "job_result"):
            tool = registry.get(name)
            assert tool.risk_level == "read"
            assert tool.long_running is False
