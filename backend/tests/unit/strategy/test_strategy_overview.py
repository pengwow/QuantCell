"""策略总览聚合端点单测（/api/v1/strategy/overview 的 service 层）。

用真实 SQLAlchemy 模型（strategies / workers）建内存库，只替换 DB 会话入口；
回测任务与「累计回测 N 次」同源走 data/backtest_tasks/task_*.json（patch 到 tmp_path）。
"""

import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from strategy.service import StrategyService

STRATEGY_SOURCE = '''"""测试策略 {name}"""


class Config:
    def __init__(self, mode: str = "heuristic"):
        self.mode = mode


class {cls}Strategy:
    pass
'''


@pytest.fixture
def env(tmp_path, monkeypatch):
    """真实模型 + 内存 SQLite；策略文件/回测结果目录都落到 tmp_path。"""
    from collector.db.database import Base, _import_all_models

    _import_all_models()
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    @contextmanager
    def _session():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    # service 在函数内 import get_db_session，patch 模块属性即可覆盖
    monkeypatch.setattr("utils.db_session.get_db_session", _session)

    import strategy.service as service_module

    # 顶层 conftest 的 _isolate_backtest_task_storage 也会建同名目录
    results_dir = tmp_path / "backtest_results"
    results_dir.mkdir(exist_ok=True)
    tasks_dir = tmp_path / "backtest_tasks"
    tasks_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(service_module, "_BACKTEST_TASKS_DIR", tasks_dir)

    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir()
    service = StrategyService()
    service.strategy_dir = strategies_dir

    return SimpleNamespace(
        service=service,
        factory=session_factory,
        strategies_dir=strategies_dir,
        results_dir=results_dir,
        tasks_dir=tasks_dir,
    )


def add_strategy(env, name: str) -> None:
    cls = name.title().replace("_", "")
    (env.strategies_dir / f"{name}.py").write_text(STRATEGY_SOURCE.format(name=name, cls=cls), encoding="utf-8")


def add_worker(
    env,
    name: str,
    strategy_name: str,
    status: str,
    *,
    interval: str | None = None,
    instrument_ids: list[str] | None = None,
    trading_mode: str = "paper",
) -> None:
    from worker.models import Worker

    config: dict = {
        "instruments_config": {"type": "instruments", "instrument_ids": instrument_ids or []},
        "trading_mode": trading_mode,
    }
    if interval is not None:
        config["interval"] = interval
    with env.factory() as db:
        db.add(
            Worker(
                name=name,
                strategy_name=strategy_name,
                status=status,
                trading_config=json.dumps(config),
            )
        )
        db.commit()


def add_task(
    env,
    task_id: str,
    strategy_name: str,
    status: str,
    created_at: datetime,
    total_return: float | None = None,
) -> None:
    """写一条回测任务文件（回测中心与策略总览共用的唯一事实来源）。"""
    task = {
        "id": task_id,
        "strategy_name": strategy_name,
        "status": status,
        "created_at": created_at.isoformat(),
        "timeframes": ["1h"],
        "instrument_ids": ["BTCUSDT.BINANCE"],
    }
    if total_return is not None:
        task["metrics_summary"] = {"total_return": total_return, "max_drawdown": None}
    (env.tasks_dir / f"task_{task_id}.json").write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")


def item_of(env, name: str) -> dict:
    overview = env.service.list_strategies_overview()
    return next(row for row in overview if row["name"] == name)


def test_no_worker_is_undeployed(env):
    add_strategy(env, "idle")

    row = item_of(env, "idle")

    assert row["state"] == "undeployed"
    assert row["worker_count"] == 0
    assert row["interval"] is None
    assert row["instrument_ids"] == []
    assert row["latest_backtest"] is None
    assert row["kind"] == "rule"


def test_running_paper_is_paper_and_passes_config_through(env):
    add_strategy(env, "paper_only")
    add_worker(
        env,
        "w-paper",
        "paper_only",
        "running",
        interval="1h",
        instrument_ids=["BTCUSDT.BINANCE"],
        trading_mode="paper",
    )

    row = item_of(env, "paper_only")

    assert row["state"] == "paper"
    assert row["worker_count"] == 1
    assert row["interval"] == "1h"
    assert row["instrument_ids"] == ["BTCUSDT.BINANCE"]


def test_running_live_wins_over_paper(env):
    add_strategy(env, "mixed_run")
    add_worker(env, "w-mixed-paper", "mixed_run", "running", interval="4h", trading_mode="paper")
    add_worker(env, "w-mixed-live", "mixed_run", "running", interval="1h", trading_mode="live")

    row = item_of(env, "mixed_run")

    assert row["state"] == "live"
    assert row["worker_count"] == 2
    # interval 取最活跃（running-live）的 worker
    assert row["interval"] == "1h"


def test_paused_worker_is_paused(env):
    add_strategy(env, "paused_s")
    add_worker(env, "w-paused", "paused_s", "paused", interval="15m", trading_mode="paper")

    row = item_of(env, "paused_s")

    assert row["state"] == "paused"
    assert row["worker_count"] == 1


def test_multi_worker_interval_most_active_and_instrument_ids_union(env):
    add_strategy(env, "multi_w")
    # 更活跃的 running-paper 带一个标的，paused 的旧 worker 带另一个标的和 4h 周期
    add_worker(env, "w-multi-a", "multi_w", "running", interval="1h", instrument_ids=["BTCUSDT.BINANCE"])
    add_worker(env, "w-multi-b", "multi_w", "paused", interval="4h", instrument_ids=["ETHUSDT.BINANCE"])

    row = item_of(env, "multi_w")

    assert row["interval"] == "1h"
    assert row["instrument_ids"] == ["BTCUSDT.BINANCE", "ETHUSDT.BINANCE"]
    assert row["worker_count"] == 2
    assert row["state"] == "paper"


def test_latest_backtest_picks_newest_task_and_reads_total_return(env):
    add_strategy(env, "bt_newest")
    now = datetime.now()
    add_task(env, "task-old", "bt_newest", "failed", now - timedelta(days=2), total_return=1.5)
    add_task(env, "task-new", "bt_newest", "completed", now, total_return=3.5)

    row = item_of(env, "bt_newest")

    assert row["latest_backtest"]["status"] == "completed"
    assert row["latest_backtest"]["total_return"] == pytest.approx(3.5)
    assert row["latest_backtest"]["created_at"].startswith(now.isoformat()[:19])
    # 详情块 footer「累计回测 N 次」= 回测中心能列出的任务条数（不是列表样本、也不是只算最新一条）
    assert row["backtest_count"] == 2


def test_latest_backtest_total_return_is_null_when_summary_missing(env):
    add_strategy(env, "bt_missing")
    add_task(env, "task-missing", "bt_missing", "completed", datetime.now())

    row = item_of(env, "bt_missing")

    assert row["latest_backtest"]["status"] == "completed"
    assert row["latest_backtest"]["total_return"] is None


def test_backtest_count_ignores_db_rows_without_task_file(env):
    """DB 里「只落库未落盘」的残留行不能计入累计回测次数（否则点进去条数对不上）。"""
    from backtest.models import BacktestTask

    add_strategy(env, "bt_ghost")
    add_task(env, "task-real", "bt_ghost", "completed", datetime.now(), total_return=2.0)
    with env.factory() as db:
        db.add(BacktestTask(id="ghost", strategy_name="bt_ghost", backtest_config="{}", status="failed"))
        db.commit()

    row = item_of(env, "bt_ghost")

    assert row["backtest_count"] == 1


def test_kind_llm_from_parameters_mode_marker(env):
    from strategy.models import Strategy

    add_strategy(env, "llm_sig")
    with env.factory() as db:
        db.add(
            Strategy(
                name="llm_sig",
                parameters=json.dumps(
                    [
                        {
                            "name": "mode",
                            "type": "str",
                            "default": "llm",
                            "description": "",
                            "required": False,
                        }
                    ]
                ),
            )
        )
        db.commit()

    row = item_of(env, "llm_sig")

    assert row["kind"] == "llm"


def test_overview_route_returns_code_message_data(env, monkeypatch):
    from strategy import routes as strategy_routes

    add_strategy(env, "route_s")
    monkeypatch.setattr(strategy_routes, "get_strategy_service", lambda: env.service)

    response = strategy_routes.get_strategy_overview()
    body = response.model_dump()

    assert body["code"] == 0
    assert isinstance(body["data"]["strategies"], list)
    assert body["data"]["strategies"][0]["name"] == "route_s"
    assert body["data"]["strategies"][0]["state"] == "undeployed"
