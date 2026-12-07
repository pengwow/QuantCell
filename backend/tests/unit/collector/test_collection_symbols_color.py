"""采集页品种选项必须透传自选组标识色。

前端标的下拉（回测配置 / Worker 弹窗）用 `pool.color` 画组色圆点，与数据管理页
自选组保持一致。这个字段一旦在 `/data-pools/collection/symbols` 被漏掉，
下拉里所有组都会回落成同一个默认色——UI 看着正常但颜色语义丢失，故留断言守住。
"""

from unittest.mock import MagicMock, patch

from collector.api.data_pool import get_collection_symbols
from collector.schemas_data_pool import CollectionSymbolPool


def test_pool_schema_color_is_optional():
    """显式给色原样保留；不给时为 None（前端据此回落默认色）。"""
    assert CollectionSymbolPool(id=1, name="自选", color="#722ed1", symbols=[]).color == "#722ed1"
    assert CollectionSymbolPool(id=2, name="自选", symbols=[]).color is None


def test_collection_symbols_returns_pool_color():
    """端到端透传：DataPool 行里的 color 必须出现在响应里。"""
    pool_rows = [
        {"id": 1, "name": "热门货币对", "color": "#1890ff"},
        {"id": 2, "name": "未设色的组", "color": None},
    ]
    db = MagicMock()
    db.query.return_value.filter_by.return_value.filter.return_value.all.return_value = []
    db.query.return_value.filter.return_value.all.return_value = []

    with (
        patch("collector.api.data_pool.DataPool.get_all", return_value=pool_rows),
        patch("collector.api.data_pool.DataPool.get_assets", return_value=["BTC/USDT"]),
        patch("collector.db.database.SessionLocal", return_value=db),
        patch("collector.db.database.init_database_config"),
    ):
        res = get_collection_symbols(type=None, exchange=None)

    pools = res.data.data_pools
    assert [p.id for p in pools] == [1, 2]
    assert pools[0].color == "#1890ff"
    assert pools[1].color is None
    assert pools[0].symbols == ["BTC/USDT"]


def _catalog_row(raw_symbol: str):
    return MagicMock(raw_symbol=raw_symbol)


def _run_collection_symbols(*, pool_assets, catalog, type=None, exchange=None):
    """跑一次接口，返回 (data_pools, direct_symbols)。"""
    db = MagicMock()
    mock_q = MagicMock()
    mock_q.filter.return_value = mock_q  # 允许多次 filter 链式调用
    mock_q.all.return_value = catalog
    db.query.return_value = mock_q

    with (
        patch("collector.api.data_pool.DataPool.get_all", return_value=[{"id": 1, "name": "组", "color": None}]),
        patch("collector.api.data_pool.DataPool.get_assets", return_value=pool_assets),
        patch("collector.db.database.SessionLocal", return_value=db),
        patch("collector.db.database.init_database_config"),
    ):
        res = get_collection_symbols(type=type, exchange=exchange)
    return res.data.data_pools, res.data.direct_symbols


def test_pool_members_filtered_to_requested_market():
    """池子里别的交易所/未同步的 raw 不能透出：否则前端会映射出本市场不存在的 ID。"""
    pools, direct = _run_collection_symbols(
        pool_assets=["BTC/USDT", "SOL/USDT"],
        catalog=[_catalog_row("BTCUSDT"), _catalog_row("ETHUSDT")],
        type="spot",
        exchange="binance",
    )
    assert pools[0].symbols == ["BTC/USDT"]
    assert direct == ["BTCUSDT", "ETHUSDT"]


def test_pool_members_unfiltered_without_market():
    """不指定市场时保持旧行为（原样透传），不静默过滤。"""
    pools, _ = _run_collection_symbols(
        pool_assets=["BTC/USDT", "SOL/USDT"],
        catalog=[_catalog_row("BTCUSDT")],
    )
    assert pools[0].symbols == ["BTC/USDT", "SOL/USDT"]
