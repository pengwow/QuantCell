"""国内期货标的目录同步单测：mock akshare，不联网。"""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Worker.relationship("Strategy") 是字符串引用，两个 mapper 模块都注册后 configure 才能通过
import strategy.models
import worker.models
from collector.db.database import Base
from collector.db.models import FuturesInstrument
from collector.services import futures_sync


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[FuturesInstrument.__table__])
    return sessionmaker(bind=engine)()


def _frame(rows: list[dict]) -> pd.DataFrame:
    columns = ["交易所", "合约代码", "品种代码", "品种名称", "合约乘数", "最小跳动", "做多保证金率", "持仓量"]
    return pd.DataFrame(rows, columns=columns)


@pytest.fixture()
def tiny_floor(monkeypatch):
    """测试用小样本，绕过全市场行数下限（sync 第二轮摘牌后仅剩 1 行）。"""
    monkeypatch.setattr(futures_sync, "_MIN_FUTURES_ROWS", 1)


def test_official_expiries_parses_shfe_到期日_and_czce_最后交易日(monkeypatch):
    monkeypatch.setattr(
        futures_sync,
        "_official_expiry_frame",
        lambda venue: (
            pd.DataFrame([{"合约代码": "cu2605", "到期日": date(2026, 5, 15)}]),
            "到期日",
        )
        if venue == "SHFE"
        else (
            # 郑商所列名带「待国家公布节假日安排后调整」长后缀，按前缀取
            pd.DataFrame(
                [{"合约代码": "SR605", "最后交易日待国家公布2025年节假日安排后进行调整": date(2026, 5, 14)}]
            ),
            "最后交易日",
        ),
    )
    shfe = futures_sync._official_expiries("SHFE")
    assert shfe == {"CU2605": date(2026, 5, 15)}
    czce = futures_sync._official_expiries("CZCE")
    assert czce == {"SR605": date(2026, 5, 14)}


def test_dce_expiry_uses_sina_tail_only_after_expiry(monkeypatch):
    import sys
    from types import SimpleNamespace

    def _fake_sina(symbol):
        return pd.DataFrame({"date": ["2026-05-14", "2026-05-15"]})

    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(futures_zh_daily_sina=_fake_sina))
    monkeypatch.setattr(futures_sync, "_today", lambda: date(2026, 6, 1))
    assert futures_sync._dce_expiry_from_sina("m2605") == date(2026, 5, 15)

    # 合约仍在交易：尾 bar 只是最新交易日，不能当最后交易日
    monkeypatch.setattr(futures_sync, "_today", lambda: date(2026, 5, 15))
    assert futures_sync._dce_expiry_from_sina("m2605") is None

    # 交割月在未来：直接跳过，不发新浪请求
    monkeypatch.setattr(
        sys.modules["akshare"],
        "futures_zh_daily_sina",
        lambda symbol: (_ for _ in ()).throw(AssertionError("未来合约不应请求新浪")),
    )
    monkeypatch.setattr(futures_sync, "_today", lambda: date(2026, 5, 1))
    assert futures_sync._dce_expiry_from_sina("m2610") is None


def test_fetch_expiries_covers_six_venues(monkeypatch):
    monkeypatch.setattr(
        futures_sync,
        "_official_expiries",
        lambda venue: (
            {"CU2605": date(2026, 5, 15)}
            if venue == "SHFE"
            else {"SR605": date(2026, 5, 14)}
            if venue == "CZCE"
            else {}
        ),
    )
    monkeypatch.setattr(futures_sync, "_dce_expiry_from_sina", lambda raw: date(2026, 5, 13))
    rows = [{"venue": "SHFE", "symbol": "cu2605"}, {"venue": "CZCE", "symbol": "SR605"}, {"venue": "DCE", "symbol": "m2605"}]
    expiries = futures_sync.fetch_expiries(rows)
    assert expiries == {
        "CU2605": (date(2026, 5, 15), "official"),
        "SR605": (date(2026, 5, 14), "official"),
        "M2605": (date(2026, 5, 13), "sina_tail"),
    }


def test_czce_official_failure_falls_back_to_rule(monkeypatch):
    """官方参数 mismatched tag 时按交割月第 10 个交易日兜底，并标注 expiry_source。"""

    def _boom(venue):
        raise RuntimeError("mismatched tag")

    monkeypatch.setattr(futures_sync, "_official_expiries", _boom)
    monkeypatch.setattr(
        futures_sync,
        "_fetch_trade_calendar",
        lambda: [f"2027-03-{day:02d}" for day in (1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 15)],
    )
    rows = [{"venue": "CZCE", "symbol": "TA703"}]
    expiries = futures_sync.fetch_expiries(rows)

    assert expiries["TA703"] == (date(2027, 3, 12), "rule_fallback_calendar")


def test_czce_fallback_uses_weekday_estimate_when_calendar_not_covering(monkeypatch):
    monkeypatch.setattr(futures_sync, "_official_expiries", lambda venue: {})
    monkeypatch.setattr(futures_sync, "_fetch_trade_calendar", lambda: ["2026-12-31"])
    rows = [{"venue": "CZCE", "symbol": "TA703"}]
    expiries = futures_sync.fetch_expiries(rows)

    expiry, source = expiries["TA703"]
    assert source == "rule_fallback_weekday"
    assert expiry.year == 2027 and expiry.month == 3


def _month_calendar(year: int, month: int) -> list[str]:
    from calendar import monthrange

    return [
        f"{year:04d}-{month:02d}-{day:02d}"
        for day in range(1, monthrange(year, month)[1] + 1)
        if date(year, month, day).weekday() < 5
    ]


def test_cffex_index_products_fill_by_third_friday(monkeypatch):
    """官方参数不可用时 IF/IH/IC/IM 各按交割月第三个周五兜底，并标注来源。"""
    monkeypatch.setattr(futures_sync, "_official_expiries", lambda venue: {})
    calendar = _month_calendar(2027, 3) + _month_calendar(2027, 6) + _month_calendar(
        2027, 9
    ) + _month_calendar(2027, 12)
    monkeypatch.setattr(futures_sync, "_fetch_trade_calendar", lambda: calendar)
    rows = [
        {"venue": "CFFEX", "symbol": "IF2703"},
        {"venue": "CFFEX", "symbol": "IH2706"},
        {"venue": "CFFEX", "symbol": "IC2709"},
        {"venue": "CFFEX", "symbol": "IM2712"},
    ]
    expiries = futures_sync.fetch_expiries(rows)

    assert expiries == {
        "IF2703": (date(2027, 3, 19), "rule_fallback"),
        "IH2706": (date(2027, 6, 18), "rule_fallback"),
        "IC2709": (date(2027, 9, 17), "rule_fallback"),
        "IM2712": (date(2027, 12, 17), "rule_fallback"),
    }


def test_cffex_official_expiry_wins_over_rule(monkeypatch):
    monkeypatch.setattr(
        futures_sync, "_official_expiries", lambda venue: {"IF2703": date(2027, 3, 18)}
    )
    rows = [{"venue": "CFFEX", "symbol": "IF2703"}]
    assert futures_sync.fetch_expiries(rows)["IF2703"] == (date(2027, 3, 18), "official")


def test_cffex_treasury_futures_do_not_use_index_rule(monkeypatch):
    """国债期货（T/TF/TS/TL）最后交易日规则不同，不能套用股指第三个周五。"""
    monkeypatch.setattr(futures_sync, "_official_expiries", lambda venue: {})
    monkeypatch.setattr(futures_sync, "_fetch_trade_calendar", lambda: _month_calendar(2027, 3))
    rows = [{"venue": "CFFEX", "symbol": "T2703"}, {"venue": "CFFEX", "symbol": "IF2703"}]
    expiries = futures_sync.fetch_expiries(rows)

    assert "T2703" not in expiries
    assert expiries["IF2703"] == (date(2027, 3, 19), "rule_fallback")


def test_sync_backfills_stale_cffex_expiry(db, monkeypatch, tiny_floor):
    """库里遗留的空到期日（已到期/摘牌）下次同步按规则回填，不只修当前挂牌合约。"""
    db.add(
        FuturesInstrument(
            instrument_id="IF2512.CFFEX",
            asset_class="futures",
            instrument_class="futures",
            venue="CFFEX",
            raw_symbol="IF2512",
            name="沪深300 IF2512",
            status="active",
            underlying="IF",
            multiplier=300,
            tick_size=0.2,
            margin_rate=0.12,
            expiry=None,
            is_main=False,
        )
    )
    db.commit()
    monkeypatch.setattr(futures_sync, "fetch_expiries", lambda rows: {})
    monkeypatch.setattr(
        futures_sync,
        "_fetch_fee_ctp",
        lambda: _frame(
            [
                {
                    "交易所": "CFFEX",
                    "合约代码": "IF2612",
                    "品种代码": "IF",
                    "品种名称": "沪深300",
                    "合约乘数": 300,
                    "最小跳动": 0.2,
                    "做多保证金率": 0.12,
                    "持仓量": 100000,
                }
            ]
        ),
    )
    monkeypatch.setattr(
        futures_sync, "_fetch_trade_calendar", lambda: _month_calendar(2025, 12)
    )

    futures_sync.sync_futures(db)

    stale = db.get(FuturesInstrument, "IF2512.CFFEX")
    assert stale.status == "delisted"
    assert stale.expiry == date(2025, 12, 19)


def test_fetch_futures_rows_records_expiry_source(monkeypatch, tiny_floor):
    monkeypatch.setattr(
        futures_sync,
        "_fetch_fee_ctp",
        lambda: _frame(
            [
                {
                    "交易所": "CZCE",
                    "合约代码": "TA703",
                    "品种代码": "TA",
                    "品种名称": "PTA",
                    "合约乘数": 5,
                    "最小跳动": 2,
                    "做多保证金率": 0.10,
                    "持仓量": 20000,
                }
            ]
        ),
    )
    rows = futures_sync.fetch_futures_rows(expiries={"TA703": (date(2027, 3, 12), "rule_fallback_calendar")})
    assert rows[0]["expiry"] == date(2027, 3, 12)
    assert rows[0]["expiry_source"] == "rule_fallback_calendar"


def test_fetch_futures_rows_normalizes(monkeypatch, tiny_floor):
    monkeypatch.setattr(
        futures_sync,
        "_fetch_fee_ctp",
        lambda: _frame(
            [
                {
                    "交易所": "SHFE",
                    "合约代码": "cu2605",
                    "品种代码": "cu",
                    "品种名称": "铜",
                    "合约乘数": 5,
                    "最小跳动": 10,
                    "做多保证金率": 0.10,
                    "持仓量": 20000,
                },
                {
                    "交易所": "GFEX",
                    "合约代码": "lc2607",
                    "品种代码": "lc",
                    "品种名称": "碳酸锂",
                    "合约乘数": 1,
                    "最小跳动": 50,
                    "做多保证金率": 0.12,
                    "持仓量": 9000,
                },
                {
                    "交易所": "XXX",
                    "合约代码": "zz2605",
                    "品种代码": "zz",
                    "品种名称": "未知所",
                    "合约乘数": 1,
                    "最小跳动": 1,
                    "做多保证金率": 0.1,
                    "持仓量": 100,
                },
            ]
        ),
    )
    rows = futures_sync.fetch_futures_rows(expiries={"CU2605": date(2026, 5, 15)})
    assert len(rows) == 2  # 未知交易所被跳过
    cu = next(r for r in rows if r["symbol"] == "cu2605")
    assert cu["venue"] == "SHFE"
    assert cu["underlying"] == "cu"
    assert cu["name"] == "铜"
    assert float(cu["multiplier"]) == 5
    assert float(cu["tick_size"]) == 10
    assert float(cu["margin_rate"]) == 0.10
    assert cu["expiry"] == date(2026, 5, 15)
    lc = next(r for r in rows if r["symbol"] == "lc2607")
    assert lc["venue"] == "GFEX"
    assert lc["expiry"] is None  # 不退回月末近似


def test_fetch_marks_main_contract_by_max_oi(monkeypatch, tiny_floor):
    """同品种持仓量最大的合约标为主力。"""
    monkeypatch.setattr(
        futures_sync,
        "_fetch_fee_ctp",
        lambda: _frame(
            [
                {
                    "交易所": "SHFE",
                    "合约代码": "cu2605",
                    "品种代码": "cu",
                    "品种名称": "铜",
                    "合约乘数": 5,
                    "最小跳动": 10,
                    "做多保证金率": 0.10,
                    "持仓量": 20000,
                },
                {
                    "交易所": "SHFE",
                    "合约代码": "cu2609",
                    "品种代码": "cu",
                    "品种名称": "铜",
                    "合约乘数": 5,
                    "最小跳动": 10,
                    "做多保证金率": 0.10,
                    "持仓量": 80000,
                },
                {
                    "交易所": "CFFEX",
                    "合约代码": "IF2603",
                    "品种代码": "IF",
                    "品种名称": "沪深300",
                    "合约乘数": 300,
                    "最小跳动": 0.2,
                    "做多保证金率": 0.12,
                    "持仓量": 100000,
                },
            ]
        ),
    )
    rows = futures_sync.fetch_futures_rows()
    assert next(r for r in rows if r["symbol"] == "cu2609")["is_main"] is True
    assert next(r for r in rows if r["symbol"] == "cu2605")["is_main"] is False
    assert next(r for r in rows if r["symbol"] == "IF2603")["is_main"] is True


def test_fetch_marks_main_unique_on_oi_tie(monkeypatch, tiny_floor):
    """同品种持仓量平手时恰好一个主力，不能整组都标 True。"""
    monkeypatch.setattr(
        futures_sync,
        "_fetch_fee_ctp",
        lambda: _frame(
            [
                {
                    "交易所": "SHFE",
                    "合约代码": "cu2605",
                    "品种代码": "cu",
                    "品种名称": "铜",
                    "合约乘数": 5,
                    "最小跳动": 10,
                    "做多保证金率": 0.10,
                    "持仓量": 50000,
                },
                {
                    "交易所": "SHFE",
                    "合约代码": "cu2609",
                    "品种代码": "cu",
                    "品种名称": "铜",
                    "合约乘数": 5,
                    "最小跳动": 10,
                    "做多保证金率": 0.10,
                    "持仓量": 50000,
                },
            ]
        ),
    )
    rows = futures_sync.fetch_futures_rows()
    assert sum(1 for r in rows if r["is_main"]) == 1
    assert rows[0]["is_main"] is True  # 先到先得
    assert rows[1]["is_main"] is False


def test_fetch_rejects_small_list(monkeypatch):
    monkeypatch.setattr(futures_sync, "_MIN_FUTURES_ROWS", 300)
    monkeypatch.setattr(
        futures_sync,
        "_fetch_fee_ctp",
        lambda: _frame(
            [
                {
                    "交易所": "SHFE",
                    "合约代码": "cu2605",
                    "品种代码": "cu",
                    "品种名称": "铜",
                    "合约乘数": 5,
                    "最小跳动": 10,
                    "做多保证金率": 0.10,
                    "持仓量": 20000,
                }
            ]
        ),
    )
    with pytest.raises(RuntimeError, match="拒绝写库"):
        futures_sync.fetch_futures_rows()


def test_sync_futures_insert_update_delist(db, monkeypatch, tiny_floor):
    monkeypatch.setattr(futures_sync, "fetch_expiries", lambda rows: {})
    monkeypatch.setattr(
        futures_sync,
        "_fetch_fee_ctp",
        lambda: _frame(
            [
                {
                    "交易所": "SHFE",
                    "合约代码": "cu2605",
                    "品种代码": "cu",
                    "品种名称": "铜",
                    "合约乘数": 5,
                    "最小跳动": 10,
                    "做多保证金率": 0.10,
                    "持仓量": 20000,
                },
                {
                    "交易所": "CFFEX",
                    "合约代码": "IF2603",
                    "品种代码": "IF",
                    "品种名称": "沪深300",
                    "合约乘数": 300,
                    "最小跳动": 0.2,
                    "做多保证金率": 0.12,
                    "持仓量": 100000,
                },
            ]
        ),
    )
    result = futures_sync.sync_futures(db)
    assert result["success"] and result["inserted"] == 2
    # InstrumentId 规范化会把 ID 统一大写（cu2605 → CU2605），主键是规范形式；
    # raw_symbol 保留数据源原始大小写
    cu_item = db.get(FuturesInstrument, "CU2605.SHFE")
    assert cu_item is not None
    assert cu_item.raw_symbol == "cu2605"
    assert db.get(FuturesInstrument, "IF2603.CFFEX").is_main is True

    # 第二轮：cu2605 摘牌（不在列表）、IF 保证金率更新
    monkeypatch.setattr(
        futures_sync,
        "_fetch_fee_ctp",
        lambda: _frame(
            [
                {
                    "交易所": "CFFEX",
                    "合约代码": "IF2603",
                    "品种代码": "IF",
                    "品种名称": "沪深300",
                    "合约乘数": 300,
                    "最小跳动": 0.2,
                    "做多保证金率": 0.15,
                    "持仓量": 100000,
                },
            ]
        ),
    )
    result = futures_sync.sync_futures(db)
    assert result["updated"] == 1 and result["delisted"] == 1
    stale = db.get(FuturesInstrument, "CU2605.SHFE")
    assert stale.status == "delisted"  # 不物理删除
    if_item = db.get(FuturesInstrument, "IF2603.CFFEX")
    assert float(if_item.margin_rate) == 0.15 and if_item.status == "active"
