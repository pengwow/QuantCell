"""IF 期货报告在单合约/多合约详情 API 中按原账户结构返回。"""

import json
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import backtest.models
from backtest.models import BacktestTask
from backtest.routes import router
from backtest.schemas import CffexIfAccountConfig
from collector.db.database import Base, _import_all_models

IF2512 = "IF2512.CFFEX"
IF2601 = "IF2601.CFFEX"


@pytest.fixture
def detail_client(monkeypatch):
    _import_all_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(BacktestTask(id="if-task", strategy_name="fake", backtest_config="{}", status="completed"))
        session.commit()

        @contextmanager
        def fake_db():
            yield session

        monkeypatch.setattr("utils.db_session.get_db_session", fake_db)
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)
        yield client


def _report(instrument_id: str, equity: float) -> dict:
    return {
        "accounts": [{"instrument_id": instrument_id, "equity": equity, "position": 0.0}],
        "settlements": [{"instrument_id": instrument_id, "trade_date": "2025-12-19", "cash_delta": 3000.0}],
        "risk_events": [
            {
                "instrument_id": instrument_id,
                "event_type": "delivery",
                "trade_date": "2025-12-19",
                "price": 4020.0,
                "quantity": 1.0,
            }
        ],
    }


def _save_result(monkeypatch, results: dict):
    monkeypatch.setattr(
        "backtest.routes.backtest_service.get_result", lambda task_id: {"status": "completed", "results": results}
    )


def test_single_detail_returns_futures_and_metadata(detail_client, monkeypatch):
    report = _report(IF2512, 1_206_000.0)
    _save_result(
        monkeypatch,
        {
            "fee_model": {"margin_rate": 0.1},
            # 顶层 metadata 也带 instrument_id；它不能覆盖同 ID 的真实 entry。
            "market_metadata": {"instrument_id": IF2512, "multiplier": 300, "last_trade_date": "2025-12-19"},
            f"{IF2512}_1d": {
                "instrument_id": IF2512,
                "futures": report,
                "market_metadata": {"multiplier": 300, "last_trade_date": "2025-12-19"},
            },
        },
    )

    response = detail_client.get("/api/v1/backtest/if-task", params={"instrument_id": IF2512})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["futures"] == report
    assert data["fee_model"] == {"margin_rate": 0.1}
    assert data["market_metadata"]["last_trade_date"] == "2025-12-19"


def test_portfolio_detail_keeps_independent_accounts_by_instrument(detail_client, monkeypatch):
    first = _report(IF2512, 1_206_000.0)
    second = _report(IF2601, 1_198_000.0)
    _save_result(
        monkeypatch,
        {
            "results_by_instrument": {
                IF2512: {"instrument_id": IF2512, "futures": first},
                IF2601: {"instrument_id": IF2601, "futures": second},
            },
            "portfolio": {"futures": {IF2512: first, IF2601: second}},
        },
    )

    response = detail_client.get("/api/v1/backtest/if-task", params={"instrument_id": "all"})
    assert response.status_code == 200, response.text
    futures = response.json()["data"]["futures"]
    assert set(futures) == {IF2512, IF2601}
    assert futures[IF2512]["accounts"][0]["equity"] == 1_206_000.0
    assert futures[IF2601]["accounts"][0]["equity"] == 1_198_000.0
    # 各 ID 独立报告，测试同时确保没有把两个资金池合成一个 accounts 数组。
    assert len(futures[IF2512]["risk_events"]) == 1
    assert len(futures[IF2601]["settlements"]) == 1


def test_single_detail_returns_order_counts(detail_client, monkeypatch):
    """单品种视图的订单计数与原因映射必须来自同一个品种条目。"""
    _save_result(
        monkeypatch,
        {
            f"{IF2512}_1d": {
                "instrument_id": IF2512,
                "orders_accepted": 12,
                "orders_rejected": 3,
                "orders_cancelled": 2,
                "orders_rejected_by_reason": {"insufficient_margin": 3},
            },
        },
    )

    data = detail_client.get("/api/v1/backtest/if-task", params={"instrument_id": IF2512}).json()["data"]
    assert data["orders_accepted"] == 12
    assert data["orders_rejected"] == 3
    assert data["orders_cancelled"] == 2
    assert data["orders_rejected_by_reason"] == {"insufficient_margin": 3}


def test_portfolio_detail_uses_portfolio_order_counts_not_sum_of_copies(detail_client, monkeypatch):
    """共享账户下品种条目可能复制同一组账户计数，组合视图只能读 portfolio 原始值。"""
    _save_result(
        monkeypatch,
        {
            "results_by_instrument": {
                IF2512: {
                    "instrument_id": IF2512,
                    "orders_accepted": 8,
                    "orders_rejected": 1,
                    "orders_cancelled": 0,
                    "orders_rejected_by_reason": {"other": 1},
                },
                IF2601: {
                    "instrument_id": IF2601,
                    # 共享账户副本：与第一份相同，求和会翻倍
                    "orders_accepted": 8,
                    "orders_rejected": 1,
                    "orders_cancelled": 0,
                    "orders_rejected_by_reason": {"other": 1},
                },
            },
            "portfolio": {
                "orders_accepted": 8,
                "orders_rejected": 1,
                "orders_cancelled": 0,
                "orders_rejected_by_reason": {"other": 1},
            },
        },
    )

    data = detail_client.get("/api/v1/backtest/if-task", params={"instrument_id": "all"}).json()["data"]
    assert data["orders_accepted"] == 8
    assert data["orders_rejected"] == 1
    assert data["orders_cancelled"] == 0
    assert data["orders_rejected_by_reason"] == {"other": 1}


def test_shared_portfolio_without_order_block_uses_single_account_copy(detail_client, monkeypatch):
    """旧中间版本 portfolio 无计数，但 shared 的品种条目复制同一账户值：不得求和翻倍。"""
    _save_result(
        monkeypatch,
        {
            "capital_mode": "shared",
            "results_by_instrument": {
                IF2512: {
                    "instrument_id": IF2512,
                    "orders_accepted": 8,
                    "orders_rejected": 1,
                    "orders_cancelled": 0,
                    "orders_rejected_by_reason": {"other": 1},
                },
                IF2601: {
                    "instrument_id": IF2601,
                    "orders_accepted": 8,
                    "orders_rejected": 1,
                    "orders_cancelled": 0,
                    "orders_rejected_by_reason": {"other": 1},
                },
            },
            "portfolio": {"metrics": []},
        },
    )

    data = detail_client.get("/api/v1/backtest/if-task", params={"instrument_id": "all"}).json()["data"]
    assert data["orders_accepted"] == 8
    assert data["orders_rejected"] == 1
    assert data["orders_cancelled"] == 0
    assert data["orders_rejected_by_reason"] == {"other": 1}


def test_shared_portfolio_partial_counts_fall_back_per_field(detail_client, monkeypatch):
    """portfolio 只有 accepted 时，其余计数与原因仍从共享账户副本逐字段回退。"""
    _save_result(
        monkeypatch,
        {
            "capital_mode": "shared",
            "results_by_instrument": {
                IF2512: {
                    "instrument_id": IF2512,
                    "orders_accepted": 8,
                    "orders_rejected": 1,
                    "orders_cancelled": 2,
                    "orders_rejected_by_reason": {"other": 1},
                },
                IF2601: {
                    "instrument_id": IF2601,
                    "orders_accepted": 8,
                    "orders_rejected": 1,
                    "orders_cancelled": 2,
                    "orders_rejected_by_reason": {"other": 1},
                },
            },
            "portfolio": {"orders_accepted": 8},
        },
    )

    data = detail_client.get("/api/v1/backtest/if-task", params={"instrument_id": "all"}).json()["data"]
    assert (data["orders_accepted"], data["orders_rejected"], data["orders_cancelled"]) == (8, 1, 2)
    assert data["orders_rejected_by_reason"] == {"other": 1}


def test_independent_pool_portfolio_reasons_only_still_sums_counts(detail_client, monkeypatch):
    """portfolio 只有原因映射时，三项计数仍按独立品种条目求和。"""
    _save_result(
        monkeypatch,
        {
            "results_by_instrument": {
                IF2512: {"instrument_id": IF2512, "orders_accepted": 3, "orders_rejected": 1, "orders_cancelled": 0},
                IF2601: {"instrument_id": IF2601, "orders_accepted": 4, "orders_rejected": 2, "orders_cancelled": 1},
            },
            "portfolio": {"orders_rejected_by_reason": {"other": 3}},
        },
    )

    data = detail_client.get("/api/v1/backtest/if-task", params={"instrument_id": "all"}).json()["data"]
    assert (data["orders_accepted"], data["orders_rejected"], data["orders_cancelled"]) == (7, 3, 1)
    assert data["orders_rejected_by_reason"] == {"other": 3}


def test_portfolio_detail_sums_order_counts_for_independent_pools(detail_client, monkeypatch):
    """独立资金池没有 portfolio 账户块时，组合计数按品种条目求和。"""
    _save_result(
        monkeypatch,
        {
            "results_by_instrument": {
                IF2512: {"instrument_id": IF2512, "orders_accepted": 3, "orders_rejected": 1, "orders_cancelled": 0},
                IF2601: {"instrument_id": IF2601, "orders_accepted": 4, "orders_rejected": 2, "orders_cancelled": 1},
            },
        },
    )

    data = detail_client.get("/api/v1/backtest/if-task", params={"instrument_id": "all"}).json()["data"]
    assert data["orders_accepted"] == 7
    assert data["orders_rejected"] == 3
    assert data["orders_cancelled"] == 1


def test_legacy_detail_without_order_counts_defaults_to_zero(detail_client, monkeypatch):
    _save_result(monkeypatch, {f"{IF2512}_1d": {"instrument_id": IF2512}})

    data = detail_client.get("/api/v1/backtest/if-task", params={"instrument_id": IF2512}).json()["data"]
    assert data["orders_accepted"] == 0
    assert data["orders_rejected"] == 0
    assert data["orders_cancelled"] == 0
    assert data["orders_rejected_by_reason"] == {}


def test_run_persists_and_dispatches_frozen_futures_account(detail_client, monkeypatch):
    import backtest.routes as routes_module

    captured = {}
    monkeypatch.setattr(routes_module, "pool_enabled", lambda: True)
    monkeypatch.setattr(routes_module.backtest_service, "create_task", lambda **kwargs: captured.update(task=kwargs))
    monkeypatch.setattr(
        routes_module.backtest_job_manager,
        "submit",
        lambda task_id, name, params, config: captured.update(task_id=task_id, config=config),
    )
    account = CffexIfAccountConfig(margin_rate=0.12, close_today_fee_rate=0.00023)
    response = detail_client.post(
        "/api/v1/backtest/run",
        json={
            "strategy_config": {"strategy_name": "fake", "params": {}},
            "backtest_config": {
                "asset_class": "futures",
                "venue": "CFFEX",
                "instrument_ids": [IF2512],
                "interval": "1d",
                "start_time": "2025-12-01",
                "end_time": "2025-12-19",
                "initial_cash": 1_200_000,
                "capital_mode": "per_symbol",
                "runner": "kernel",
                "leverage": 1,
                "futures_account": account.model_dump(),
            },
        },
    )
    assert response.status_code == 200, response.text
    assert captured["config"]["futures_account"]["margin_rate"] == 0.12
    assert captured["config"]["futures_account"]["close_today_fee_rate"] == 0.00023
    assert captured["config"]["instrument_class"] == "futures"

    task_id = response.json()["data"]["task_id"]
    # 通过详情接口读回 DB 中冻结的配置，避免依赖 fixture 内部 session。
    detail = detail_client.get(f"/api/v1/backtest/{task_id}")
    assert detail.status_code == 200
    stored = detail.json()["data"]["backtest_config"]
    if isinstance(stored, str):
        stored = json.loads(stored)
    assert stored["futures_account"]["margin_rate"] == 0.12
    assert stored["instrument_class"] == "futures"
