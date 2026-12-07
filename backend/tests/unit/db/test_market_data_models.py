"""A 股市场数据模型（instrument_specs / market_data_datasets）测试。

覆盖 AC-1/AC-2/AC-8：规格注册与重复拒绝、数据集绑定元数据可追溯。
日线行情已改 parquet 存储，不再有 ORM 表。
"""

from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

# worker/strategy mapper 先注册，避免全局 mapper configure 失败
import strategy.models
import worker.models
from collector.db.database import Base, _import_all_models
from collector.db.models import InstrumentSpecRecord, MarketDataDataset


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def _spec(**overrides):
    base = dict(
        instrument_id="600000.XSHG",
        venue="XSHG",
        raw_symbol="600000",
        instrument_class="equity",
        market="cn_a",
        currency="CNY",
        multiplier=Decimal(1),
        lot_size=100,
        price_tick=Decimal("0.01"),
        t_plus_one=True,
        spec_json=None,
        active=True,
    )
    base.update(overrides)
    return InstrumentSpecRecord(**base)


def test_models_are_registered_in_metadata() -> None:
    _import_all_models()
    for table_name in ("instrument_specs", "market_data_datasets"):
        assert table_name in Base.metadata.tables, f"{table_name} 未注册到 metadata"


def test_spec_roundtrip_and_query(db_session) -> None:
    db_session.add(_spec())
    db_session.commit()
    row = db_session.scalars(select(InstrumentSpecRecord)).one()
    assert row.instrument_id == "600000.XSHG"
    assert row.venue == "XSHG"
    assert row.currency == "CNY"
    assert row.multiplier == Decimal(1)
    assert row.lot_size == 100
    assert row.t_plus_one is True


def test_duplicate_spec_for_same_venue_raw_class_rejected(db_session) -> None:
    db_session.add(_spec())
    db_session.commit()
    db_session.add(_spec())  # 同 venue/raw/class 重复注册
    with pytest.raises(IntegrityError):
        db_session.commit()


def test_same_raw_different_venue_specs_coexist(db_session) -> None:
    # 同 raw 不同 venue 的规格必须可并存（不默认合并）
    db_session.add(_spec())
    db_session.add(_spec(instrument_id="600000.XSHE", venue="XSHE"))
    db_session.commit()
    assert len(db_session.scalars(select(InstrumentSpecRecord)).all()) == 2


def _dataset(**overrides):
    base = dict(
        instrument_id="600000.XSHG",
        venue="XSHG",
        raw_symbol="600000",
        source="akshare_tx",
        data_type="kline",
        interval="1d",
        adjust="raw",
        start_ts=1764528000000000000,
        end_ts=1764873600000000000,
        provider_version="1.20.74",
    )
    base.update(overrides)
    return MarketDataDataset(**base)


def test_dataset_roundtrip_and_unique_scope(db_session) -> None:
    db_session.add(_dataset())
    db_session.commit()
    row = db_session.scalars(select(MarketDataDataset)).one()
    assert row.source == "akshare_tx"
    assert row.adjust == "raw"
    assert row.provider_version == "1.20.74"
    # 不同 source 的同区间数据集可并存（备选数据源不互相覆盖）
    db_session.add(_dataset(source="akshare_em"))
    db_session.commit()
    assert len(db_session.scalars(select(MarketDataDataset)).all()) == 2
