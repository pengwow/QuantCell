"""标的目录统一：*_symbols → *_instruments。

- 新建 crypto_instruments / stock_instruments / futures_instruments；
- crypto_symbols 数据迁入 crypto_instruments，旧表降级为 crypto_symbols_legacy；
- 建跨资产只读视图 instruments。

历史上本文件与 54_add_market_data_models.py 同时使用 revision=54，
导致两个 head，且版本表的一行 54 无法说明实际执行了哪一个迁移。
现将本迁移改为 55，并把市场数据表迁移作为唯一父节点；升级时按实际
表结构补建缺失的一半，兼容旧库只执行过其中一个 54 的情况。

Revision ID: 55
Revises: 54
Create Date: 2026-12-07
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa

from alembic import op
from collector.db.instrument_catalog import (
    ensure_instrument_view,
    migrate_legacy_crypto,
)

revision = "55"
down_revision = "54"
branch_labels = None
depends_on = None

_LEGACY = "crypto_symbols"
_LEGACY_BACKUP = "crypto_symbols_legacy"
_CRYPTO = "crypto_instruments"
_STOCK = "stock_instruments"
_FUTURES = "futures_instruments"

_STATUS_CHECK = "status IN ('active', 'suspended', 'delisted')"

# 54 曾经重号，旧库可能只执行了目录迁移而没有执行市场数据表迁移。
# 这里复用原迁移的幂等建表逻辑，避免复制三份 DDL；只在 55 升级时补缺口。
_market_data_spec = importlib.util.spec_from_file_location(
    "migration_54_market_data_models",
    Path(__file__).with_name("54_add_market_data_models.py"),
)
if _market_data_spec is None or _market_data_spec.loader is None:
    raise RuntimeError("无法加载 54_add_market_data_models.py")
_market_data_migration = importlib.util.module_from_spec(_market_data_spec)
_market_data_spec.loader.exec_module(_market_data_migration)


def _instrument_columns() -> list[sa.Column]:
    return [
        sa.Column("instrument_id", sa.String(64), primary_key=True),
        sa.Column("asset_class", sa.String(16), nullable=False),
        sa.Column("instrument_class", sa.String(16), nullable=False),
        sa.Column("venue", sa.String(32), nullable=False),
        sa.Column("raw_symbol", sa.String(64), nullable=False),
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("listed_at", sa.Date(), nullable=True),
        sa.Column("delisted_at", sa.Date(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]


def _indexes(table: str) -> None:
    for column in ("asset_class", "instrument_class", "venue", "status"):
        op.create_index(f"ix_{table}_{column}", table, [column])


def _create_crypto_table() -> None:
    op.create_table(
        _CRYPTO,
        *_instrument_columns(),
        sa.Column("base", sa.String(32), nullable=True),
        sa.Column("quote", sa.String(32), nullable=True),
        sa.Column("precision", sa.Text(), nullable=True),
        sa.Column("limits", sa.Text(), nullable=True),
        sa.UniqueConstraint("venue", "raw_symbol", "instrument_class", name="uq_crypto_instrument"),
        sa.CheckConstraint("asset_class = 'crypto'", name="ck_crypto_asset_class"),
        sa.CheckConstraint("instrument_class IN ('spot', 'swap')", name="ck_crypto_instrument_class"),
        sa.CheckConstraint(_STATUS_CHECK, name="ck_crypto_status"),
    )
    _indexes(_CRYPTO)


def _create_stock_table() -> None:
    op.create_table(
        _STOCK,
        *_instrument_columns(),
        sa.Column("board", sa.String(32), nullable=True),
        sa.Column("lot_size", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("currency", sa.String(8), nullable=False, server_default="CNY"),
        sa.UniqueConstraint("venue", "raw_symbol", name="uq_stock_instrument"),
        sa.CheckConstraint("asset_class = 'stock'", name="ck_stock_asset_class"),
        sa.CheckConstraint("instrument_class = 'equity'", name="ck_stock_instrument_class"),
        sa.CheckConstraint(_STATUS_CHECK, name="ck_stock_status"),
    )
    _indexes(_STOCK)


def _create_futures_table() -> None:
    op.create_table(
        _FUTURES,
        *_instrument_columns(),
        sa.Column("underlying", sa.String(32), nullable=True),
        sa.Column("multiplier", sa.DECIMAL(20, 8), nullable=True),
        sa.Column("tick_size", sa.DECIMAL(20, 8), nullable=True),
        sa.Column("margin_rate", sa.DECIMAL(10, 6), nullable=True),
        sa.Column("expiry", sa.Date(), nullable=True),
        sa.Column("is_main", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.UniqueConstraint("venue", "raw_symbol", name="uq_futures_instrument"),
        sa.CheckConstraint("asset_class = 'futures'", name="ck_futures_asset_class"),
        sa.CheckConstraint("instrument_class = 'futures'", name="ck_futures_instrument_class"),
        sa.CheckConstraint(_STATUS_CHECK, name="ck_futures_status"),
    )
    _indexes(_FUTURES)


def _create_missing_tables(inspector: sa.Inspector) -> None:
    if not inspector.has_table(_CRYPTO):
        _create_crypto_table()
    if not inspector.has_table(_STOCK):
        _create_stock_table()
    if not inspector.has_table(_FUTURES):
        _create_futures_table()


def upgrade() -> None:
    bind = op.get_bind()

    # 正常链路已在 54 建过这些表；重号旧库若缺少它们，在此按原 DDL 补齐。
    _market_data_migration.upgrade()

    inspector = sa.inspect(bind)
    _create_missing_tables(inspector)

    # 启动时 create_all 可能已建空表；helper 幂等处理“旧表存在 + 新表空/已有数据”两种情况。
    migrate_legacy_crypto(bind)

    ensure_instrument_view(bind)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    bind.execute(sa.text("DROP VIEW IF EXISTS instruments"))
    for table in (_FUTURES, _STOCK, _CRYPTO):
        if inspector.has_table(table):
            op.drop_table(table)
    if inspector.has_table(_LEGACY_BACKUP):
        op.rename_table(_LEGACY_BACKUP, _LEGACY)
