"""共享市场端点与回测兼容描述符的契约测试。"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backtest.markets import get_capabilities
from markets.routes import build_catalog_payload, router


def test_catalog_endpoint_returns_all_features():
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get("/api/v1/markets/catalog")
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["version"] == 1
    assert {item["key"] for item in data["asset_classes"]} == {"crypto", "stock", "futures"}
    assert set(data["features"]) == {"backtest", "worker", "research", "ensemble", "collection", "alert"}
    assert all(data["features"][name]["markets"] for name in data["features"])


def test_backtest_capabilities_stays_compatible_with_shared_catalog():
    old = {item["key"]: item for item in get_capabilities()["asset_classes"]}
    new_data = build_catalog_payload()
    new = {item["key"]: item for item in new_data["asset_classes"]}

    assert set(old) == set(new)
    for asset_key, old_asset in old.items():
        new_asset = new[asset_key]
        assert old_asset["label"] == new_asset["label"]
        expected_venues = [item["key"] for item in new_asset["venues"]]
        if asset_key == "futures":
            # 共享目录保留全部期货交易所；回测描述符只暴露已实现的 CFFEX IF。
            assert expected_venues == ["CFFEX", "SHFE", "DCE", "CZCE", "INE", "GFEX"]
            expected_venues = ["CFFEX"]
        assert old_asset["venues"] == expected_venues
        # 回测描述符把 stock 展开成 cn_a/us 两个 per-market equity entry，
        # 共享 catalog 仍是单一 equity 事实；instrument class 种类（key 集合）须一致。
        assert {item["key"] for item in old_asset["instrument_classes"]} == {
            item["key"] for item in new_asset["instrument_classes"]
        }
        expected_status = (
            "ready"
            if any(
                item["asset_class"] == asset_key and item["status"] == "ready"
                for item in new_data["features"]["backtest"]["markets"]
            )
            else "disabled"
        )
        assert old_asset["status"] == expected_status
