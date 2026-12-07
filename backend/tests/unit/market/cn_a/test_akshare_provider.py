"""AKShare A 股日线 provider：标准化与幂等入库测试。

覆盖 AC-2/AC-8：腾讯/东财双源列映射、Asia/Shanghai 交易日 → UTC 纳秒、
异常响应明确失败、按 (venue, raw, source, timestamp) 幂等写入。
全部离线：样本来自 tests/fixtures/akshare/ 冻结响应。
"""

import json
from datetime import UTC, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

import strategy.models
import worker.models
from collector.db.database import Base, _import_all_models
from collector.db.models import MarketDataDataset
from market.cn_a import parquet_store
from market.cn_a.akshare_provider import (
    CnADailyBar,
    CnAKlineFetchError,
    cn_trade_date_to_utc_ns,
    fetch_cn_corporate_actions,
    normalize_em_frame,
    normalize_tx_frame,
    save_daily_bars,
)

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "akshare"


def _tx_frame() -> pd.DataFrame:
    payload = json.loads((FIXTURES / "stock_zh_a_hist_tx_600000_20251201_20251205.json").read_text(encoding="utf-8"))
    return pd.DataFrame(payload["rows"])


def test_trade_date_to_utc_ns_uses_shanghai_midnight() -> None:
    # 交易日 2025-12-01 的 00:00 Asia/Shanghai = 2025-11-30 16:00 UTC
    expected = int(datetime(2025, 11, 30, 16, 0, tzinfo=UTC).timestamp() * 1_000_000_000)
    assert cn_trade_date_to_utc_ns("2025-12-01") == expected
    # 夏令时不适用（中国无 DST），任意日期恒为 UTC+8
    assert cn_trade_date_to_utc_ns("2026-07-16") == int(
        datetime(2026, 7, 15, 16, 0, tzinfo=UTC).timestamp() * 1_000_000_000
    )


def test_normalize_tx_frame_maps_columns_and_units() -> None:
    bars = normalize_tx_frame(_tx_frame(), "600000.XSHG")
    assert len(bars) == 5
    first = bars[0]
    assert isinstance(first, CnADailyBar)
    assert first.instrument_id == "600000.XSHG"
    assert first.venue == "XSHG"
    assert first.raw_symbol == "600000"
    assert first.source == "akshare_tx"
    assert first.timestamp_ns == cn_trade_date_to_utc_ns("2025-12-01")
    assert first.open == Decimal("11.41")
    assert first.close == Decimal("11.54")
    assert first.high == Decimal("11.55")
    assert first.low == Decimal("11.37")
    assert first.volume == Decimal(68000200)  # 腾讯源单位：股
    assert first.amount == Decimal(779356800)
    # 行序保持时间升序
    assert bars[-1].close == Decimal("11.26")


def test_normalize_em_frame_converts_lot_volume_to_shares() -> None:
    # 东财契约列（冻结契约：成交量单位=手，需 ×100 转股）
    df = pd.DataFrame(
        [
            {
                "日期": "2025-12-01",
                "股票代码": "600000",
                "开盘": 11.41,
                "收盘": 11.54,
                "最高": 11.55,
                "最低": 11.37,
                "成交量": 680002,
                "成交额": 779356764.0,
            },
        ]
    )
    bars = normalize_em_frame(df, "600000.XSHG")
    assert len(bars) == 1
    assert bars[0].volume == Decimal(68000200)
    assert bars[0].source == "akshare_em"


@pytest.mark.parametrize(
    "empty_df",
    [pd.DataFrame(), pd.DataFrame(columns=["date", "open"])],
)
def test_normalize_rejects_empty_or_missing_columns(empty_df: pd.DataFrame) -> None:
    with pytest.raises(CnAKlineFetchError):
        normalize_tx_frame(empty_df, "600000.XSHG")


def test_normalize_rejects_bad_ohlcv() -> None:
    df = _tx_frame()
    df.loc[0, "close"] = float("nan")  # 非法价格（NaN 不得静默入库）
    with pytest.raises(CnAKlineFetchError):
        normalize_tx_frame(df, "600000.XSHG")


@pytest.mark.parametrize(
    ("column", "value", "match"),
    [
        ("high", 1.0, "OHLC 关系非法"),
        ("low", 99.0, "OHLC 关系非法"),
        ("volume", -1.0, "成交量"),
    ],
)
def test_normalize_rejects_inconsistent_or_negative_ohlcv(column, value, match) -> None:
    df = _tx_frame()
    df.loc[0, column] = value
    with pytest.raises(CnAKlineFetchError, match=match):
        normalize_tx_frame(df, "600000.XSHG")


def test_rights_empty_zero_column_response_is_normalized(monkeypatch):
    import akshare as ak

    dividend = pd.DataFrame(columns=["公告日期", "送股", "转增", "派息", "除权除息日"])
    monkeypatch.setattr(
        ak,
        "stock_history_dividend_detail",
        lambda **kwargs: dividend if kwargs["indicator"] == "分红" else pd.DataFrame(),
    )
    dividends, rights = fetch_cn_corporate_actions("600000")
    assert dividends is dividend
    assert list(rights.columns) == ["公告日期", "配股方案", "除权日"]
    assert rights.empty


def test_share_change_failure_is_not_empty_success(monkeypatch):
    import akshare as ak

    from market.cn_a.akshare_provider import fetch_cn_share_changes
    from market.cn_a.gate import CnDataGateError

    def boom(**kwargs):
        raise KeyError("公告日期")

    monkeypatch.setattr(ak, "stock_share_change_cninfo", boom)
    with pytest.raises(CnDataGateError, match="股本变动查询失败"):
        fetch_cn_share_changes("600000", "2025-12-01", "2025-12-05")


def test_share_change_accepts_datetime_range_and_normalizes_empty_response(monkeypatch):
    import akshare as ak

    from market.cn_a.akshare_provider import fetch_cn_share_changes
    from market.cn_a.gate import SHARE_CHANGE_COLUMNS

    captured = {}

    def fake_share_changes(**kwargs):
        captured.update(kwargs)
        # 巨潮对窄窗口/无记录可能返回零列空表；全历史查询的空响应也必须
        # 补成门禁可识别的标准空表，而不是因缺列 fail-open。
        return pd.DataFrame()

    monkeypatch.setattr(ak, "stock_share_change_cninfo", fake_share_changes)
    frame = fetch_cn_share_changes(
        "600000",
        "2025-12-01 00:00:00",
        "2025-12-05 23:59:59",
    )
    assert captured == {"symbol": "600000", "start_date": "20000101", "end_date": "20251205"}
    assert list(frame.columns) == list(SHARE_CHANGE_COLUMNS)
    assert frame.empty


def test_trading_calendar_ttl_cache_avoids_repeat_fetch(monkeypatch):
    """TTL 内复用缓存不打外网；缓存清空后重新抓取。"""
    import akshare as ak

    import market.cn_a.akshare_provider as provider_module
    from market.cn_a.akshare_provider import fetch_cn_trading_calendar

    calls = []
    calendar_rows = pd.DataFrame({"trade_date": ["2025-12-01", "2025-12-02"]})

    def fake_sina():
        calls.append(1)
        return calendar_rows

    monkeypatch.setattr(ak, "calendar_trade_date_hist_sina", fake_sina)
    # 清空可能存在的缓存，保证本测试从零开始。
    monkeypatch.setattr(provider_module, "_trading_calendar_cache", None)

    first = fetch_cn_trading_calendar()
    second = fetch_cn_trading_calendar()
    assert first == second == ["2025-12-01", "2025-12-02"]
    assert len(calls) == 1, "TTL 内第二次调用必须命中缓存，不得重复请求外网"

    # 模拟缓存过期：清空后应重新抓取。
    monkeypatch.setattr(provider_module, "_trading_calendar_cache", None)
    fetch_cn_trading_calendar()
    assert len(calls) == 2


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def _bar(day: str = "2025-12-01", source: str = "akshare_tx", venue: str = "XSHG", **overrides) -> CnADailyBar:
    base = dict(
        instrument_id=f"600000.{venue}",
        venue=venue,
        raw_symbol="600000",
        source=source,
        timestamp_ns=cn_trade_date_to_utc_ns(day),
        open=Decimal("11.41"),
        high=Decimal("11.55"),
        low=Decimal("11.37"),
        close=Decimal("11.54"),
        volume=Decimal(68000200),
        amount=Decimal(779356800),
    )
    base.update(overrides)
    return CnADailyBar(**base)


def test_save_daily_bars_is_idempotent(db_session) -> None:
    bars = [_bar("2025-12-01"), _bar("2025-12-02")]
    assert save_daily_bars(db_session, bars) == 2
    # 同批重写：同一交易日已存在，不产生重复行
    assert save_daily_bars(db_session, bars) == 0
    frame = parquet_store.read_bars("600000.XSHG")
    assert len(frame) == 2
    # 数据集元数据 upsert 同键不翻倍（它只登记区间，不是行情行）
    datasets = db_session.scalars(select(MarketDataDataset)).all()
    assert len(datasets) == 1
    assert datasets[0].source == "akshare_tx"
    assert datasets[0].provider_version == "1.20.74"


def test_save_daily_bars_keeps_other_sources_and_venues(db_session) -> None:
    save_daily_bars(db_session, [_bar("2025-12-01", source="akshare_tx")])
    # 同 raw 同时间戳：不同 source 写入同一文件（按交易日去重，保留最后来源）
    save_daily_bars(db_session, [_bar("2025-12-01", source="akshare_em")])
    # 不同 venue 是不同文件，互不覆盖
    save_daily_bars(db_session, [_bar("2025-12-01", venue="XSHE")])

    xshg = parquet_store.read_bars("600000.XSHG")
    xshe = parquet_store.read_bars("600000.XSHE")
    assert len(xshg) == 1 and len(xshe) == 1
    assert xshg.iloc[0]["source"] == "akshare_em"
    assert len(db_session.scalars(select(MarketDataDataset)).all()) == 3
