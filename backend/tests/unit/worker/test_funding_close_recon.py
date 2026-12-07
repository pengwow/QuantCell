"""P1-03 资金费 / 平仓专项对账验收。

覆盖：funding income 摘要与 venue_absent 单边缺失、close 配对链两类 break
（closed_without_rt / rt_unfilled_pnl，finalize 行回填断裂）、
run_funding_close_reconcile 一条龙。income 走 Rust 签名直连（get_income），
样本按 Rust IncomeRecord dict 契约构造。
"""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import worker.reconciliation as rec
from worker.models import WorkerLog, WorkerPosition, WorkerTrade

WID = 9


class _Ctx:
    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, exc_type, exc, tb):
        if exc is not None:
            self.session.rollback()
        return False


class _FundingAdapter:
    """get_income 最小替身（SignedBinanceAdapter 的 Rust dict 契约形态）"""

    def __init__(self, income_rows):
        self._rows = income_rows
        self.calls = []

    def get_income(self, symbol=None, income_type=None, start_ms=None, end_ms=None, limit=None):
        self.calls.append({"symbol": symbol, "income_type": income_type, "start_ms": start_ms})
        return self._rows


def _income(amount: str, ts: int = 1) -> dict:
    # Rust IncomeRecord dict 契约样本（income 为 decimal 字符串）
    return {
        "symbol": "BTCUSDT",
        "income_type": "FUNDING_FEE",
        "income": amount,
        "asset": "USDT",
        "time_ms": ts,
        "tran_id": str(ts),
    }


@pytest.fixture()
def db_session(monkeypatch, tmp_path):
    from collector.db.database import Base, _import_all_models

    _import_all_models()
    engine = create_engine(f"sqlite:///{tmp_path}/funding.db", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    monkeypatch.setattr(rec, "get_db_session", lambda: _Ctx(session))
    yield session
    session.close()


def _recon_logs(session):
    return session.query(WorkerLog).filter_by(worker_id=WID, source="reconciliation").all()


def test_funding_summary_then_absent_break(db_session):
    """有持仓 + income 正常 → 摘要落库 ok；窗口内 income 缺失 → venue_absent WARNING"""
    ok = rec.funding_breaks(
        WID,
        _FundingAdapter([_income("0.25"), _income("-0.1", ts=2)]),
        "BTCUSDT.BINANCE",
        since_ms=0,
        local_positions={"BTCUSDT.BINANCE": 0.5},
        db=db_session,
    )
    assert ok["ok"] is True and ok["income_count"] == 2
    assert ok["income_net"] == {"USDT": pytest.approx(0.15)}
    (row,) = _recon_logs(db_session)
    assert row.level == "INFO" and json.loads(row.message)["ok"] is True

    # 单边缺失：持续在仓（本地影子账非空）而交易所 income 为空
    absent = rec.funding_breaks(
        WID, _FundingAdapter([]), "BTCUSDT.BINANCE", 0, local_positions={"BTCUSDT.BINANCE": 0.5}, db=db_session
    )
    assert absent["ok"] is False and absent["counts"]["venue_absent"] == 1
    (warn,) = [r for r in _recon_logs(db_session) if r.level == "WARNING"]
    assert json.loads(warn.message)["kind"] == "funding"

    # 无交易所 income 但本地无仓（空窗）不误报
    idle = rec.funding_breaks(WID, _FundingAdapter([]), "BTCUSDT.BINANCE", 0, local_positions={}, db=db_session)
    assert idle["ok"] is True and idle["income_count"] == 0


def test_funding_income_query_contract(db_session):
    """get_income 调用参数契约：合约域 symbol 直传，无现货 skip 分支"""
    adapter = _FundingAdapter([])
    rec.funding_breaks(WID, adapter, "BTCUSDT.BINANCE", since_ms=5, local_positions={}, db=db_session)
    assert adapter.calls == [{"symbol": "BTCUSDT", "income_type": "FUNDING_FEE", "start_ms": 5}]


def _add_trade(session, fill_id, instrument_id, rt=None, pnl=0.25):
    session.add(
        WorkerTrade(
            worker_id=WID,
            fill_id=fill_id,
            instrument_id=instrument_id,
            side="buy",
            order_type="market",
            quantity=1.0,
            price=100.0,
            notional=100.0,
            round_trip_id=rt,
            realized_pnl=pnl,
        )
    )


def test_close_consistency_healthy(db_session):
    """正常配对：finalize 行已回填 pnl + 无 CLOSED 残破 → ok"""
    # 一组正常 rt：组键尾部 fill7，finalize 行 fill_id=...:fill7:...，pnl 已回填
    _add_trade(db_session, "paper:9:fill7:100", "BTCUSDT.BINANCE", rt="rt:9:fill7", pnl=-2.5)
    _add_trade(db_session, "paper:9:fill2:90", "BTCUSDT.BINANCE", rt="rt:9:fill7", pnl=None)

    out = rec.close_consistency(WID, db=db_session)
    assert out["ok"] is True and out["counts"] == {"closed_without_rt": 0, "rt_unfilled_pnl": 0}


def test_close_consistency_breaks(db_session):
    """两类 break：CLOSED 无配对组 + finalize 行盈亏未回填 → WARNING 落库"""
    # break 1：ETH 有 CLOSED 持仓且有成交、但零 rt 组（配对链完全断裂）
    db_session.add(
        WorkerPosition(
            worker_id=WID,
            position_id="pos1",
            instrument_id="ETHUSDT.BINANCE",
            position_side="long",
            quantity=0.0,
            entry_price=1.0,
            status="CLOSED",
        )
    )
    _add_trade(db_session, "paper:9:fill3:88", "ETHUSDT.BINANCE")  # 无 rt 组
    # break 2：rt 组产出但 finalize 行 realized_pnl 为 NULL（回填断裂）
    _add_trade(db_session, "paper:9:fill7:100", "BTCUSDT.BINANCE", rt="rt:9:fill7", pnl=None)
    db_session.commit()

    out = rec.close_consistency(WID, db=db_session)
    assert out["ok"] is False
    assert out["counts"] == {"closed_without_rt": 1, "rt_unfilled_pnl": 1}
    assert out["instrument_ids"] == ["ETHUSDT.BINANCE"]
    (row,) = _recon_logs(db_session)
    assert row.level == "WARNING" and json.loads(row.message)["kind"] == "close"


def test_run_funding_close_reconcile_critical(tmp_path, db_session):
    """一条龙：funding + close 各落一条摘要"""
    from types import SimpleNamespace

    class _Driver:
        def snapshot(self):
            # 引擎 LocalSnapshot 是属性对象（.positions），非 dict
            return SimpleNamespace(positions={"BTCUSDT.BINANCE": 0.5}, cash=1.0, fill_ids=[])

    _add_trade(db_session, "paper:9:fill7:100", "BTCUSDT.BINANCE", rt="rt:9:fill7", pnl=1.2)
    db_session.commit()

    out = rec.run_funding_close_reconcile(
        WID,
        _Driver(),
        _FundingAdapter([_income("0.5")]),
        "BTCUSDT.BINANCE",
        since_ms=0,
        db=db_session,
    )
    assert [item["kind"] for item in out] == ["funding", "close"]
    assert all(item["ok"] for item in out)
    assert len(_recon_logs(db_session)) == 2  # 每类各落一条
