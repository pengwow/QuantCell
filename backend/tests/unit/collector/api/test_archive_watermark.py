"""归档水位端点：asset_class 契约（supported 区分「没数据」与「不支持」）。"""

from __future__ import annotations

from collector.api import archive


class _FakeService:
    def get_watermark(self) -> dict:
        return {
            "watermarks": [{"kind": "kline", "symbol_count": 1, "total_rows": 10}],
            "storage": [{"kind": "kline", "bytes": 2048}],
            "total_bytes": 2048,
        }


def test_stock_and_futures_report_unsupported(monkeypatch):
    monkeypatch.setattr(archive, "_get_service", lambda: _FakeService())
    for asset in ("stock", "futures"):
        payload = archive.get_watermark(asset)
        assert payload["supported"] is False
        assert payload["asset_class"] == asset
        assert payload["watermarks"] == []
        assert payload["storage"] == []
        assert payload["total_bytes"] == 0


def test_crypto_still_returns_real_watermark(monkeypatch):
    monkeypatch.setattr(archive, "_get_service", lambda: _FakeService())
    payload = archive.get_watermark("crypto")
    assert payload["supported"] is True
    assert payload["asset_class"] == "crypto"
    assert payload["total_bytes"] == 2048
    assert payload["watermarks"][0]["kind"] == "kline"


def test_archive_meta_reports_unsupported_for_stock_and_futures(monkeypatch):
    """归档 meta：股票 / 期货返回 supported=false + meta=null，别和「没有该标的」混。"""
    from collector.api.archive import get_meta

    for asset in ("stock", "futures"):
        payload = get_meta(kind="kline", market="XSHG", symbol="600519.XSHG", interval="1d", asset_class=asset)
        assert payload["supported"] is False
        assert payload["meta"] is None
        assert payload["asset_class"] == asset
