"""A 股测试的隔离：parquet 根指到临时目录，避免把样本写进真实数据目录。"""

from __future__ import annotations

import pytest

from market.cn_a import parquet_store


@pytest.fixture(autouse=True)
def isolated_stock_parquet(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "get_source_data_dir", lambda: tmp_path)
    return tmp_path
