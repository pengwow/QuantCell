"""DownloadCryptoRequest 校验测试。

请求只认 ``instrument_ids``；旧字段（symbols/exchange/candle_type/
asset_class/save_dir）由 ``extra="forbid"`` 直接 422。``market`` 自美股采集起是
合法字段（cn_a / us，只对 stock 生效），非法值由 Literal 拒绝。
data_type × 市场口径的相容性校验在 ``instrument_resolver.validate_collection_data_type``，
见 ``test_instrument_resolver.py``。
"""

import pytest
from pydantic import ValidationError

from collector.schemas.data import VALID_DATA_TYPES, DownloadCryptoRequest

KLINE_TYPES = ["kline"]
NON_KLINE_TYPES = ["aggTrades", "trades", "bookDepth", "bookTicker", "fundingRate", "openInterest"]


def make_req(**overrides):
    base: dict = {"instrument_ids": ["BTCUSDT.BINANCE"]}
    base.update(overrides)
    return base


class TestIdentity:
    def test_instrument_ids_required(self):
        with pytest.raises(ValidationError, match="instrument_ids"):
            DownloadCryptoRequest(data_type="kline", interval=["15m"])

    def test_empty_instrument_ids_rejected(self):
        # 空标的会创建空跑任务，必须在入口拒绝
        with pytest.raises(ValidationError, match=r"至少指定一个标的|List should have at least 1 item"):
            DownloadCryptoRequest(**make_req(instrument_ids=[]))

    @pytest.mark.parametrize(
        "legacy_field,value",
        [
            ("symbols", ["BTCUSDT"]),
            ("exchange", "binance"),
            ("candle_type", "spot"),
            ("asset_class", "crypto"),
            ("save_dir", "/tmp/x"),
        ],
    )
    def test_legacy_fields_rejected(self, legacy_field: str, value):
        """旧字段必须 422：同时接受两套口径会出现自相矛盾的请求。"""
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            DownloadCryptoRequest(**make_req(interval=["15m"], **{legacy_field: value}))


class TestStockMarketScope:
    """market / scope / only_missing 的取值与组合约束（美股采集入口）。"""

    def test_market_accepts_only_stock_markets(self):
        assert DownloadCryptoRequest(**make_req(interval=["15m"], market="us")).market == "us"
        with pytest.raises(ValidationError, match="cn_a"):
            DownloadCryptoRequest(**make_req(interval=["15m"], market="spot"))

    def test_scope_market_requires_us_market(self):
        with pytest.raises(ValidationError, match="scope=market"):
            DownloadCryptoRequest(scope="market", interval=["1d"])
        with pytest.raises(ValidationError, match="scope=market"):
            DownloadCryptoRequest(scope="market", market="cn_a", interval=["1d"])

    def test_scope_market_rejects_instrument_ids(self):
        with pytest.raises(ValidationError, match="不要传 instrument_ids"):
            DownloadCryptoRequest(scope="market", market="us", instrument_ids=["AAPL.XNAS"], interval=["1d"])

    def test_only_missing_requires_market_scope(self):
        with pytest.raises(ValidationError, match="only_missing"):
            DownloadCryptoRequest(**make_req(interval=["1d"], only_missing=True))


class TestDataTypeAndInterval:
    @pytest.mark.parametrize("data_type", KLINE_TYPES)
    def test_kline_types_require_interval(self, data_type: str):
        with pytest.raises(ValidationError, match="必须指定 interval"):
            DownloadCryptoRequest(**make_req(data_type=data_type, interval=[]))

    @pytest.mark.parametrize("data_type", NON_KLINE_TYPES)
    def test_non_kline_types_allow_empty_interval(self, data_type: str):
        req = DownloadCryptoRequest(**make_req(data_type=data_type, interval=[]))
        assert req.interval == []

    def test_invalid_data_type_rejected(self):
        with pytest.raises(ValidationError, match="无效的 data_type"):
            DownloadCryptoRequest(**make_req(data_type="oops"))

    def test_valid_data_types_cover_all_10(self):
        # 10 种数据类型：1 个 interval 必填 K线 + 7 个归档类 + 2 个衍生
        assert len(VALID_DATA_TYPES) == 10


class TestSettleHint:
    @pytest.mark.parametrize("data_type", ["fundingRate", "openInterest"])
    def test_settle_allowed_for_deriv(self, data_type: str):
        req = DownloadCryptoRequest(**make_req(data_type=data_type, settle="cm"))
        assert req.settle == "cm"

    def test_settle_rejected_for_non_deriv(self):
        with pytest.raises(ValidationError, match="settle 只对"):
            DownloadCryptoRequest(**make_req(data_type="kline", interval=["15m"], settle="cm"))

    def test_settle_only_um_or_cm(self):
        with pytest.raises(ValidationError):
            DownloadCryptoRequest(**make_req(data_type="fundingRate", settle="coin"))


def test_max_workers_validation():
    """并发数：默认 4，范围 1-8，越界拒绝（校验交给 Pydantic）。"""
    assert DownloadCryptoRequest(**make_req(interval=["15m"])).max_workers == 4
    assert DownloadCryptoRequest(**make_req(interval=["15m"], max_workers=8)).max_workers == 8
    assert DownloadCryptoRequest(**make_req(interval=["15m"], max_workers=1)).max_workers == 1

    with pytest.raises(ValidationError):
        DownloadCryptoRequest(**make_req(interval=["15m"], max_workers=0))
    with pytest.raises(ValidationError):
        DownloadCryptoRequest(**make_req(interval=["15m"], max_workers=9))


def test_quick_collect_payload_from_symbols_pane_accepted():
    """前端标的页快捷批量采集的请求形状：只含 ID 与采集参数，后端必须接受。"""
    payload = {
        "instrument_ids": ["BTCUSDT.BINANCE", "ETHUSDT-PERP.BINANCE"],
        "interval": ["15m", "1h", "1d"],
        "start": "2026-11-11",
        "end": "2026-12-11",
        "max_workers": 4,
        "mode": "inc",
        "data_type": "kline",
    }
    req = DownloadCryptoRequest(**payload)
    assert req.instrument_ids == payload["instrument_ids"]
    assert req.interval == payload["interval"]
