"""美股测试隔离：parquet 根指到临时目录，避免把样本写进真实数据目录（与 cn_a 同）。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from collector.db.database import Base, _import_all_models
from market.us import parquet_store


@pytest.fixture(autouse=True)
def isolated_us_parquet(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def db_session():
    # 与 cn_a test_data.py 同款：SQLite 内存 + 注册全部模型 + create_all。
    _import_all_models()
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
