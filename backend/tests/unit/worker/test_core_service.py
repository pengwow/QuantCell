"""WorkerCoreService 单元测试：启停、状态查询、策略引用校验与批量内核。

start/stop 为进程内直调（worker_system）；原 ZMQ daemon 编排层已删除，
状态收口统一走 worker_state_manager（DB 事实源 + 缓存自愈）。
"""

import asyncio
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

import worker.crud as crud
import worker.schemas as schemas
from worker.core_service import WorkerCoreService
from worker.exceptions import WorkerNotFoundException, WorkerOperationException
from worker.schemas import WorkerCreate


class TestCoreServiceInProcessIntegration:
    def setup_method(self):
        # WorkerCoreService 是 __new__ 单例，测试间必须重置
        WorkerCoreService.reset_instance()

    def teardown_method(self):
        WorkerCoreService.reset_instance()

    def _mock_db(self, worker_status: str = "stopped"):
        """用假 DB session 替换 get_db，避免测试触碰真实 sqlite。"""
        mock_db = MagicMock()
        fake_worker = MagicMock()
        fake_worker.status = worker_status
        fake_worker.strategy_id = "dual_ma"
        fake_worker.exchange = "binance"
        fake_worker.name = "test"
        fake_worker.pid = None
        mock_db.__enter__.return_value = fake_worker
        mock_db.__exit__.return_value = False
        return mock_db

    def test_start_worker_in_process_success(self):
        """进程内直调：start_strategy 成功后返回 running，pid 记主进程。"""
        service = WorkerCoreService()
        mock_worker_system = MagicMock()
        mock_worker_system.start_strategy = AsyncMock(return_value=True)
        with patch("worker.strategy_manager.worker_system", mock_worker_system):
            result = service._start_worker_in_process(11)
        # ref_price 为启动参考价（价格计划固化），_start_worker_in_process 恒透传给 start_strategy
        mock_worker_system.start_strategy.assert_awaited_once_with(11, ref_price=None)
        assert result["worker_id"] == 11
        assert result["status"] == "running"
        assert result["pid"] == os.getpid()

    def test_start_worker_in_process_passes_ref_price_dict(self):
        """多标的启动：ref_price 按标的 dict 透传给 start_strategy（spec §4 多标的固化）"""
        service = WorkerCoreService()
        mock_worker_system = MagicMock()
        mock_worker_system.start_strategy = AsyncMock(return_value=True)
        ref_prices = {"BTCUSDT.BINANCE": 100.0, "ETHUSDT.BINANCE": None}
        with patch("worker.strategy_manager.worker_system", mock_worker_system):
            service._start_worker_in_process(11, ref_price=ref_prices)

        mock_worker_system.start_strategy.assert_awaited_once_with(11, ref_price=ref_prices)

    def test_stop_worker_in_process_success(self):
        """进程内直调：stop_strategy 正常完成即返回 stopped（无 pid SIGTERM 兜底场景）。"""
        service = WorkerCoreService()
        mock_worker_system = MagicMock()
        mock_worker_system.stop_strategy = AsyncMock(return_value=True)
        with patch("worker.strategy_manager.worker_system", mock_worker_system):
            result = service._stop_worker_in_process(11)
        mock_worker_system.stop_strategy.assert_awaited_once_with(11)
        assert result["worker_id"] == 11
        assert result["status"] == "stopped"

    def test_stop_worker_in_process_propagates_join_timeout(self):
        service = WorkerCoreService()
        mock_worker_system = MagicMock()
        mock_worker_system.stop_strategy = AsyncMock(return_value=False)
        with patch("worker.strategy_manager.worker_system", mock_worker_system):
            with pytest.raises(WorkerOperationException, match="超时"):
                service._stop_worker_in_process(11)
        mock_worker_system.stop_strategy.assert_awaited_once_with(11)

    def test_stop_worker_idempotent_when_no_runtime(self):
        """DB 有记录但 strategy_manager 无运行时（如重启后从未启动）时幂等返回 stopped。"""
        service = WorkerCoreService()
        mock_worker_system = MagicMock()
        mock_worker_system.stop_strategy = AsyncMock(side_effect=WorkerNotFoundException(11))
        with patch("worker.strategy_manager.worker_system", mock_worker_system):
            result = service._stop_worker_in_process(11)
        assert result["worker_id"] == 11
        assert result["status"] == "stopped"

    def test_start_worker_failure_surfaces_registry_error(self):
        """start_strategy 返回 False 时应透传 registry.error_message 真实原因。"""
        service = WorkerCoreService()
        mock_worker_system = MagicMock()
        mock_worker_system.start_strategy = AsyncMock(return_value=False)
        mock_runtime = MagicMock()
        mock_runtime.error_message = "策略启动失败: 未找到策略 'sma_cross'"
        mock_registry = MagicMock()
        mock_registry.get.return_value = mock_runtime
        with (
            patch("worker.strategy_manager.worker_system", mock_worker_system),
            patch("worker.core_service.strategy_registry", mock_registry),
        ):
            with pytest.raises(WorkerOperationException) as exc_info:
                service._start_worker_in_process(11)
        assert "策略启动失败" in exc_info.value.message
        assert "未知原因" not in exc_info.value.message

    def test_create_worker_stores_params_in_config(self):
        """spec §6：创建 params 通道 —— 顶层 params 摘进 config['strategy_params'] 落库。

        留在顶层会被 WorkerCreate extra="forbid" 拒收，且易与命令参数混淆。
        """
        service = WorkerCoreService()
        mock_db = MagicMock()
        fake_worker = MagicMock()
        fake_worker.to_dict.return_value = {"id": 1, "name": "w1"}
        with (
            patch.object(service, "get_db", return_value=mock_db),
            patch.object(service, "_validate_and_fill_strategy") as mock_validate,
            patch("worker.core_service.crud.create_worker", return_value=fake_worker) as mock_create,
        ):
            service.create_worker({"name": "w1", "trading_config": {"asset_class": "crypto", "venue": "BINANCE", "instrument_class": "spot"}, "params": {"levels": 8}})

        created = mock_create.call_args.args[1]
        assert created.config["strategy_params"] == {"levels": 8}
        mock_validate.assert_called_once()

    def test_create_worker_stores_params_by_instrument_normalized(self):
        """创建参数按完整 instrument_id 落入 config.strategy_params_by_instrument。"""
        service = WorkerCoreService()
        mock_db = MagicMock()
        fake_worker = MagicMock()
        fake_worker.to_dict.return_value = {"id": 1, "name": "w1"}
        with (
            patch.object(service, "get_db", return_value=mock_db),
            patch.object(service, "_validate_and_fill_strategy") as mock_validate,
            patch("worker.core_service.crud.create_worker", return_value=fake_worker) as mock_create,
        ):
            service.create_worker(
                {
                    "name": "w1",
                    "trading_config": {"asset_class": "crypto", "venue": "BINANCE", "instrument_class": "spot"},
                    "params": {"levels": 8},
                    "params_by_instrument": {
                        "BTCUSDT.BINANCE": {"lower": 100.0},
                        "ETHUSDT.BINANCE": {},
                    },
                }
            )

        created = mock_create.call_args.args[1]
        assert created.config["strategy_params"] == {"levels": 8}
        assert created.config["strategy_params_by_instrument"] == {
            "BTCUSDT.BINANCE": {"lower": 100.0},
            "ETHUSDT.BINANCE": {},
        }
        mock_validate.assert_called_once()


class TestValidateAndFillStrategy:
    """创建/更新 Worker 时的策略引用校验与回填。"""

    def _create_data(self, strategy_id=None, strategy_name=None):
        return schemas.WorkerCreate(
            name="w1",
            strategy_id=strategy_id,
            strategy_name=strategy_name,
            trading_config={"asset_class": "crypto", "venue": "BINANCE", "instrument_class": "spot"},
        )

    def test_rejects_invalid_strategy_id(self):
        """显式传入的 strategy_id 查不到策略时拒绝创建。"""
        service = WorkerCoreService()
        db = MagicMock()
        data = self._create_data(strategy_id=831237435)
        with patch.object(crud, "find_strategy_by_name_or_id", return_value=None):
            with pytest.raises(WorkerOperationException) as exc_info:
                service._validate_and_fill_strategy(db, data, "创建")
        assert "关联策略不存在" in exc_info.value.message

    def test_fills_name_from_valid_strategy_id(self):
        """strategy_id 命中策略时回填冗余的 strategy_name，防止 id 后续失效。"""
        service = WorkerCoreService()
        db = MagicMock()
        data = self._create_data(strategy_id=5)
        hit = {"id": 5, "name": "test_logging_strategy", "file_name": None}
        with patch.object(crud, "find_strategy_by_name_or_id", return_value=hit) as mock_find:
            service._validate_and_fill_strategy(db, data, "创建")
        mock_find.assert_called_once_with(db, strategy_id=5, strategy_name=None)
        assert data.strategy_id == 5
        assert data.strategy_name == "test_logging_strategy"

    def test_skips_when_no_strategy_reference(self):
        """未关联任何策略的 Worker 允许存在，不做校验。"""
        service = WorkerCoreService()
        db = MagicMock()
        data = self._create_data()
        with patch.object(crud, "find_strategy_by_name_or_id") as mock_find:
            service._validate_and_fill_strategy(db, data, "创建")
        mock_find.assert_not_called()


class TestCoreServicePublicMethods:
    """公开方法 start/stop/get_status 的接入回归测试。

    核心保护: 公开方法走进程内直调路径时绝不能调用 _ensure_initialized()
    （否则 Worker CLI 独立进程直接抛 RuntimeError，完全不可用）。
    """

    def setup_method(self):
        WorkerCoreService.reset_instance()

    def teardown_method(self):
        WorkerCoreService.reset_instance()

    def _mock_db(self, worker_status: str = "stopped"):
        mock_db = MagicMock()
        fake_worker = MagicMock()
        fake_worker.status = worker_status
        fake_worker.strategy_id = "dual_ma"
        fake_worker.exchange = "binance"
        fake_worker.name = "test"
        fake_worker.pid = None
        mock_db.__enter__.return_value = fake_worker
        mock_db.__exit__.return_value = False
        return mock_db

    def test_start_worker_works_without_trading_system_init(self):
        service = WorkerCoreService()
        with (
            patch.object(service, "get_db", return_value=self._mock_db()),
            patch.object(
                service,
                "_start_worker_in_process",
                return_value={"worker_id": 11, "status": "running", "pid": 1},
            ) as mock_start,
        ):
            result = service.start_worker(11)
            # ref_price 显式透传（缺省 None → 计划落 pending）
            mock_start.assert_called_once_with(11, ref_price=None)
            assert result["status"] == "running"

    def test_stop_worker_works_without_trading_system_init(self):
        service = WorkerCoreService()
        with (
            patch.object(service, "get_db", return_value=self._mock_db()),
            patch.object(
                service,
                "_stop_worker_in_process",
                return_value={"worker_id": 11, "status": "stopped"},
            ) as mock_stop,
        ):
            result = service.stop_worker(11)
            mock_stop.assert_called_once_with(11)
            assert result["status"] == "stopped"

    def test_get_worker_status_reads_registry_runtime(self):
        """registry 有运行时记录 → 直接读 runtime 状态，is_running 取 runtime。"""
        service = WorkerCoreService()
        runtime = MagicMock()
        runtime.status = "running"
        runtime.is_running = True
        runtime.started_at = "2026-01-01T00:00:00"
        runtime.stopped_at = None
        runtime.error_message = None
        mock_registry = MagicMock()
        mock_registry.get.return_value = runtime
        with (
            patch.object(service, "get_db", return_value=self._mock_db("running")),
            patch("worker.core_service.strategy_registry", mock_registry),
        ):
            result = service.get_worker_status(11)
        assert result["is_running"] is True
        assert result["runtime_status"] == "running"

    def test_get_worker_status_falls_back_to_db_without_runtime(self):
        """registry 无记录（如服务重启后未重新拉起）→ 回退 DB 视图并说明原因。"""
        service = WorkerCoreService()
        mock_registry = MagicMock()
        mock_registry.get.return_value = None
        with (
            patch.object(service, "get_db", return_value=self._mock_db("stopped")),
            patch("worker.core_service.strategy_registry", mock_registry),
        ):
            result = service.get_worker_status(11)
        assert result["is_running"] is False
        assert result["runtime_status"] is None
        assert "无运行时记录" in result["message"]

    def test_batch_core_does_not_duplicate_manager_terminal_write(self):
        """批量层只报告执行结果；running 由 manager 写，避免旧批次覆盖新代。"""
        from worker.worker_state import WorkerState

        service = WorkerCoreService()
        mock_sm = MagicMock()
        mock_sm.get_state = AsyncMock(return_value=SimpleNamespace(status="stopped"))
        mock_sm.transition = AsyncMock(return_value=True)
        with (
            patch("worker.worker_state.worker_state_manager", mock_sm),
            patch.object(WorkerCoreService, "start_worker", return_value={"worker_id": 11, "status": "running"}),
        ):
            result = asyncio.run(service._run_batch_core([11], WorkerState.STARTING, "start"))
        assert result.total == 1
        assert 11 in result.success_ids
        mock_sm.transition.assert_not_awaited()

    def test_batch_core_failure_moves_to_failed_without_late_error_write(self):
        """批量失败只更新批次结果；error 终态由实际 manager 操作负责。"""
        from worker.worker_state import WorkerState

        service = WorkerCoreService()
        mock_sm = MagicMock()
        mock_sm.get_state = AsyncMock(return_value=SimpleNamespace(status="stopped"))
        mock_sm.transition = AsyncMock(return_value=True)
        with (
            patch("worker.worker_state.worker_state_manager", mock_sm),
            patch.object(WorkerCoreService, "start_worker", side_effect=RuntimeError("boom")),
        ):
            result = asyncio.run(service._run_batch_core([11], WorkerState.STARTING, "start"))
        assert result.success_ids == []
        assert result.failed_dict[11] == "boom"
        mock_sm.transition.assert_not_awaited()

    def test_batch_core_rejects_invalid_transition(self):
        """预检阶段：DB 状态不允许转换到目标态时应直接拒绝，不触发真实操作。"""
        from worker.worker_state import WorkerState

        service = WorkerCoreService()
        mock_sm = MagicMock()
        # stopped 无法直接转换到 STOPPING（停机要求先 starting/running）
        mock_sm.get_state = AsyncMock(return_value=SimpleNamespace(status="stopped"))
        mock_sm.transition = AsyncMock(return_value=True)
        with (
            patch("worker.worker_state.worker_state_manager", mock_sm),
            patch.object(service, "stop_worker") as mock_stop,
        ):
            result = asyncio.run(service._run_batch_core([11], WorkerState.STOPPING, "stop"))
        assert result.success_ids == []
        assert "非法状态转换" in result.failed_dict[11]
        mock_stop.assert_not_called()


class TestAsyncLifecycleConvergence:
    """异步生命周期方法的状态收敛回归测试。

    背景（线上卡死事故）：stop/start 是 create_task fire-and-forget 后台任务，
    同步收尾只直写 DB 不动内存缓存；async_restart_worker 曾用 sleep(1) 赌
    stop 收敛，导致 restart 撞上 stopping 过渡态被永久拒绝。
    """

    def setup_method(self):
        WorkerCoreService.reset_instance()

    def teardown_method(self):
        WorkerCoreService.reset_instance()

    def _mock_state_manager(self):
        """整体替换 core_service 持有的状态机单例引用，transition 默认放行。"""
        mock = MagicMock()
        mock.transition = AsyncMock(return_value=True)
        mock.get_state = AsyncMock(return_value=None)
        return mock

    def _mock_db(self, worker_status: str = "running"):
        """假 DB + 已存在的 worker 11：预检只读，与真实 sqlite 内容无关。

        这些用例断言的是「core 不重复写终态」，此前依赖开发库里恰好有一行
        id=11 的 worker，空库（全新环境/CI）上预检直接 404。
        """
        worker = SimpleNamespace(id=11, name="w11", status=worker_status, strategy_id=1)
        db = MagicMock()
        db.__enter__.return_value = worker
        db.__exit__.return_value = False
        return worker, db

    async def _drain_runner(self):
        """让 create_task 的后台 runner 有机会跑完（to_thread 走真实线程池）。"""
        for _ in range(100):
            await asyncio.sleep(0.01)

    @pytest.mark.asyncio
    async def test_async_restart_defers_start_to_background(self):
        """回归（2026-11-26 更新契约）：restart 立即返回，「等 stop 收敛 + start」全部后台化。

        旧实现在请求协程里 _wait_for_terminal_state(15s)，前端转圈 15s+ 才恢复；
        现在接口入队 stop 即返（毫秒级），编排由后台 runner 接力，失败 transition(error)。
        """
        service = WorkerCoreService()
        with (
            patch.object(service, "async_stop_worker", AsyncMock(return_value={"worker_id": 11, "status": "stopping"})),
            patch.object(service, "_wait_for_successful_stop", new=AsyncMock(return_value=True)) as mock_wait,
            patch.object(
                service, "async_start_worker", AsyncMock(return_value={"worker_id": 11, "status": "starting"})
            ) as mock_start,
            patch("worker.strategy_manager.worker_system.is_stop_settled", return_value=True),
        ):
            result = await service.async_restart_worker(11)
            # 立即返回：不等待收敛，此时 start 尚未发起
            assert result["status"] == "stopping"
            mock_start.assert_not_awaited()

            await self._drain_runner()  # 后台 runner 跑完（_spawn_background_task 默认 create_task，真实执行）
            mock_wait.assert_awaited_once_with(11, timeout=15.0)
            mock_start.assert_awaited_once_with(11)

    @pytest.mark.asyncio
    async def test_concurrent_start_precheck_does_not_leave_starting_on_lock_loss(self):
        """R7-F1：core 不提前写 starting，B 抢锁失败不会留下无 run 的 starting。"""
        from worker.strategy_manager import worker_system

        service = WorkerCoreService()
        lock = worker_system._rule_paper_start_lock(11)
        lock.acquire()
        worker = SimpleNamespace(id=11, status="error")
        db = MagicMock()
        db.__enter__.return_value = worker
        db.__exit__.return_value = False
        try:
            with (
                patch.object(service, "get_db", return_value=db),
                patch("worker.core_service.crud.get_worker", return_value=worker),
                patch(
                    "worker.core_service.worker_state_manager.get_state",
                    AsyncMock(return_value=SimpleNamespace(status="error")),
                ),
                patch("worker.core_service.worker_state_manager.transition", new=AsyncMock()) as mock_transition,
                patch("worker.strategy_manager.crud.get_worker", return_value=worker),
            ):
                result = await service.async_start_worker(11)
                assert result["status"] == "starting"
                # 锁仍被测试持有：后台 start_strategy 非阻塞抢锁失败并返回 False。
                await self._drain_runner()
                mock_transition.assert_not_awaited()
        finally:
            if lock.locked():
                lock.release()
            worker_system._kernel_runs.pop(11, None)

    @pytest.mark.asyncio
    async def test_async_start_with_residual_run_returns_to_error(self):
        """R6-F1：停止超时的残留 run 拒绝新启动时，manager 必须把 starting 落回 error。"""
        from worker.state import StrategyRuntime, strategy_registry
        from worker.strategy_manager import worker_system

        service = WorkerCoreService()
        runtime = StrategyRuntime(worker_id=11, strategy_id=1, name="w11", status="error")
        strategy_registry.register(runtime)
        run = {"generation": "old", "stop_requested": True, "thread": threading.Thread()}
        worker_system._kernel_runs[11] = run
        import strategy.models  # 注册 Worker.strategy relationship
        from worker.models import Worker

        worker = Worker(id=11, name="w11", strategy_id=1, status="error")
        db = MagicMock()
        db.__enter__.return_value = worker
        db.__exit__.return_value = False
        try:
            with (
                patch.object(service, "get_db", return_value=db),
                patch("worker.core_service.crud.get_worker", return_value=worker),
                patch("worker.strategy_manager.crud.get_worker", return_value=worker),
                patch("worker.strategy_manager.get_db_session", return_value=db),
                patch("worker.strategy_manager.worker_state_manager.transition", new=AsyncMock(return_value=True)),
            ):
                await service.async_start_worker(11)
                await self._drain_runner()
            assert runtime.status == "error"
            assert worker_system._kernel_runs[11] is run
        finally:
            worker_system._kernel_runs.pop(11, None)
            strategy_registry.unregister(11)

    @pytest.mark.asyncio
    async def test_db_precheck_failure_happens_before_intermediate_state(self):
        """R6-F2：start/stop 的 DB 预检失败不能留下 starting/stopping。"""
        service = WorkerCoreService()
        mock_sm = self._mock_state_manager()
        with (
            patch("worker.core_service.worker_state_manager", mock_sm),
            patch.object(service, "get_db", side_effect=RuntimeError("db down")),
        ):
            with pytest.raises(WorkerOperationException):
                await service.async_start_worker(11)
            with pytest.raises(WorkerOperationException):
                await service.async_stop_worker(11)
        mock_sm.transition.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_async_stop_runner_does_not_duplicate_manager_terminal_write(self):
        """manager 负责 stopped；core runner 不再在锁外补写，避免跨代覆盖。"""
        service = WorkerCoreService()
        mock_sm = self._mock_state_manager()
        worker, db = self._mock_db("running")
        with (
            patch.object(service, "get_db", return_value=db),
            patch("worker.core_service.crud.get_worker", return_value=worker),
            patch("worker.core_service.worker_state_manager", mock_sm),
            patch.object(
                WorkerCoreService,
                "stop_worker",
                return_value={"worker_id": 11, "status": "stopped", "via": "in_process"},
            ),
        ):
            result = await service.async_stop_worker(11)
            assert result["status"] == "stopping"
            await self._drain_runner()
        statuses = [c.args[1] for c in mock_sm.transition.await_args_list]
        assert statuses == ["stopping"]

    @pytest.mark.asyncio
    async def test_async_start_runner_does_not_duplicate_manager_terminal_write(self):
        """manager 负责 running/pid；core runner 只记录结果，不二次转换。"""
        service = WorkerCoreService()
        mock_sm = self._mock_state_manager()
        worker, db = self._mock_db("running")
        with (
            patch.object(service, "get_db", return_value=db),
            patch("worker.core_service.crud.get_worker", return_value=worker),
            patch("worker.core_service.worker_state_manager", mock_sm),
            patch.object(
                WorkerCoreService,
                "start_worker",
                return_value={"worker_id": 11, "status": "running", "pid": 12345},
            ),
        ):
            result = await service.async_start_worker(11)
            assert result["status"] == "starting"
            await self._drain_runner()
        mock_sm.transition.assert_not_awaited(), "core 只做只读预检，starting 由 manager 持锁后写入"

    @pytest.mark.asyncio
    async def test_late_start_runner_failure_does_not_write_error(self):
        """R4/R5：runner 不再补写 error，迟到异常不能覆盖后续 B。"""
        service = WorkerCoreService()
        mock_sm = self._mock_state_manager()
        release_a = threading.Event()

        def _start_worker(*args, **kwargs):
            assert release_a.wait(timeout=5)
            raise RuntimeError("late A failure")

        worker, db = self._mock_db("running")
        with (
            patch.object(service, "get_db", return_value=db),
            patch("worker.core_service.crud.get_worker", return_value=worker),
            patch("worker.core_service.worker_state_manager", mock_sm),
            patch.object(WorkerCoreService, "start_worker", side_effect=_start_worker),
        ):
            await service.async_start_worker(11)
            release_a.set()
            await self._drain_runner()

        mock_sm.transition.assert_not_awaited(), "manager 之外的 runner 异常不能再由 core 跨代补写"

    @pytest.mark.asyncio
    async def test_async_stop_runner_failure_does_not_duplicate_error(self):
        """stop 的 error 由 manager 收口；core 只记录异常，不二次转换。"""
        service = WorkerCoreService()
        mock_sm = self._mock_state_manager()
        worker, db = self._mock_db("running")
        with (
            patch.object(service, "get_db", return_value=db),
            patch("worker.core_service.crud.get_worker", return_value=worker),
            patch("worker.core_service.worker_state_manager", mock_sm),
            patch.object(WorkerCoreService, "stop_worker", side_effect=RuntimeError("子进程无响应")),
        ):
            await service.async_stop_worker(11)
            await self._drain_runner()
        statuses = [c.args[1] for c in mock_sm.transition.await_args_list]
        assert statuses == ["stopping"]

    @pytest.mark.asyncio
    async def test_async_restart_does_not_start_when_stop_failed(self):
        """停止超时/异常留下 error 和活动 run，restart 不得继续拉起第二个驱动。"""
        service = WorkerCoreService()
        mock_sm = self._mock_state_manager()
        failed_state = SimpleNamespace(status="error", error_message="join timeout")
        mock_sm.get_state = AsyncMock(return_value=failed_state)
        with (
            patch("worker.core_service.worker_state_manager", mock_sm),
            patch.object(service, "async_stop_worker", AsyncMock(return_value={"status": "stopping"})),
            patch.object(service, "async_start_worker", AsyncMock()) as mock_start,
        ):
            await service.async_restart_worker(11)
            await self._drain_runner()
            mock_start.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_async_restart_starts_only_after_stopped_and_run_cleaned(self):
        """正常 stopped 后还须确认旧 run 已清理；超时未清理时不得 start。"""
        from worker.strategy_manager import worker_system

        service = WorkerCoreService()
        mock_sm = self._mock_state_manager()
        stopped_state = SimpleNamespace(status="stopped")
        mock_sm.get_state = AsyncMock(return_value=stopped_state)
        with (
            patch("worker.core_service.worker_state_manager", mock_sm),
            patch.object(service, "async_stop_worker", AsyncMock(return_value={"status": "stopping"})),
            patch.object(service, "async_start_worker", AsyncMock()) as mock_start,
            patch.object(worker_system, "is_stop_settled", return_value=True),
        ):
            await service.async_restart_worker(11)
            await self._drain_runner()
            mock_start.assert_awaited_once_with(11)

    @pytest.mark.asyncio
    async def test_async_restart_stopped_result_also_waits_for_settle(self):
        """async_stop 返回 stopped 时也必须等旧 run 清理，不能只检查一次。"""
        service = WorkerCoreService()
        mock_sm = self._mock_state_manager()
        settled = iter([False, True])
        with (
            patch("worker.core_service.worker_state_manager", mock_sm),
            patch.object(
                WorkerCoreService,
                "async_stop_worker",
                AsyncMock(return_value={"status": "stopped"}),
            ),
            patch.object(
                WorkerCoreService,
                "async_start_worker",
                AsyncMock(return_value={"status": "starting"}),
            ) as mock_start,
            patch(
                "worker.strategy_manager.worker_system.is_stop_settled",
                side_effect=lambda wid: next(settled),
            ),
        ):
            result = await service.async_restart_worker(11)
            assert result["status"] == "starting"
            mock_start.assert_awaited_once_with(11)

    @pytest.mark.asyncio
    async def test_async_restart_waits_until_old_stop_finishes(self):
        """状态已 stopped 但 shutdown 短暂未结束时，restart 应等待而不是直接取消。"""
        service = WorkerCoreService()
        mock_sm = self._mock_state_manager()
        mock_sm.get_state = AsyncMock(return_value=SimpleNamespace(status="stopped"))
        settled_values = iter([False, True])
        with (
            patch("worker.core_service.worker_state_manager", mock_sm),
            patch.object(
                WorkerCoreService,
                "async_stop_worker",
                AsyncMock(return_value={"status": "stopping"}),
            ),
            patch.object(
                WorkerCoreService,
                "async_start_worker",
                AsyncMock(return_value={"worker_id": 11, "status": "starting"}),
            ) as mock_start,
            patch(
                "worker.strategy_manager.worker_system.is_stop_settled",
                side_effect=lambda wid: next(settled_values),
            ),
        ):
            await service.async_restart_worker(11)
            await self._drain_runner()
            mock_start.assert_awaited_once_with(11)

    @pytest.mark.asyncio
    async def test_async_restart_does_not_start_while_old_run_remains(self):
        service = WorkerCoreService()
        with (
            patch.object(service, "async_stop_worker", AsyncMock(return_value={"status": "stopping"})),
            patch.object(service, "async_start_worker", AsyncMock()) as mock_start,
            patch.object(service, "_wait_for_successful_stop", AsyncMock(return_value=False)),
        ):
            await service.async_restart_worker(11)
            await self._drain_runner()
            mock_start.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_stop_settled_false_keeps_restart_waiting_until_timeout(self):
        """stopped 状态不能绕过 run 清理门禁；超时后返回 False。"""
        service = WorkerCoreService()
        mock_sm = self._mock_state_manager()
        mock_sm.get_state = AsyncMock(return_value=SimpleNamespace(status="stopped"))
        with (
            patch("worker.core_service.worker_state_manager", mock_sm),
            patch("worker.strategy_manager.worker_system.is_stop_settled", return_value=False),
        ):
            assert await service._wait_for_successful_stop(11, timeout=0) is False


def test_create_rejects_param_override_outside_worker_instruments():
    with pytest.raises(ValidationError, match="不属于 trading_config"):
        WorkerCreate.model_validate(
            {
                "name": "override-check",
                "trading_config": {
                    "asset_class": "crypto",
                    "venue": "BINANCE",
                    "instrument_class": "spot",
                    "instruments_config": {
                        "type": "instruments",
                        "instrument_ids": ["BTCUSDT.BINANCE"],
                    },
                },
                "params_by_instrument": {"ETHUSDT.BINANCE": {"fast": 5}},
            }
        )
