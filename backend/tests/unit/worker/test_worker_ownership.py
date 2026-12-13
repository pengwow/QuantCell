"""Worker 跨进程所有权锁：旧进程崩溃由 OS 释放，存活进程的锁不得被抢占。"""

import importlib
import multiprocessing
import os
import threading
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

# core/__init__.py 导出了同名 lifespan 函数，必须 import_module 取模块。
lifespan_module = importlib.import_module("core.lifespan")
from worker import worker_ownership
from worker.worker_state import worker_state_manager


def test_second_owner_cannot_acquire_until_release(tmp_path):
    first = worker_ownership.WorkerOwnership(7, data_dir=tmp_path)
    second = worker_ownership.WorkerOwnership(7, data_dir=tmp_path)
    try:
        assert first.acquire() is True
        assert second.acquire() is False
        first.release()
        assert second.acquire() is True
    finally:
        first.release()
        second.release()


def _hold_ownership_then_exit(lock_path: str) -> None:
    """子进程只持有文件锁并立即退出，模拟崩溃后由 OS 自动释放。"""
    from filelock import FileLock

    lock = FileLock(lock_path, timeout=0)
    lock.acquire()
    # 不调用 release；进程退出即关闭文件描述符。
    os._exit(0)


def test_ownership_fails_closed_when_lock_directory_unavailable(tmp_path):
    with patch("worker.worker_ownership.Path.mkdir", side_effect=OSError("read-only")):
        ownership = worker_ownership.WorkerOwnership(7, data_dir=tmp_path)
        assert ownership.acquire() is False
        ownership.release()


def test_ownership_is_released_when_owner_process_exits(tmp_path):
    lock_path = tmp_path / "worker_locks" / "worker_9.lock"
    lock_path.parent.mkdir()
    # fork 避免 spawn 子进程重新导入 FastAPI/SQLAlchemy，把锁释放测试变成启动耗时测试。
    context = multiprocessing.get_context("fork") if hasattr(os, "fork") else multiprocessing.get_context()
    process = context.Process(target=_hold_ownership_then_exit, args=(str(lock_path),))
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 0

    successor = worker_ownership.WorkerOwnership(9, data_dir=tmp_path)
    assert successor.acquire() is True
    successor.release()


def test_residual_live_run_blocks_new_ownership_acquisition():
    from worker.state import StrategyRuntime, strategy_registry
    from worker.strategy_manager import worker_system

    worker_id = 990_101
    runtime = StrategyRuntime(worker_id=worker_id, strategy_id=1, name="w", status="error")
    strategy_registry.register(runtime)
    worker_system._kernel_runs[worker_id] = {
        "stop_requested": True,
        "thread": threading.Thread(),
    }
    try:
        with patch.object(worker_system, "_acquire_ownership") as acquire:
            with pytest.raises(RuntimeError, match="旧 driver 尚未退出"):
                worker_system._reject_residual_start(worker_id)
            acquire.assert_not_called()
    finally:
        worker_system._kernel_runs.pop(worker_id, None)
        strategy_registry.unregister(worker_id)


def test_failed_stop_precheck_does_not_release_start_owners_lock(tmp_path):
    """停止与启动竞争时，停止方回滚不得释放启动方已经持有的所有权。"""
    from worker.strategy_manager import worker_system

    worker_id = 990_102
    owner = worker_ownership.WorkerOwnership(worker_id, data_dir=tmp_path)
    assert owner.acquire()
    worker_system._ownership[worker_id] = owner
    worker_system._starting_workers.add(worker_id)
    try:
        allowed, acquired_new = worker_system.begin_stop_ownership(worker_id)
        assert allowed is True
        assert acquired_new is False
        worker_system.release_prepared_stop(worker_id, acquired_new=acquired_new)
        assert owner.held is True
        assert worker_system._ownership[worker_id] is owner
    finally:
        worker_system._starting_workers.discard(worker_id)
        worker_system._release_ownership(worker_id)


def test_new_stop_owner_rolls_back_even_when_start_precheck_active(tmp_path):
    from worker.strategy_manager import worker_system

    worker_id = 990_103
    worker_system._starting_workers.add(worker_id)
    try:
        allowed, acquired_new = worker_system.begin_stop_ownership(worker_id)
        assert allowed is True and acquired_new is True
        worker_system.release_prepared_stop(worker_id, acquired_new=acquired_new)
        assert worker_id not in worker_system._ownership
    finally:
        worker_system._starting_workers.discard(worker_id)
        worker_system._release_ownership(worker_id)


def test_stop_runner_error_keeps_ownership_when_live_run_remains(tmp_path):
    from worker.strategy_manager import worker_system

    worker_id = 990_104
    owner = worker_ownership.WorkerOwnership(worker_id, data_dir=tmp_path)
    assert owner.acquire()
    worker_system._ownership[worker_id] = owner
    worker_system._kernel_runs[worker_id] = {"thread": threading.Thread()}
    try:
        worker_system.release_prepared_stop(worker_id, acquired_new=True, only_if_idle=True)
        assert owner.held is True
        assert worker_system._ownership[worker_id] is owner
    finally:
        worker_system._kernel_runs.pop(worker_id, None)
        worker_system._release_ownership(worker_id)


@pytest.mark.asyncio
async def test_startup_scan_skips_worker_locked_by_live_process(tmp_path):
    """锁仍被持有说明另一个后端进程拥有该 Worker，不能误标 interrupted。"""
    owner = worker_ownership.WorkerOwnership(101, data_dir=tmp_path)
    assert owner.acquire()

    class _Query:
        def filter(self, *_args):
            return self

        def all(self):
            return [(101,)]

    class _DB:
        def query(self, _model):
            return _Query()

        def close(self):
            pass

    try:
        with (
            patch("collector.db.database.SessionLocal", return_value=_DB()),
            patch("collector.db.database.init_database_config"),
            patch("worker.worker_ownership.get_persistent_dir", return_value=tmp_path),
            patch.object(worker_state_manager, "transition", new=AsyncMock()) as transition,
        ):
            await lifespan_module._mark_interrupted_workers()
            transition.assert_not_awaited()
    finally:
        owner.release()


@pytest.mark.asyncio
async def test_startup_scan_marks_dead_owner_and_releases_lock(tmp_path):
    class _Query:
        def filter(self, *_args):
            return self

        def all(self):
            return [(102,)]

    class _DB:
        def query(self, _model):
            return _Query()

        def close(self):
            pass

    with (
        patch("collector.db.database.SessionLocal", return_value=_DB()),
        patch("collector.db.database.init_database_config"),
        patch("worker.worker_ownership.get_persistent_dir", return_value=tmp_path),
        patch.object(worker_state_manager, "transition", new=AsyncMock(return_value=True)) as transition,
    ):
        await lifespan_module._mark_interrupted_workers()
        transition.assert_awaited_once_with(102, "interrupted", pid=None)

    successor = worker_ownership.WorkerOwnership(102, data_dir=tmp_path)
    assert successor.acquire() is True
    successor.release()


def test_lifespan_starts_dead_driver_monitor():
    """生产 lifespan 必须启动监护；不能只在无人调用的 initialize() 里启动。"""
    source = Path(lifespan_module.__file__).read_text(encoding="utf-8")
    lifespan_start = source.index("async def lifespan")
    startup = source[lifespan_start : source.index("    yield", lifespan_start)]
    assert "worker_system.start_monitoring()" in startup
