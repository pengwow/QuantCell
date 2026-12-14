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


def test_expiry_from_symbol():
    assert futures_sync._expiry_from_symbol("cu2605") == date(2026, 5, 31)
    assert futures_sync._expiry_from_symbol("IF2603") == date(2026, 3, 31)
    assert futures_sync._expiry_from_symbol("SR605") == date(2026, 5, 31)  # 郑商所 3 位年月
    assert futures_sync._expiry_from_symbol("AP612") == date(2026, 12, 31)
    assert futures_sync._expiry_from_symbol("坏合约") is None
    assert futures_sync._expiry_from_symbol("cu2613") is None  # 月份 13 越界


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
    rows = futures_sync.fetch_futures_rows()
    assert len(rows) == 2  # 未知交易所被跳过
    cu = next(r for r in rows if r["symbol"] == "cu2605")
    assert cu["venue"] == "SHFE"
    assert cu["underlying"] == "cu"
    assert cu["name"] == "铜"
    assert float(cu["multiplier"]) == 5
    assert float(cu["tick_size"]) == 10
    assert float(cu["margin_rate"]) == 0.10
    assert cu["expiry"] == date(2026, 5, 31)
    lc = next(r for r in rows if r["symbol"] == "lc2607")
    assert lc["venue"] == "GFEX"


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
