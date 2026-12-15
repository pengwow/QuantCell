"""回测任务 JSON：并发状态/摘要更新不得互相覆盖，写入必须原子完整。"""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backtest.service import BacktestService


def _service(tmp_path: Path) -> BacktestService:
    svc = BacktestService()
    svc.results_dir = tmp_path / "results"
    svc.results_dir.mkdir(parents=True, exist_ok=True)
    return svc


def _task_file(svc: BacktestService, task_id: str) -> Path:
    tasks_dir = svc.results_dir.parent / "backtest_tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    return tasks_dir / f"task_{task_id}.json"


def test_concurrent_status_updates_keep_valid_json(tmp_path):
    svc = _service(tmp_path)
    task_id = "t1"
    task_file = _task_file(svc, task_id)
    task_file.write_text(json.dumps({"id": task_id, "status": "pending", "summary": {}}), encoding="utf-8")

    statuses = ["running", "completed", "failed", "stopped"] * 10

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda s: svc._update_task_status(task_id, s), statuses))

    # 最终文件仍是完整 JSON，且 status 是某个合法终态；updated_at 存在
    data = json.loads(task_file.read_text(encoding="utf-8"))
    assert data["status"] in statuses
    assert data["id"] == task_id
    assert "updated_at" in data
    # 不应残留 .tmp 文件
    assert not list(tmp_path.glob("*.tmp"))


def test_save_result_is_atomic_and_parseable(tmp_path):
    svc = _service(tmp_path)
    task_id = "t2"
    result_file = svc.results_dir / f"result_{task_id}.json"

    svc._save_result(task_id, {"metrics": [{"key": "total_return", "value": 0.1}], "nested": {"a": 1}})

    data = json.loads(result_file.read_text(encoding="utf-8"))
    assert data["nested"]["a"] == 1
    assert not list(tmp_path.glob("*.tmp"))


def test_atomic_write_leaves_no_truncated_content_on_replace(tmp_path):
    from utils.atomic_io import atomic_write_json

    target = tmp_path / "task.json"
    target.write_text('{"old": true}', encoding="utf-8")
    payload = {"large": list(range(5000))}
    atomic_write_json(target, payload)
    assert json.loads(target.read_text(encoding="utf-8")) == payload
