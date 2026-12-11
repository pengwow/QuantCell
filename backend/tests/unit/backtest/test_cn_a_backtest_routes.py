"""A 股回测创建、自选组展开与详情 API 契约测试。"""

import json
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import backtest.models  # 注册 backtest_tasks 表
from backtest.routes import _resolve_pool_instrument_ids, router
from collector.db.database import Base, _import_all_models
from collector.db.models import DataPoolBusiness, MarketDataDataset
from market.cn_a import parquet_store
from market.cn_a.akshare_provider import cn_trade_date_to_utc_ns
from market.cn_a.share import cn_a_share_spec, register_cn_a_spec

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "akshare"

CN_ID = "600000.XSHG"
META = {
    "instrument_id": CN_ID,
    "venue": "XSHG",
    "raw_symbol": "600000",
    "currency": "CNY",
    "source": "akshare_tx",
    "adjust": "raw",
    "spec_version": "cn_a_main_board.v1",
    "corporate_actions": {"status": "none_detected"},
    "limitations": ["测试限制"],
}


@pytest.fixture
def db_session():
    _import_all_models()
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture
def client(db_session, monkeypatch):
    @contextmanager
    def fake_db_session():
        yield db_session

    monkeypatch.setattr("backtest.routes.get_db_session", fake_db_session)
    # run_backtest 在函数内延迟 import 同名上下文，必须同时 patch 源模块。
    monkeypatch.setattr("utils.db_session.get_db_session", fake_db_session)
    # precheck_service 顶部 import get_db_session，需要单独 patch 其命名空间绑定。
    monkeypatch.setattr("backtest.precheck_service.get_db_session", fake_db_session)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _payload(**overrides):
    config = {
        "asset_class": "stock",
        "venue": "XSHG",
        "instrument_ids": [CN_ID],
        "interval": "1d",
        "start_time": "2025-12-01",
        "end_time": "2025-12-05",
        "initial_cash": 100_000,
        "capital_mode": "per_symbol",
        "commission_rate": 0.00025,
        "stamp_duty_rate": 0.0005,
        "transfer_fee_rate": 0.00001,
    }
    config.update(overrides)
    return {"strategy_config": {"strategy_name": "fake", "params": {}}, "backtest_config": config}


def test_pool_resolves_raw_cn_codes(monkeypatch):
    monkeypatch.setattr(DataPoolBusiness, "resolve_symbols", staticmethod(lambda pool_id: ["600000", "601318.XSHG"]))

    @contextmanager
    def fake_db():
        yield None

    monkeypatch.setattr("utils.db_session.get_db_session", fake_db)
    assert _resolve_pool_instrument_ids(7, "stock", "XSHG") == ["600000.XSHG", "601318.XSHG"]


def test_pool_rejects_unsupported_cn_board(monkeypatch):
    monkeypatch.setattr(DataPoolBusiness, "resolve_symbols", staticmethod(lambda pool_id: ["688001"]))
    with pytest.raises(HTTPException) as exc:
        _resolve_pool_instrument_ids(7, "stock", "XSHG")
    assert exc.value.status_code == 400
    assert "不支持" in exc.value.detail


def test_pool_rejects_mixed_venues_at_run_creation(client, monkeypatch):
    monkeypatch.setattr(
        "backtest.routes._resolve_pool_instrument_ids",
        lambda pool_id, asset_class, venue: ["600000.XSHG", "000001.XSHE"],
    )
    payload = _payload(instrument_ids=[], pool_id=7)
    response = client.post("/api/v1/backtest/run", json=payload)
    assert response.status_code == 400
    assert "venue" in response.json()["detail"]


def test_cn_precheck_uses_dataset_not_crypto_parquet(client, db_session, monkeypatch):
    import backtest.routes as routes_module

    def fail_provider(*args, **kwargs):
        raise AssertionError("A 股预检不得实例化/查询加密 Parquet provider")

    calendar_payload = json.loads((FIXTURES / "calendar_trade_date_hist_sina.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(
        "market.cn_a.akshare_provider.fetch_cn_trading_calendar",
        lambda: calendar_payload["trade_dates"],
    )
    # patch 原始类：A 股预检走 PrecheckService._check_cn_a，不 import BacktestDataProvider。
    # 若未来有人在 stock 分支加了加密 Parquet provider 调用，这里会立刻触发 AssertionError。
    monkeypatch.setattr("backtest.data_provider.BacktestDataProvider", fail_provider)
    response = client.get(
        "/api/v1/backtest/precheck-data",
        params={"instrument_ids": CN_ID, "intervals": "1d", "asset_class": "stock", "venue": "XSHG"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["all_available"] is False
    assert response.json()["data"]["missing"][0]["symbol"] == "600000"

    db_session.add(
        MarketDataDataset(
            instrument_id=CN_ID,
            venue="XSHG",
            raw_symbol="600000",
            source="akshare_tx",
            data_type="kline",
            interval="1d",
            adjust="raw",
            start_ts=cn_trade_date_to_utc_ns("2025-12-01"),
            end_ts=cn_trade_date_to_utc_ns("2025-12-05"),
        )
    )
    db_session.commit()
    response = client.get(
        "/api/v1/backtest/precheck-data",
        params={"instrument_ids": CN_ID, "intervals": "1d", "asset_class": "stock", "venue": "XSHG"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["all_available"] is True

    # 曾下载 12-01~12-05 不代表覆盖更早的请求区间。
    response = client.get(
        "/api/v1/backtest/precheck-data",
        params={
            "instrument_ids": CN_ID,
            "intervals": "1d",
            "asset_class": "stock",
            "venue": "XSHG",
            "start_date": "2025-11-01",
            "end_date": "2025-12-05",
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["all_available"] is False
    assert data["missing"][0]["requested_start"] == "2025-11-03"
    assert data["missing"][0]["requested_end"] == "2025-12-05"

    # 周末端点按区间首末交易日比较，不应误报缺失。
    response = client.get(
        "/api/v1/backtest/precheck-data",
        params={
            "instrument_ids": CN_ID,
            "intervals": "1d",
            "asset_class": "stock",
            "venue": "XSHG",
            "start_date": "2025-11-29",
            "end_date": "2025-12-07",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["all_available"] is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"base_currency": "USDT"},
        {"capital_mode": "shared"},
        {"interval": "1h"},
        {"runner": "python"},
        {"instrument_ids": ["688001.XSHG"]},
        {"start_time": "2025-12-05", "end_time": "2025-12-01"},
    ],
)
def test_invalid_cn_config_returns_422(client, overrides):
    response = client.post("/api/v1/backtest/run", json=_payload(**overrides))
    assert response.status_code == 422


def test_run_persists_full_id_and_cn_fees(client, db_session, monkeypatch):
    register_cn_a_spec(db_session, cn_a_share_spec(CN_ID))
    monkeypatch.setattr("backtest.routes.pool_enabled", lambda: False)
    monkeypatch.setattr("backtest.routes.run_backtest_task", lambda *args, **kwargs: {"status": "completed"})
    monkeypatch.setattr("backtest.routes.notify_backtest_result", lambda *args, **kwargs: None)

    class NoopThread:
        def __init__(self, target, **kwargs):
            self.target = target

        def start(self):
            # 创建接口只验证任务落库；不实际执行后台回测，避免测试线程与 TestClient 互等。
            return None

    monkeypatch.setattr("threading.Thread", NoopThread)
    response = client.post("/api/v1/backtest/run", json=_payload())
    assert response.status_code == 200, response.text
    task_id = response.json()["data"]["task_id"]

    from backtest.models import BacktestTask

    task = db_session.query(BacktestTask).filter_by(id=task_id).one()
    config = json.loads(task.backtest_config)
    assert config["instrument_ids"] == [CN_ID]
    assert config["asset_class"] == "stock"
    assert config["venue"] == "XSHG"
    assert config["instrument_class"] == "equity"
    assert config["base_currency"] == "CNY"
    assert config["commission_rate"] == 0.00025
    assert config["stamp_duty_rate"] == 0.0005
    assert config["transfer_fee_rate"] == 0.00001


def test_real_service_kernel_result_end_to_end(client, db_session, monkeypatch, tmp_path):
    """不 mock Kernel/数据门禁：服务 → 专用表 → 原生 Kernel → 结果 JSON/详情。"""
    days = ["2025-12-01", "2025-12-02", "2025-12-03", "2025-12-04", "2025-12-05"]
    register_cn_a_spec(db_session, cn_a_share_spec(CN_ID))
    # 行情写临时 parquet 根（回测从 parquet 读，不再读专用表）
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    parquet_store.save_bars(
        CN_ID,
        pd.DataFrame(
            [
                {
                    "timestamp": cn_trade_date_to_utc_ns(day),
                    "open": 10.0,
                    "high": 10.2,
                    "low": 9.8,
                    "close": 10.0,
                    "volume": 1_000_000,
                    "amount": 10_000_000,
                    "source": "akshare_tx",
                }
                for day in days
            ]
        ),
    )
    db_session.add(
        MarketDataDataset(
            instrument_id=CN_ID,
            venue="XSHG",
            raw_symbol="600000",
            source="akshare_tx",
            data_type="kline",
            interval="1d",
            adjust="raw",
            start_ts=cn_trade_date_to_utc_ns(days[0]),
            end_ts=cn_trade_date_to_utc_ns(days[-1]),
            provider_version="1.20.74",
        )
    )
    db_session.commit()

    calendar = json.loads((FIXTURES / "calendar_trade_date_hist_sina.json").read_text(encoding="utf-8"))
    dividend = pd.DataFrame(
        json.loads((FIXTURES / "stock_history_dividend_detail_600000.json").read_text(encoding="utf-8"))["rows"]
    )
    monkeypatch.setattr("market.cn_a.akshare_provider.fetch_cn_trading_calendar", lambda: calendar["trade_dates"])
    monkeypatch.setattr(
        "market.cn_a.akshare_provider.fetch_cn_corporate_actions",
        lambda raw: (dividend, pd.DataFrame(columns=["公告日期", "配股方案", "除权日"])),
    )
    monkeypatch.setattr(
        "market.cn_a.akshare_provider.fetch_cn_share_changes",
        lambda raw, start, end: pd.DataFrame(columns=["公告日期", "变动日期", "变动原因"]),
    )

    class BuyOnce:
        def __init__(self):
            self.n = 0
            self.config = SimpleNamespace(name="buy-once", instrument_id=CN_ID)

        def on_start(self, ctx=None):
            return None

        def on_bar(self, bar, ctx=None):
            from strategy.core import Action, ActionType

            self.n += 1
            if self.n == 1:
                return Action(ActionType.Buy, 1.0, 100.0, "buy-once", 0)
            return Action(ActionType.Hold, 0.0, 0.0, "buy-once", 0)

    monkeypatch.setattr(
        "backtest.strategy_loader_service.StrategyLoaderService.load_strategy",
        staticmethod(lambda **kwargs: BuyOnce()),
    )
    monkeypatch.setattr("backtest.engine_service.EventDrivenBacktestService._load_funding", lambda *args: None)

    from backtest.service import BacktestService

    config = _payload(initial_cash=100_000)["backtest_config"]
    task_id = "cn-real-kernel-e2e"
    service = BacktestService()
    service.create_task(
        strategy_name="buy-once",
        strategy_params={},
        instrument_ids=[CN_ID],
        timeframes=["1d"],
        engine_type="event",
        config=config,
        task_id=task_id,
    )
    outcome = service.run_backtest(task_id=task_id)
    assert outcome["status"] == "completed", outcome.get("message")
    result = outcome["results"][f"{CN_ID}_1d"]
    assert result["instrument_id"] == CN_ID
    assert result["currency"] == "CNY"
    assert result["fills_detail"], "真实 Kernel 成交必须进入格式化结果"
    assert result["positions"], "末态持仓必须从 final_positions 进入格式化结果"
    assert result["positions"][0]["instrument_id"] == CN_ID
    assert result["positions"][0]["quantity"] > 0
    assert result["positions"][0]["currency"] == "CNY"
    assert result["equity_curve"], "真实 Kernel 权益曲线必须进入格式化结果"
    assert result["market_metadata"]["spec_version"] == "cn_a_main_board.v1"
    metrics = {item["key"]: item["value"] for item in result["metrics"]}
    assert metrics["total_commission"] > 0
    assert metrics["final_equity"] > 0
    assert outcome["results"]["fee_model"]["currency"] == "CNY"


def test_detail_returns_cn_metadata_and_currency(client, db_session, monkeypatch):
    from backtest.routes import backtest_service

    task_id = "cn-detail-1"
    backtest_service.create_task(
        strategy_name="fake",
        strategy_params={},
        instrument_ids=[CN_ID],
        timeframes=["1d"],
        engine_type="event",
        config={},
        task_id=task_id,
    )
    result = {
        "status": "completed",
        "results": {
            "fee_model": {"stamp_duty_sides": "sell_only", "currency": "CNY"},
            "currency": "CNY",
            f"{CN_ID}_1d": {
                "instrument_id": CN_ID,
                "currency": "CNY",
                "market_metadata": META,
                "orders_rejected_by_reason": {"insufficient_margin": 2},
                "metrics": [],
                "trades": [],
                "equity_curve": [],
            },
        },
    }
    backtest_service._save_result(task_id, result)

    from backtest.models import BacktestTask

    with db_session.begin():
        db_session.add(
            BacktestTask(
                id=task_id,
                strategy_name="fake",
                backtest_config=json.dumps(_payload()["backtest_config"]),
                status="completed",
            )
        )

    response = client.get(f"/api/v1/backtest/{task_id}")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["instrument_ids"] == [CN_ID]
    assert data["selected_instrument_id"] == CN_ID
    assert data["currency"] == "CNY"
    assert data["fee_model"]["stamp_duty_sides"] == "sell_only"
    assert data["market_metadata"]["source"] == "akshare_tx"
    assert data["market_metadata"]["spec_version"] == "cn_a_main_board.v1"
    assert data["orders_rejected_by_reason"] == {"insufficient_margin": 2}

    from backtest import report_service

    monkeypatch.setattr(report_service, "BacktestService", lambda: backtest_service)
    report = report_service.render_backtest_report(task_id, CN_ID)
    assert "数据与费用" in report  # 标题已泛化为市场中性（cn_a/us 共用）
    assert "cn_a_main_board.v1" in report
    assert "仅卖出" in report
    assert "不代表已完整处理公司行为" in report


def test_detail_normalizes_legacy_cn_a_metadata(client, db_session):
    """历史结果兼容：旧落库结果用 cn_a_metadata 键，详情读取侧归一为 market_metadata。"""
    from backtest.models import BacktestTask
    from backtest.routes import backtest_service

    task_id = "cn-legacy-meta"
    backtest_service.create_task(
        strategy_name="fake",
        strategy_params={},
        instrument_ids=[CN_ID],
        timeframes=["1d"],
        engine_type="event",
        config={},
        task_id=task_id,
    )
    backtest_service._save_result(
        task_id,
        {
            "status": "completed",
            "results": {
                "currency": "CNY",
                f"{CN_ID}_1d": {
                    "instrument_id": CN_ID,
                    "currency": "CNY",
                    "cn_a_metadata": META,  # 旧键名（历史落库结果）
                    "metrics": [],
                    "trades": [],
                    "equity_curve": [],
                },
            },
        },
    )
    with db_session.begin():
        db_session.add(
            BacktestTask(
                id=task_id,
                strategy_name="fake",
                backtest_config=json.dumps(_payload()["backtest_config"]),
                status="completed",
            )
        )
    response = client.get(f"/api/v1/backtest/{task_id}")
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["market_metadata"]["spec_version"] == "cn_a_main_board.v1"
    assert data["market_metadata"]["source"] == "akshare_tx"
