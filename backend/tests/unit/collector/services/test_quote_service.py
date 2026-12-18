"""行情快照服务单测（不打真实网络：monkeypatch akshare / fetcher）。"""

from __future__ import annotations

import sys
import types

import pytest

from collector.services import quote_service


class _Frame:
    def __init__(self, records: list[dict]):
        self._records = records

    def to_dict(self, orient: str) -> list[dict]:
        assert orient == "records"
        return self._records


@pytest.fixture(autouse=True)
def _clean_cache():
    quote_service.clear_quote_cache()
    yield
    quote_service.clear_quote_cache()


def _fake_akshare(
    monkeypatch: pytest.MonkeyPatch, *, stock: list[dict] | None = None, futures: list[dict] | None = None
):
    fake = types.SimpleNamespace(
        stock_zh_a_spot_sina=lambda: _Frame(stock or []),
        futures_fee_ctp=lambda: _Frame(futures or []),
    )
    monkeypatch.setitem(sys.modules, "akshare", fake)


def test_fetch_stock_spot_parses_sina_snapshot(monkeypatch):
    _fake_akshare(
        monkeypatch,
        stock=[
            {
                "代码": "sh600519",
                "最新价": "1512.0",
                "涨跌额": "-2.02",
                "涨跌幅": "-0.13",
                "成交量": "2390963",
                "成交额": "3616596255.0",
                "时间戳": "15:30:01",
            },
            {"代码": "bj920000", "最新价": 0, "涨跌幅": 1.0, "时间戳": "15:30:02"},
        ],
    )
    quotes, as_of = quote_service._fetch_stock_spot()
    assert as_of == "15:30:01"
    # 停牌/脏价（最新价<=0）不进报价，不能把 0 当真实价格展示
    assert list(quotes) == ["sh600519"]
    assert quotes["sh600519"] == {
        "price": 1512.0,
        "change": -2.02,
        "change_percent": -0.13,
        "volume": 2390963.0,
        "amount": 3616596255.0,
        "open_interest": None,
    }


def test_fetch_futures_spot_computes_change_against_prev_settle(monkeypatch):
    _fake_akshare(
        monkeypatch,
        futures=[
            {
                "交易所": "SHFE",
                "合约代码": "rb2701",
                "最新价": 3039.0,
                "上日结算价": 3043.0,
                "成交量": 57640,
                "持仓量": 272658,
                "更新时间": "2026-12-17 15:49:01",
            },
            {
                "交易所": "CFFEX",
                "合约代码": "T2703",
                "最新价": 110.78,
                "上日结算价": 0,
                "成交量": 98759,
                "持仓量": 399689,
                "更新时间": "2026-12-17 15:49:02",
            },
            {
                "交易所": "GFEX",
                "合约代码": "lc2701",
                "最新价": 0,
                "上日结算价": 88960,
                "更新时间": "2026-12-17 15:49:03",
            },
        ],
    )
    quotes, as_of = quote_service._fetch_futures_spot()
    assert as_of == "2026-12-17 15:49:02"  # 仅按有效报价计时间，跳过零价合约
    assert set(quotes) == {"SHFE:RB2701", "CFFEX:T2703"}
    rb = quotes["SHFE:RB2701"]
    assert rb["price"] == 3039.0 and rb["volume"] == 57640.0 and rb["open_interest"] == 272658.0
    assert rb["change"] == pytest.approx(-4.0)
    assert rb["change_percent"] == pytest.approx(-4.0 / 3043.0 * 100)
    # 上日结算价缺失时不给涨跌幅，不除零
    assert quotes["CFFEX:T2703"]["change_percent"] is None


def test_stock_quotes_maps_ids_and_caches_snapshot(monkeypatch):
    calls = []
    quote = {
        "price": 1512.0,
        "change": -2.0,
        "change_percent": -0.13,
        "volume": 1.0,
        "amount": 2.0,
        "open_interest": None,
    }

    def fake():
        calls.append(1)
        return {"sh600519": dict(quote)}, "15:30:01"

    monkeypatch.setattr(quote_service, "_fetch_stock_spot", fake)
    data = quote_service.get_stock_quotes("cn_a", ["600519.XSHG", "000001.XSHE", "AAPL.XNAS", "bad"])

    assert data["market"] == "cn_a" and data["as_of"] == "15:30:01"
    assert data["items"] == [{"instrument_id": "600519.XSHG", **quote}]
    assert quote_service.get_stock_quotes("cn_a", ["600519.XSHG"])["items"]
    assert len(calls) == 1  # 60s 内复用快照
    assert quote_service.get_stock_quotes("us", ["AAPL.XNAS"]) == {"market": "us", "as_of": None, "items": []}
    assert len(calls) == 1  # 美股不发请求


def test_futures_quotes_maps_ids_case_insensitively(monkeypatch):
    quote = {
        "price": 3039.0,
        "change": -4.0,
        "change_percent": -0.13,
        "volume": 57640.0,
        "amount": None,
        "open_interest": 272658.0,
    }
    monkeypatch.setattr(
        quote_service, "_fetch_futures_spot", lambda: ({"SHFE:RB2701": dict(quote)}, "2026-12-17 15:49:01")
    )

    data = quote_service.get_futures_quotes(["RB2701.SHFE", "AP701.CZCE"])

    assert data["as_of"] == "2026-12-17 15:49:01"
    assert data["items"] == [{"instrument_id": "RB2701.SHFE", **quote}]


def test_quote_fetch_failure_degrades_to_empty_and_short_caches(monkeypatch):
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("network down")

    monkeypatch.setattr(quote_service, "_fetch_futures_spot", boom)
    assert quote_service.get_futures_quotes(["RB2701.SHFE"]) == {"as_of": None, "items": []}
    assert quote_service.get_futures_quotes(["RB2701.SHFE"]) == {"as_of": None, "items": []}
    assert len(calls) == 1  # 失败快照短缓存，避免每次翻页都打外部源
