"""LiveTradeSync 最小自检：symbol 契约 + Rust UserTrade dict 映射 + sync_once 订单落库
（sqlite 内存 DB）+ P0-03 数据隔离（影子账本 fill_ids / positions 归属锚点）。

签名链路：成交/持仓经 axon_quant Rust 签名直连（SignedBinanceAdapter），回报为
Rust dict 契约（trade_id 归一 "binfut:{SYMBOL}:{tid}"，与影子账本 fill_id 同源）。
-1021 时钟自愈已在 axon_quant Rust 侧单测覆盖，Python 侧不再重复。
"""

from datetime import datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import strategy.models
import worker.live_trade_sync as lts
from collector.db.database import Base
from worker.live_trade_sync import LiveTradeSync
from worker.models import WorkerOrder, WorkerPosition, WorkerTrade

# 本文件 fake 成交对应的影子账本锚点集（两笔都归属本 worker；与 Rust fill_id 同型直接集合比对）
_ANCHORS = {"binfut:BTCUSDT:373270969", "binfut:BTCUSDT:373270970"}


class _FakeAdapter:
    """SignedBinanceAdapter 替身：Rust dict 契约形态，方法级行为由各用例覆盖"""

    def __init__(self):
        self.trades: list[dict] = []
        self.positions: list[dict] = []
        self.trades_calls: list[dict] = []

    def fetch_my_trades(self, symbol, since_ms=None, limit=None):
        self.trades_calls.append({"symbol": symbol, "since_ms": since_ms, "limit": limit})
        return self.trades

    def fetch_positions(self):
        return self.positions


@pytest.fixture(autouse=True)
def _no_cursor_db(monkeypatch):
    """本文件只测纯逻辑：关闭同步游标开关，__init__ 不读真库游标/真代理配置"""
    monkeypatch.setattr(lts, "get_flag", lambda key, default=True: False)
    monkeypatch.setattr(lts, "load_system_configs", lambda: {})


@pytest.fixture
def fake_adapter(monkeypatch) -> _FakeAdapter:
    """签名 adapter 工厂替身：LiveTradeSync 构造不触网，测试对 fake 塞数/断言调用"""
    fake = _FakeAdapter()
    monkeypatch.setattr(lts, "build_signed_binance_adapter", lambda *a, **k: fake)
    return fake


def _make_sync() -> LiveTradeSync:
    # 构造不联网：签名 adapter 已被 fake_adapter fixture 替换（credentials 为假值）
    return LiveTradeSync(worker_id=7, api_key="k", api_secret="s", instrument_ids=["BTCUSDT.BINANCE"])


def _rust_trade(tid: str, **overrides) -> dict:
    # Rust UserTrade dict 契约样本：Decimal 全为 str，trade_id 已归一为锚点同型
    sample = {
        "trade_id": f"binfut:BTCUSDT:{tid}",
        "symbol": "BTCUSDT",
        "_instrument_id": "BTCUSDT.BINANCE",
        "order_id": "o1",
        "client_order_id": "c1",
        "side": "buy",
        "price": 60000.0,
        "qty": 0.5,
        "quote_qty": 30000.0,
        "commission": "0.03",
        "commission_asset": "USDT",
        "realized_pnl": "0",
        "position_side": "BOTH",
        "order_type": None,
        "time_ms": 1750000000000,
    }
    sample.update(overrides)
    return sample


def test_symbol_contract_and_since(fake_adapter):
    s = _make_sync()
    # 统一身份与交易所 raw 代码在边界分开保存
    assert s.instrument_id == "BTCUSDT.BINANCE"
    assert s.raw_symbol == "BTCUSDT"
    assert s._since > 0


def test_duplicate_raw_symbol_identity_is_rejected(fake_adapter):
    """同一 raw 对应多个完整身份时不能静默覆盖，否则成交/仓位可能记错标的。"""
    with pytest.raises(ValueError, match="raw symbol BTCUSDT 同时映射到"):
        LiveTradeSync(
            worker_id=7,
            api_key="k",
            api_secret="s",
            instrument_ids=["BTCUSDT-PERP.BINANCE", "BTCUSDT.BINANCE"],
        )


def test_to_trade_data_mapping(fake_adapter):
    s = _make_sync()
    trade = _rust_trade("373270969", side="buy", qty=0.5, price=60000.0, realized_pnl="12.5", order_type="MARKET")
    d = s._to_trade_data(trade)
    assert d["worker_id"] == 7
    assert d["fill_id"] == "binfut:BTCUSDT:373270969", "Rust 归一 trade_id 与影子账本锚点同型"
    assert d["instrument_id"] == "BTCUSDT.BINANCE"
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
    # position_side 取 Rust 声明值（BOTH 归一 both，不从 side 推导）；trade 行 reduce_only 恒 False
    assert d["position_side"] == "both"
    assert d["reduce_only"] is False


def test_to_trade_data_missing_fields(fake_adapter):
    s = _make_sync()
    d = s._to_trade_data({"trade_id": "binfut:BTCUSDT:1", "side": "buy", "_instrument_id": "BTCUSDT.BINANCE"})
    assert d["order_type"] == "MARKET"  # Rust order_type 缺失（None）兜底市价
    assert d["fee"] == 0.0
    assert d["fee_currency"] == "USDT"
    assert d["realized_pnl"] is None
    assert d["entry_time"] is None
    assert d["client_order_id"] is None
    assert d["venue_order_id"] is None
    # side 缺失属脏回报：vocab 归一层抛 ValueError，由 sync_once 兜底中断本轮（脏路径不落盘）
    with pytest.raises(ValueError):
        s._to_trade_data({"trade_id": "binfut:BTCUSDT:1", "_instrument_id": "BTCUSDT.BINANCE"})


def test_to_trade_data_bad_realized_pnl(fake_adapter):
    s = _make_sync()
    d = s._to_trade_data(_rust_trade("2", side="sell", realized_pnl="abc"))
    assert d["realized_pnl"] is None


def test_sync_once_persists_order_rows(fake_adapter: _FakeAdapter, monkeypatch):
    """成交落库时以 client_order_id 落 FILLED 订单行；重拉查重命中不重复累加。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    ts = 1750000000000
    fake_adapter.trades = [
        _rust_trade("373270969", side="buy", price=60000.0, time_ms=ts, client_order_id="c1", order_id="o1"),
        # 无 clientOrderId（空串）→ 退 venue orderId
        _rust_trade("373270970", side="sell", price=61000.0, time_ms=ts + 1000, client_order_id="", order_id="o2"),
    ]
    s = _make_sync()

    assert s.sync_once(local_fill_ids=_ANCHORS) == 2
    # Rust 拉取契约：传交易所 raw symbol，毫秒游标作 since_ms 增量
    assert fake_adapter.trades_calls[-1] == {"symbol": "BTCUSDT", "since_ms": s._since, "limit": None}
    with factory() as db:
        orders = {o.client_order_id: o for o in db.scalars(select(WorkerOrder)).all()}
    assert set(orders) == {"c1", "o2"}
    o1 = orders["c1"]
    assert o1.status == "FILLED"
    # 落库方向词汇统一为 canonical 小写（上游原词大小写由 crud 归一）
    assert o1.side == "buy"
    assert o1.instrument_id == "BTCUSDT.BINANCE"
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


def test_sync_positions_upsert_and_close(fake_adapter: _FakeAdapter, monkeypatch):
    """持仓对账落库：影子账本净额为权威源，账户级 fetch_positions 仅做富化——
    OPEN 行 upsert，影子账本清零后 CLOSE（幻影持仓根治点）。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()
    fake_adapter.positions = [
        {
            "symbol": "BTCUSDT",
            "side": "Buy",
            "quantity": 3.0,  # 账户级数量（共享账户下含他人）不得进入归属链路
            "avg_entry_price": 60000.0,
            "mark_price": 61000.0,
            "unrealized_pnl": 500.0,
            "initial_margin": "3050.0",
            "leverage": "10",
            "break_even_price": "60120.5",
            "liquidation_price": "55000.0",
        },
        # 合约数为 0 的回报行（交易所空仓也返回条目）必须被过滤
        {"symbol": "BTCUSDT", "side": "Buy", "quantity": 0},
    ]

    assert s.sync_positions(local_positions={"BTCUSDT.BINANCE": 0.5}) == 1
    with factory() as db:
        rows = db.scalars(select(WorkerPosition)).all()
    assert len(rows) == 1
    row = rows[0]
    assert row.position_id == "live:7:BTCUSDT.BINANCE"
    assert row.instrument_id == "BTCUSDT.BINANCE"
    assert row.status == "OPEN"
    assert row.position_side == "long"
    # 数量/方向取影子账本净额，不是账户级 quantity
    assert row.quantity == pytest.approx(0.5)
    assert row.entry_price == pytest.approx(60000.0)
    assert row.current_price == pytest.approx(61000.0)
    assert row.unrealized_pnl == pytest.approx(500.0)
    assert row.margin_used == pytest.approx(3050.0)
    # 交易所富化列：Rust 直出杠杆直取、两平价/强平价原生透出；
    # margin_ratio Rust 未透出，前端显示 —
    assert row.leverage == pytest.approx(10.0)
    assert row.breakeven_price == pytest.approx(60120.5)
    assert row.liquidation_price == pytest.approx(55000.0)
    assert row.margin_ratio is None

    # 影子账本清零（引擎确认无仓）→ OPEN 行收口 CLOSED；
    # 注意此时账户级 fetch_positions 仍回报持仓（共享账户他人仓位），不得阻挠收口
    assert s.sync_positions(local_positions={}) == 1
    with factory() as db:
        row = db.scalars(select(WorkerPosition)).one()
    assert row.status == "CLOSED"
    assert row.closed_at is not None

    # 重启重演重新持仓 → CLOSED 行复活为 OPEN（position_id 稳定，与 paper 同语义）
    assert s.sync_positions(local_positions={"BTCUSDT.BINANCE": 0.5}) == 1
    with factory() as db:
        rows = db.scalars(select(WorkerPosition)).all()
    assert len(rows) == 1  # 不另起新行
    assert rows[0].status == "OPEN"


def test_sync_positions_none_anchor_is_conservative_skip(fake_adapter: _FakeAdapter, monkeypatch):
    """local_positions=None（拿不到影子账本）→ 本轮保守跳过：不落新行、不收口旧行。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()
    fake_adapter.positions = [{"symbol": "BTCUSDT", "side": "Buy", "quantity": 1.0}]

    # 先落一行 OPEN
    assert s.sync_positions(local_positions={"BTCUSDT.BINANCE": 0.5}) == 1

    # None：既不改数也不收口（宁留旧行也不把账户级脏仓位写进来）
    assert s.sync_positions() == 0
    with factory() as db:
        row = db.scalars(select(WorkerPosition)).one()
    assert row.status == "OPEN"
    assert row.quantity == pytest.approx(0.5)


def test_sync_positions_venue_position_never_attributed(fake_adapter: _FakeAdapter, monkeypatch):
    """P0-03 数据隔离核心：账户级 fetch_positions 里其他 worker 的仓位不得落本 worker 行。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()
    fake_adapter.positions = [
        # 本 worker 的 BTC 仓（供富化）
        {"symbol": "BTCUSDT", "side": "Buy", "quantity": 0.5, "avg_entry_price": 60000.0},
        # 共享账户里其他 worker 的 ETH 仓——影子账本不含它，绝不能落行
        {"symbol": "ETHUSDT", "side": "Buy", "quantity": 1.217, "avg_entry_price": 1642.0},
    ]

    assert s.sync_positions(local_positions={"BTCUSDT.BINANCE": 0.5}) == 1
    with factory() as db:
        rows = db.scalars(select(WorkerPosition)).all()
    assert {r.instrument_id for r in rows} == {"BTCUSDT.BINANCE"}, "ETH 仓位属其他 worker，禁止混入"


def test_sync_positions_rust_fields_missing_is_none(fake_adapter: _FakeAdapter, monkeypatch):
    """Rust Position 未透出的富化列（杠杆/两平/强平/保证金比率）落 None，不在 Python 侧推算。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()
    fake_adapter.positions = [{"symbol": "BTCUSDT", "side": "Buy", "quantity": 2.0, "avg_entry_price": 1700.0}]

    assert s.sync_positions(local_positions={"BTCUSDT.BINANCE": 2.0}) == 1
    with factory() as db:
        row = db.scalars(select(WorkerPosition)).one()
    assert row.leverage is None
    assert row.breakeven_price is None
    assert row.liquidation_price is None
    assert row.margin_ratio is None


def test_sync_positions_fetch_failure_is_harmless(fake_adapter: _FakeAdapter, monkeypatch):
    """fetch_positions(富化) 抛错不反噬 tick 循环：行照常落库，富化列取缺省"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()

    def _boom():
        raise RuntimeError("network down")

    monkeypatch.setattr(fake_adapter, "fetch_positions", _boom)
    # 影子账本仍是归属权威：富化拿不到只损失展示列，不损失仓位事实
    assert s.sync_positions(local_positions={"BTCUSDT.BINANCE": 0.5}) == 1
    with factory() as db:
        row = db.scalars(select(WorkerPosition)).one()
    assert row.status == "OPEN"
    assert row.quantity == pytest.approx(0.5)
    assert row.entry_price == 0.0
    assert row.leverage is None


def test_sync_once_fill_id_isolation(fake_adapter: _FakeAdapter, monkeypatch):
    """P0-03 数据隔离：锚点未命中的账户级成交一律不落库（含订单行），命中的照常落。

    共享账户下 fetch_my_trades 会拉回其他 worker 的成交，本测试模拟两笔回报
    （一笔本 worker 的 fill、一笔别人的），只有锚点命中的那笔可落库。
    """
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    ts = 1750000000000
    fake_adapter.trades = [
        _rust_trade("373270969", time_ms=ts),  # 本 worker（锚点命中）
        _rust_trade(  # 其他 worker（锚点未命中）
            "373270977",
            side="sell",
            qty=1.0,
            price=61000.0,
            time_ms=ts + 1000,
            client_order_id="c-other",
            order_id="o-other",
        ),
    ]
    s = _make_sync()

    assert s.sync_once(local_fill_ids={"binfut:BTCUSDT:373270969"}) == 1
    with factory() as db:
        fill_ids = {t.fill_id for t in db.scalars(select(WorkerTrade)).all()}
        order_ids = {o.client_order_id for o in db.scalars(select(WorkerOrder)).all()}
    assert fill_ids == {"binfut:BTCUSDT:373270969"}, "锚点未命中的账户级成交不得落本 worker 的成交表"
    assert order_ids == {"c1"}, "被隔离成交连带产生的订单行同样不得落库"


def test_sync_once_adapter_error_propagates(fake_adapter: _FakeAdapter):
    """签名通道异常原样上抛（不做更宽的吞异常），由策略管理器异常兜底捕获。

    -1021 时钟偏差的重试自愈在 axon_quant Rust 侧（signed_request）单测覆盖。
    """
    s = _make_sync()

    def _boom(symbol, since_ms=None, limit=None):
        raise RuntimeError("network down")

    fake_adapter.fetch_my_trades = _boom
    with pytest.raises(RuntimeError):
        s.sync_once(local_fill_ids=set())


def test_sync_once_none_anchor_never_writes(fake_adapter: _FakeAdapter, monkeypatch):
    """local_fill_ids=None（拿不到影子账本）→ 宁可漏记也不把别人的成交记到本 worker 头上。"""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(lts, "get_db_session", factory)

    s = _make_sync()
    fake_adapter.trades = [_rust_trade("373270969", commission="0")]

    assert s.sync_once() == 0
    with factory() as db:
        assert len(db.scalars(select(WorkerTrade)).all()) == 0
        assert len(db.scalars(select(WorkerOrder)).all()) == 0


def test_okx_venue_uses_native_inst_id_and_passphrase(monkeypatch):
    """OKX 成交同步走应用层签名 REST，raw symbol 用原生 BTC-USDT-SWAP。"""
    captured: dict = {}

    def _fake_build(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(lts, "build_signed_okx_adapter", _fake_build)
    sync = LiveTradeSync(
        worker_id=9,
        api_key="k",
        api_secret="s",
        instrument_ids=["BTCUSDT-PERP.OKX"],
        venue="OKX",
        passphrase="p",
    )
    assert sync.venue == "OKX"
    assert sync.raw_symbols == ["BTC-USDT-SWAP"]
    assert captured["args"][2] == "p"
    assert captured["kwargs"]["testnet"] is True


def test_venue_mismatch_is_rejected(monkeypatch):
    monkeypatch.setattr(lts, "build_signed_okx_adapter", lambda *a, **k: object())
    with pytest.raises(ValueError, match="仅支持 OKX venue"):
        LiveTradeSync(
            worker_id=9,
            api_key="k",
            api_secret="s",
            instrument_ids=["BTCUSDT-PERP.BINANCE"],
            venue="OKX",
            passphrase="p",
        )
