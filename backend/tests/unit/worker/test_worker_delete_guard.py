"""运行中 Worker 禁止直接删除：避免 DB 行消失但驱动线程仍在交易。"""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from worker.core_service import WorkerCoreService
from worker.exceptions import WorkerNotFoundException, WorkerRunningException


def _service_with_status(status: str):
    svc = WorkerCoreService.__new__(WorkerCoreService)
    worker = SimpleNamespace(id=1, status=status)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = worker

    @contextmanager
    def fake_db():
        yield db

    svc.get_db = fake_db
    return svc, db


@pytest.mark.parametrize("status", ["starting", "running", "stopping", "restarting"])
def test_reject_active_worker_delete(status):
    svc, db = _service_with_status(status)
    with patch("worker.strategy_manager.worker_system") as system:
        system._starting_workers = set()
        system._stopping_workers = set()
        with pytest.raises(WorkerRunningException) as exc:
            svc.delete_worker(1)
    assert exc.value.code == 409
    db.delete.assert_not_called()


@pytest.mark.parametrize("status", ["stopped", "error", "interrupted"])
def test_allow_terminal_worker_delete(status):
    svc, db = _service_with_status(status)
    with patch("worker.strategy_manager.worker_system") as system:
        system._starting_workers = set()
        system._stopping_workers = set()
        assert svc.delete_worker(1) is True
    db.delete.assert_called_once()


def test_transient_set_blocks_even_if_db_status_stale():
    svc, db = _service_with_status("stopped")
    with patch("worker.strategy_manager.worker_system") as system:
        system._starting_workers = {1}
        system._stopping_workers = set()
        with pytest.raises(WorkerRunningException):
            svc.delete_worker(1)
    db.delete.assert_not_called()


def test_missing_worker_404():
    svc, _ = _service_with_status("stopped")
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None

    @contextmanager
    def fake_db():
        yield db

    svc.get_db = fake_db
    with patch("worker.strategy_manager.worker_system"):
        with pytest.raises(WorkerNotFoundException):
            svc.delete_worker(1)
