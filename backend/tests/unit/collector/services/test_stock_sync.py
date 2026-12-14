"""A 股标的目录同步单测：mock akshare，不联网。"""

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
from collector.db.models import StockInstrument
from collector.services import stock_sync


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[StockInstrument.__table__])
    return sessionmaker(bind=engine)()


def _frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["code", "name"])


@pytest.fixture()
def tiny_floor(monkeypatch):
    """测试用小样本，绕过全市场行数下限（sync 用例样本最少 2 行）。"""
    monkeypatch.setattr(stock_sync, "_MIN_STOCK_ROWS", 2)


def test_fetch_stock_rows_normalizes(monkeypatch, tiny_floor):
    monkeypatch.setattr(
        stock_sync,
        "_fetch_a_code_name",
        lambda: _frame(
            [
                {"code": "600519", "name": "贵州茅台"},
                {"code": "300750", "name": "宁德时代"},
                {"code": "920001", "name": "纬达光电"},
                {"code": "000001", "name": "平安  银 行"},
                {"code": "12345X", "name": "坏行"},  # 非 6 位数字 → 跳过
            ]
        ),
    )
    rows = stock_sync.fetch_stock_rows()
    assert len(rows) == 4
    by_code = {r["code"]: r for r in rows}
    assert by_code["600519"] == {"code": "600519", "venue": "XSHG", "name": "贵州茅台", "board": "主板"}
    assert by_code["300750"]["venue"] == "XSHE"
    assert by_code["300750"]["board"] == "创业板"
    assert by_code["920001"]["venue"] == "BJSE"
    assert by_code["920001"]["board"] == "北交所"
    # 名称内空格全部去掉，便于搜索
    assert by_code["000001"]["name"] == "平安银行"


def test_fetch_stock_rows_rejects_small_list(monkeypatch):
    """列表过少视为数据源异常，必须抛错而不是把库刷成空。"""
    monkeypatch.setattr(stock_sync, "_MIN_STOCK_ROWS", 4000)
    monkeypatch.setattr(stock_sync, "_fetch_a_code_name", lambda: _frame([{"code": "600000", "name": "浦发银行"}]))
    with pytest.raises(RuntimeError, match="拒绝写库"):
        stock_sync.fetch_stock_rows()


def test_sync_stock_insert_update_delist(db, monkeypatch, tiny_floor):
    # 首轮：两只在市股
    monkeypatch.setattr(
        stock_sync,
        "_fetch_a_code_name",
        lambda: _frame([{"code": "600519", "name": "贵州茅台"}, {"code": "000001", "name": "平安银行"}]),
    )
    monkeypatch.setattr(stock_sync, "_safe_delisted_dates", lambda: {})
    result = stock_sync.sync_stock(db)
    assert result["success"] and result["inserted"] == 2
    assert db.query(StockInstrument).count() == 2

    # 第二轮：茅台更名、平安退市、新股上市
    monkeypatch.setattr(
        stock_sync,
        "_fetch_a_code_name",
        lambda: _frame([{"code": "600519", "name": "贵州茅台(更名)"}, {"code": "688981", "name": "中芯国际"}]),
    )
    monkeypatch.setattr(stock_sync, "_safe_delisted_dates", lambda: {"000001": date(2026, 7, 14)})
    result = stock_sync.sync_stock(db)
    assert result["inserted"] == 1 and result["updated"] == 1 and result["delisted"] == 1

    moutai = db.get(StockInstrument, "600519.XSHG")
    assert moutai.name == "贵州茅台(更名)" and moutai.status == "active"
    pingan = db.get(StockInstrument, "000001.XSHE")
    # 退市记录保留不物理删除，历史回测引用不悬空
    assert pingan.status == "delisted" and pingan.delisted_at == date(2026, 7, 14)
    assert db.query(StockInstrument).count() == 3


def test_parse_day():
    """NaT/None/空串/坏值 → None；带时间的字符串截断到日期。"""
    assert stock_sync._parse_day(pd.NaT) is None
    assert stock_sync._parse_day(None) is None
    assert stock_sync._parse_day("") is None
    assert stock_sync._parse_day("bad") is None
    assert stock_sync._parse_day("2009-12-29 00:00:00") == date(2009, 12, 29)


def test_sync_stock_delist_fetch_failure_does_not_block(db, monkeypatch, tiny_floor):
    """退市表拉取失败只降级为无日期，不阻断主流程。"""
    monkeypatch.setattr(
        stock_sync,
        "_fetch_a_code_name",
        lambda: _frame([{"code": "600519", "name": "贵州茅台"}, {"code": "000001", "name": "平安银行"}]),
    )

    def _boom():
        raise RuntimeError("退市表网络失败")

    # 打掉原始拉取函数，_safe_delisted_dates 必须捕获异常返回空表
    monkeypatch.setattr(stock_sync, "_fetch_delisted_dates", _boom)
    result = stock_sync.sync_stock(db)
    assert result["success"] and result["delisted"] == 0

    # 第二轮：平安消失（退市）、新股上市 → 退市状态照常标记，仅退市日期缺失
    monkeypatch.setattr(
        stock_sync,
        "_fetch_a_code_name",
        lambda: _frame([{"code": "600519", "name": "贵州茅台"}, {"code": "688981", "name": "中芯国际"}]),
    )
    result = stock_sync.sync_stock(db)
    assert result["success"] and result["delisted"] == 1 and result["inserted"] == 1
    pingan = db.get(StockInstrument, "000001.XSHE")
    assert pingan.status == "delisted" and pingan.delisted_at is None
