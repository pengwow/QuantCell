"""标的目录 API 冒烟测试。"""

from __future__ import annotations

from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import strategy.models
import worker.models
from collector.api.instruments import router
from collector.db.database import Base, get_db
from collector.db.instrument_catalog import ensure_instrument_view
from collector.db.models import StockInstrument


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[StockInstrument.__table__])
    with engine.begin() as connection:
        # 视图 UNION 三张表，这里只建 stock 时无法建视图；用原生 SQL 建最小视图
        connection.exec_driver_sql(
            "CREATE VIEW instruments AS SELECT instrument_id, asset_class, instrument_class, "
            "venue, raw_symbol, name, status, listed_at, delisted_at FROM stock_instruments"
        )
    session = sessionmaker(bind=engine)()
    session.add(
        StockInstrument(
            instrument_id="600519.XSHG",
            asset_class="stock",
            instrument_class="equity",
            venue="XSHG",
            raw_symbol="600519",
            name="贵州茅台",
            status="active",
            board="主板",
            lot_size=100,
            currency="CNY",
            listed_at=date(2001, 8, 27),
        )
    )
    session.add(
        StockInstrument(
            instrument_id="AAPL.XNAS",
            asset_class="stock",
            instrument_class="equity",
            venue="XNAS",
            raw_symbol="AAPL",
            name="Apple Inc.",
            status="active",
            lot_size=1,
            currency="USD",
        )
    )
    session.commit()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: session
    with TestClient(app) as test_client:
        yield test_client
    session.close()


def test_list_stock(client):
    response = client.get("/data/instruments", params={"asset_class": "stock", "board": "主板"})
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["total"] == 1
    assert body["data"]["items"][0]["instrument_id"] == "600519.XSHG"
    assert body["data"]["items"][0]["attributes"]["board"] == "主板"


def test_detail_stock(client):
    response = client.get("/data/instruments/600519.XSHG")
    assert response.status_code == 200
    assert response.json()["data"]["name"] == "贵州茅台"


def test_detail_missing_404(client):
    assert client.get("/data/instruments/999999.XSHG").status_code == 404


def test_detail_invalid_400(client):
    assert client.get("/data/instruments/600519").status_code == 400


def test_board_without_stock_400(client):
    response = client.get("/data/instruments", params={"board": "主板"})
    assert response.status_code == 400


def test_list_stock_filtered_by_instrument_ids(client):
    """自选组过滤：只返回白名单里的 instrument_id，且 total 按白名单算。"""
    response = client.get(
        "/data/instruments",
        params={"asset_class": "stock", "instrument_ids": "600519.XSHG,999999.XSHG"},
    )
    assert response.status_code == 200
    body = response.json()["data"]
    assert body["total"] == 1
    assert [item["instrument_id"] for item in body["items"]] == ["600519.XSHG"]


def test_list_instrument_ids_empty_string_is_ignored(client):
    response = client.get("/data/instruments", params={"asset_class": "stock", "instrument_ids": ""})
    assert response.status_code == 200
    assert response.json()["data"]["total"] >= 1


def test_list_stock_by_market(client):
    """market 过滤把 A 股与美股拆开，互不混排。"""
    us = client.get("/data/instruments", params={"asset_class": "stock", "market": "us"}).json()
    assert [item["instrument_id"] for item in us["data"]["items"]] == ["AAPL.XNAS"]
    assert us["data"]["items"][0]["attributes"]["currency"] == "USD"

    cn = client.get("/data/instruments", params={"asset_class": "stock", "market": "cn_a"}).json()
    assert [item["instrument_id"] for item in cn["data"]["items"]] == ["600519.XSHG"]


def test_market_requires_stock_asset_class(client):
    assert client.get("/data/instruments", params={"asset_class": "crypto", "market": "us"}).status_code == 400
    assert client.get("/data/instruments", params={"market": "us"}).status_code == 400


def test_unknown_market_400(client):
    assert client.get("/data/instruments", params={"asset_class": "stock", "market": "hk"}).status_code == 400
