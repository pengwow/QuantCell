"""LiveTradeSync 最小自检：ccxt 符号推导 + trade 字段映射 + sync_once 订单落库（sqlite 内存 DB）
+ P0-03 数据隔离（影子账本 fill_ids / positions 归属锚点）。

锚点口径：symbol "BTC/USDT" → fill_id 归一 "binfut:BTCUSDT:{trade_id}"（同 Rust 影子账本）。
"""

from datetime import datetime

import ccxt
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import strategy.models
import worker.live_trade_sync as lts
from collector.db.database import Base
from worker.live_trade_sync import LiveTradeSync
from worker.models import WorkerOrder, WorkerPosition, WorkerTrade

# 本文件 fake 成交对应的影子账本锚点集（两笔都归属本 worker）
_ANCHORS = {"binfut:BTCUSDT:373270969", "binfut:BTCUSDT:373270970"}


@pytest.fixture(autouse=True)
def _no_cursor_db(monkeypatch):
    """本文件只测纯逻辑：关闭同步游标开关，__init__ 不读真库游标/真代理配置"""
    monkeypatch.setattr(lts, "get_flag", lambda key, default=True: False)
    monkeypatch.setattr(lts, "load_system_configs", lambda: {})


def _make_sync() -> LiveTradeSync:
    # 构造不联网：ccxt 实例纯对象装配（credentials 为假值，不发起请求）
    return LiveTradeSync(worker_id=7, api_key="k", api_secret="s", symbol="BTC/USDT")


def test_ccxt_symbol_suffix_and_since():
    s = _make_sync()
    assert s._ccxt_symbol == "BTC/USDT:USDT"
    assert s._since > 0
    # DB symbol 口径与 LiveTradeRecorder（instrument_id）一致
    assert s.symbol == "BTC/USDT"


def test_to_trade_data_mapping():
    s = _make_sync()
    trade = {
        "id": "373270969",
        "side": "buy",
        "amount": 0.5,
        "price": 60000.0,
        "timestamp": 1750000000000,
        "fee": {"cost": 0.03, "currency": "USDT"},
        "info": {"realizedPnl": "12.5"},
    }
    d = s._to_trade_data(trade)
    assert d["worker_id"] == 7
    assert d["fill_id"] == "373270969"
    assert d["symbol"] == "BTC/USDT"
    assert d["side"] == "buy"
    assert d["order_type"] == "MARKET"
    assert d["quantity"] == 0.5
    assert d["price"] == 60000.0
    assert d["notional"] == 30000.0
    assert d["fee"] == 0.03
    assert d["fee_currency"] == "USDT"
    assert d["realized_pnl"] == 12.5
    assert d["realized_pnl_pct"] is None
    assert d["entry_time"] == datetime.fromtimestamp(1750000000)
    assert d["exit_time"] is None
    # 新契约键：现货/无 positionSide 回报兜底 both（声明值，不从 side 推导）；trade 行 reduce_only 恒 False
    assert d["position_side"] == "both"
    assert d["reduce_only"] is False


def test_to_trade_data_missing_fields():
    s = _make_sync()
    d = s._to_trade_data({"id": "1", "side": "buy"})
    assert d["order_type"] == "MARKET"
    assert d["fee"] == 0.0
    assert d["fee_currency"] == "USDT"
    assert d["realized_pnl"] is None
    assert d["entry_time"] is None
    # side 缺失属脏回报：vocab 归一层抛 ValueError，由 sync_once 兜底中断本轮（脏路径不落盘）
    with pytest.raises(ValueError):
        s._to_trade_data({"id": "1"})


def test_to_trade_data_bad_realized_pnl():
    s = _make_sync()
    d = s._to_trade_data({"id": "2", "side": "sell", "info": {"realizedPnl": "abc"}})
    assert d["realized_pnl"] is None


def test_sync_once_persists_order_rows(monkeypatch):
    """成交落库时以 clientOrderId 落 FILLED 订单行；重拉查重命中不重复累加。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    ts = 1750000000000
    trades = [
        {
            "id": "373270969",
            "side": "buy",
            "amount": 0.5,
            "price": 60000.0,
            "timestamp": ts,
            "fee": {"cost": 0.03, "currency": "USDT"},
            "orderType": "market",
            "info": {"clientOrderId": "c1", "orderId": "o1"},
        },
        {
            "id": "373270970",
            "side": "sell",
            "amount": 0.5,
            "price": 61000.0,
            "timestamp": ts + 1000,
            "fee": {"cost": 0.03, "currency": "USDT"},
            "info": {"orderId": "o2"},  # 无 clientOrderId → 退 venue orderId
        },
    ]
    s = _make_sync()
    monkeypatch.setattr(s.exchange.exchange, "fetch_my_trades", lambda symbol, since=None: trades)

    assert s.sync_once(local_fill_ids=_ANCHORS) == 2
    with factory() as db:
        orders = {o.client_order_id: o for o in db.scalars(select(WorkerOrder)).all()}
    assert set(orders) == {"c1", "o2"}
    o1 = orders["c1"]
    assert o1.status == "FILLED"
    # 落库方向词汇统一为 canonical 小写（上游原词大小写由 crud 归一）
    assert o1.side == "buy"
    assert o1.symbol == "BTC/USDT"
    assert o1.order_type == "MARKET"
    assert o1.filled_quantity == pytest.approx(0.5)
    assert o1.avg_fill_price == pytest.approx(60000.0)
    assert o1.venue_order_id == "o1"
    # 成交行同步落库（既有行为不回归）
    assert len(db.scalars(select(WorkerTrade)).all()) == 2

    # 同批重拉：trade 查重命中 → 订单 upsert 不触发，无重复行
    assert s.sync_once(local_fill_ids=_ANCHORS) == 0
    with factory() as db:
        assert len(db.scalars(select(WorkerOrder)).all()) == 2


def test_sync_positions_upsert_and_close(monkeypatch):
    """持仓对账落库：影子账本净额为权威源，账户级 fetch_positions 仅做富化——
    OPEN 行 upsert，影子账本清零后 CLOSE（幻影持仓根治点）。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()
    venue_long = [
        {
            "symbol": "BTC/USDT:USDT",
            "side": "long",
            "contracts": 3.0,  # 账户级数量（共享账户下含他人）不得进入归属链路
            "entryPrice": 60000.0,
            "markPrice": 61000.0,
            "unrealizedPnl": 500.0,
            "initialMargin": 3050.0,
            "notional": 30500.0,
            "leverage": 10,
            "liquidationPrice": 55000.0,
            "info": {"breakEvenPrice": "60120.5", "marginRatio": "0.0198"},
        },
        # 合约数为 0 的回报行（交易所空仓也返回条目）必须被过滤
        {"symbol": "BTC/USDT:USDT", "side": "long", "contracts": 0},
    ]
    monkeypatch.setattr(s.exchange.exchange, "fetch_positions", lambda symbols=None: venue_long)

    assert s.sync_positions(local_positions={"BTC/USDT": 0.5}) == 1
    with factory() as db:
        rows = db.scalars(select(WorkerPosition)).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.position_id == "live:7:BTC/USDT"
    assert row.symbol == "BTC/USDT"
    assert row.status == "OPEN"
    assert row.position_side == "long"
    # 数量/方向取影子账本净额，不是账户级 contracts
    assert row.quantity == pytest.approx(0.5)
    assert row.entry_price == pytest.approx(60000.0)
    assert row.current_price == pytest.approx(61000.0)
    assert row.unrealized_pnl == pytest.approx(500.0)
    assert row.margin_used == pytest.approx(3050.0)
    # 交易所富化列：杠杆直取、两平价/强平价原生透出、保证金比率×100 百分比口径
    assert row.leverage == pytest.approx(10.0)
    assert row.breakeven_price == pytest.approx(60120.5)
    assert row.liquidation_price == pytest.approx(55000.0)
    assert row.margin_ratio == pytest.approx(1.98)

    # 影子账本清零（引擎确认无仓）→ OPEN 行收口 CLOSED；
    # 注意此时账户级 fetch_positions 仍回报持仓（共享账户他人仓位），不得阻挠收口
    assert s.sync_positions(local_positions={}) == 1
    with factory() as db:
        row = db.scalars(select(WorkerPosition)).one()
    assert row.status == "CLOSED"
    assert row.closed_at is not None

    # 重启重演重新持仓 → CLOSED 行复活为 OPEN（position_id 稳定，与 paper 同语义）
    assert s.sync_positions(local_positions={"BTC/USDT": 0.5}) == 1
    with factory() as db:
        rows = db.scalars(select(WorkerPosition)).all()
    assert len(rows) == 1  # 不另起新行
    assert rows[0].status == "OPEN"


def test_sync_positions_none_anchor_is_conservative_skip(monkeypatch):
    """local_positions=None（拿不到影子账本）→ 本轮保守跳过：不落新行、不收口旧行。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()
    monkeypatch.setattr(
        s.exchange.exchange,
        "fetch_positions",
        lambda symbols=None: [{"symbol": "BTC/USDT:USDT", "contracts": 1.0, "side": "long"}],
    )

    # 先落一行 OPEN
    assert s.sync_positions(local_positions={"BTC/USDT": 0.5}) == 1

    # None：既不改数也不收口（宁留旧行也不把账户级脏仓位写进来）
    assert s.sync_positions() == 0
    with factory() as db:
        row = db.scalars(select(WorkerPosition)).one()
    assert row.status == "OPEN"
    assert row.quantity == pytest.approx(0.5)


def test_sync_positions_venue_position_never_attributed(monkeypatch):
    """P0-03 数据隔离核心：账户级 fetch_positions 里其他 worker 的仓位不得落本 worker 行。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()
    venue = [
        # 本 worker 的 BTC 仓（供富化）
        {"symbol": "BTC/USDT:USDT", "side": "long", "contracts": 0.5, "entryPrice": 60000.0},
        # 共享账户里其他 worker 的 ETH 仓——影子账本不含它，绝不能落行
        {"symbol": "ETH/USDT:USDT", "side": "long", "contracts": 1.217, "entryPrice": 1642.0},
    ]
    monkeypatch.setattr(s.exchange.exchange, "fetch_positions", lambda symbols=None: venue)

    assert s.sync_positions(local_positions={"BTC/USDT": 0.5}) == 1
    with factory() as db:
        rows = db.scalars(select(WorkerPosition)).all()
    assert {r.symbol for r in rows} == {"BTC/USDT"}, "ETH 仓位属其他 worker，禁止混入"


def test_sync_positions_leverage_inferred_when_missing(monkeypatch):
    """demo v3 positionRisk 无 leverage 字段 → 按 名义/初始保证金 推算（与账户总览同款兜底）。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()
    venue = [
        {
            "symbol": "ETH/USDT:USDT",
            "side": "long",
            "contracts": 2.0,
            "entryPrice": 1700.0,
            "notional": 3976.63,
            "initialMargin": 795.33,
            "info": {},
        }
    ]
    monkeypatch.setattr(s.exchange.exchange, "fetch_positions", lambda symbols=None: venue)
    assert s.sync_positions(local_positions={"ETH/USDT": 2.0}) == 1
    with factory() as db:
        row = db.scalars(select(WorkerPosition)).one()
    assert row.leverage == pytest.approx(5.0)
    assert row.breakeven_price is None
    assert row.liquidation_price is None
    assert row.margin_ratio is None


def test_sync_positions_fetch_failure_is_harmless(monkeypatch):
    """fetch_positions(富化) 抛错不反噬 tick 循环：行照常落库，富化列取缺省"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()

    def _boom(symbols=None):
        raise RuntimeError("network down")

    monkeypatch.setattr(s.exchange.exchange, "fetch_positions", _boom)
    # 影子账本仍是归属权威：富化拿不到只损失展示列，不损失仓位事实
    assert s.sync_positions(local_positions={"BTC/USDT": 0.5}) == 1
    with factory() as db:
        row = db.scalars(select(WorkerPosition)).one()
    assert row.status == "OPEN"
    assert row.quantity == pytest.approx(0.5)
    assert row.entry_price == 0.0
    assert row.leverage is None


def test_sync_once_fill_id_isolation(monkeypatch):
    """P0-03 数据隔离：锚点未命中的账户级成交一律不落库（含订单行），命中的照常落。

    共享账户下 fetch_my_trades 会拉回其他 worker 的成交，本测试模拟两笔回报
    （一笔本 worker 的 fill、一笔别人的），只有锚点命中的那笔可落库。
    """
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    ts = 1750000000000
    trades = [
        {
            "id": "373270969",  # 本 worker（锚点命中）
            "side": "buy",
            "amount": 0.5,
            "price": 60000.0,
            "timestamp": ts,
            "fee": {"cost": 0.03, "currency": "USDT"},
            "orderType": "market",
            "info": {"clientOrderId": "c1", "orderId": "o1"},
        },
        {
            "id": "373270977",  # 其他 worker（锚点未命中）
            "side": "sell",
            "amount": 1.0,
            "price": 61000.0,
            "timestamp": ts + 1000,
            "fee": {"cost": 0.03, "currency": "USDT"},
            "orderType": "market",
            "info": {"clientOrderId": "c-other", "orderId": "o-other"},
        },
    ]
    s = _make_sync()
    monkeypatch.setattr(s.exchange.exchange, "fetch_my_trades", lambda symbol, since=None: trades)

    assert s.sync_once(local_fill_ids={"binfut:BTCUSDT:373270969"}) == 1
    with factory() as db:
        fill_ids = {t.fill_id for t in db.scalars(select(WorkerTrade)).all()}
        order_ids = {o.client_order_id for o in db.scalars(select(WorkerOrder)).all()}
    assert fill_ids == {"373270969"}, "锚点未命中的账户级成交不得落本 worker 的成交表"
    assert order_ids == {"c1"}, "被隔离成交连带产生的订单行同样不得落库"


def test_signed_call_recalibrates_on_1021(monkeypatch):
    """-1021（时钟偏差超出 recvWindow）自愈：重校准交易所时间差后重试一次成功。

    宿主机时钟被跳变式修改时全部签到请求连续 -1021（2026-11-30 落库轮询故障），
    此处校验失败 → load_time_difference 重校准 → 重试的完整顺序。
    """
    s = _make_sync()
    ex = s.exchange.exchange
    calls = []

    def _fetch(symbol, since=None):
        calls.append(since)
        if len(calls) == 1:
            raise ccxt.BadRequest(
                'binance {"code":-1021,"msg":"Timestamp for this request is outside of the recvWindow."}'
            )
        return []

    monkeypatch.setattr(ex, "fetch_my_trades", _fetch)
    monkeypatch.setattr(ex, "load_time_difference", lambda: calls.append("resync"))

    assert s.sync_once(local_fill_ids=set()) == 0
    # 顺序：第一次请求失败 → 重校准 → 重试成功
    assert calls == [s._since, "resync", s._since]


def test_signed_call_1021_retries_once_then_raises(monkeypatch):
    """重试后仍 -1021：只重试一次即原样上抛（由策略管理器异常兜底捕获），不做死循环。"""
    s = _make_sync()
    ex = s.exchange.exchange
    calls = []

    def _fetch(symbol, since=None):
        calls.append(since)
        raise ccxt.BadRequest('binance {"code":-1021,"msg":"Timestamp for this request is outside of the recvWindow."}')

    monkeypatch.setattr(ex, "fetch_my_trades", _fetch)
    monkeypatch.setattr(ex, "load_time_difference", lambda: calls.append("resync"))

    with pytest.raises(ccxt.BadRequest):
        s.sync_once(local_fill_ids=set())
    assert calls.count("resync") == 1
    assert len(calls) == 3


def test_signed_call_non_1021_not_retried(monkeypatch):
    """非时间戳类错误照常上抛，不触发重校准（不做更宽的吞异常）。"""
    s = _make_sync()
    ex = s.exchange.exchange
    calls = []

    def _fetch(symbol, since=None):
        calls.append(since)
        raise ccxt.BadRequest('binance {"code":-2011,"msg":"Unknown order sent."}')

    monkeypatch.setattr(ex, "fetch_my_trades", _fetch)
    monkeypatch.setattr(ex, "load_time_difference", lambda: calls.append("resync"))

    with pytest.raises(ccxt.BadRequest):
        s.sync_once(local_fill_ids=set())
    assert calls == [s._since]


def test_sync_once_none_anchor_never_writes(monkeypatch):
    """local_fill_ids=None（拿不到影子账本）→ 宁可漏记也不把别人的成交记到本 worker 头上。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()
    trades = [
        {
            "id": "373270969",
            "side": "buy",
            "amount": 0.5,
            "price": 60000.0,
            "timestamp": 1750000000000,
            "fee": {"cost": 0.0, "currency": "USDT"},
            "info": {"clientOrderId": "c1", "orderId": "o1"},
        }
    ]
    monkeypatch.setattr(s.exchange.exchange, "fetch_my_trades", lambda symbol, since=None: trades)

    assert s.sync_once() == 0
    with factory() as db:
        assert len(db.scalars(select(WorkerTrade)).all()) == 0
        assert len(db.scalars(select(WorkerOrder)).all()) == 0
