"""CFFEX IF 测试共享 fixture：内存 SQLite 并注册 IF 合约规格。

db fixture 原在 test_gate.py 中定义，被 test_precheck.py 以 re-import 方式
复用会触发 ruff F811（fixture 名与测试函数参数重定义），按 pytest 惯例
移入 conftest 对同目录全部测试可见。
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import strategy.models  # create_all 前必须注册 ORM 模型
import worker.models
from collector.db.database import Base
from market.cffex_if.share import cffex_if_spec, register_cffex_if_spec

_LISTED = "2025-12-01"
_EXPIRY = "2025-12-19"


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        spec = cffex_if_spec("IF2512.CFFEX", listed_at=_LISTED, last_trade_date=_EXPIRY)
        register_cffex_if_spec(session, spec)
        session.commit()
        yield session
        session.rollback()
