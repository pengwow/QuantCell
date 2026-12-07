"""A 股市场数据模型建表：instrument_specs / cn_a_daily_klines / market_data_datasets。

A 股回测底座（spec: a-share-daily-backtest Task 2）：合约规格注册、AKShare
raw 日线落库（含 venue/source 幂等约束）、行情数据集绑定元数据。
列定义与 collector/db/models.py 的三个新模型严格对齐。

幂等：表已存在则跳过。旧 stock_klines 表不迁移、不绑定（无 venue/source
维度，不能证明来源，不参与新 A 股回测）。

Revision ID: 54
Revises: 53
Create Date: 2026-12-06
"""

import sqlalchemy as sa

from alembic import op

revision = "54"
down_revision = "53"
branch_labels = None
depends_on = None

_TABLES = ("instrument_specs", "cn_a_daily_klines", "market_data_datasets")


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if not inspector.has_table("instrument_specs"):
        op.create_table(
            "instrument_specs",
            sa.Column("instrument_id", sa.String(120), nullable=False),
            sa.Column("venue", sa.String(16), nullable=False),
            sa.Column("raw_symbol", sa.String(32), nullable=False),
            sa.Column("instrument_class", sa.String(16), nullable=False),
            sa.Column("market", sa.String(16), nullable=False),
            sa.Column("currency", sa.String(8), nullable=False),
            sa.Column("multiplier", sa.DECIMAL(30, 8), nullable=False),
            sa.Column("lot_size", sa.Integer(), nullable=False),
            sa.Column("price_tick", sa.DECIMAL(30, 8), nullable=False),
            sa.Column("t_plus_one", sa.Boolean(), nullable=False),
            sa.Column("spec_json", sa.Text(), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("instrument_id", name="pk_instrument_specs"),
            sa.UniqueConstraint("venue", "raw_symbol", "instrument_class", name="unique_instrument_spec"),
        )
        op.create_index("ix_instrument_specs_venue", "instrument_specs", ["venue"])
        op.create_index("ix_instrument_specs_raw_symbol", "instrument_specs", ["raw_symbol"])

    if not inspector.has_table("cn_a_daily_klines"):
        op.create_table(
            "cn_a_daily_klines",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("instrument_id", sa.String(120), nullable=False),
            sa.Column("venue", sa.String(16), nullable=False),
            sa.Column("raw_symbol", sa.String(32), nullable=False),
            sa.Column("source", sa.String(32), nullable=False),
            sa.Column("timestamp", sa.BigInteger(), nullable=False),
            sa.Column("open", sa.DECIMAL(40, 8), nullable=False),
            sa.Column("high", sa.DECIMAL(40, 8), nullable=False),
            sa.Column("low", sa.DECIMAL(40, 8), nullable=False),
            sa.Column("close", sa.DECIMAL(40, 8), nullable=False),
            sa.Column("volume", sa.DECIMAL(40, 8), nullable=False),
            sa.Column("amount", sa.DECIMAL(40, 8), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id", name="pk_cn_a_daily_klines"),
            sa.UniqueConstraint("venue", "raw_symbol", "source", "timestamp", name="unique_cn_a_daily_kline"),
        )
        op.create_index("ix_cn_a_daily_klines_instrument_id", "cn_a_daily_klines", ["instrument_id"])
        op.create_index("ix_cn_a_daily_klines_venue", "cn_a_daily_klines", ["venue"])
        op.create_index("ix_cn_a_daily_klines_raw_symbol", "cn_a_daily_klines", ["raw_symbol"])
        op.create_index("ix_cn_a_daily_klines_source", "cn_a_daily_klines", ["source"])
        op.create_index("ix_cn_a_daily_klines_timestamp", "cn_a_daily_klines", ["timestamp"])

    if not inspector.has_table("market_data_datasets"):
        op.create_table(
            "market_data_datasets",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("instrument_id", sa.String(120), nullable=False),
            sa.Column("venue", sa.String(16), nullable=False),
            sa.Column("raw_symbol", sa.String(32), nullable=False),
            sa.Column("source", sa.String(32), nullable=False),
            sa.Column("data_type", sa.String(16), nullable=False),
            sa.Column("interval", sa.String(8), nullable=False),
            sa.Column("adjust", sa.String(8), nullable=False),
            sa.Column("start_ts", sa.BigInteger(), nullable=True),
            sa.Column("end_ts", sa.BigInteger(), nullable=True),
            sa.Column("provider_version", sa.String(32), nullable=True),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id", name="pk_market_data_datasets"),
            sa.UniqueConstraint(
                "venue",
                "raw_symbol",
                "source",
                "data_type",
                "interval",
                "adjust",
                name="unique_market_data_dataset",
            ),
        )
        op.create_index("ix_market_data_datasets_instrument_id", "market_data_datasets", ["instrument_id"])
        op.create_index("ix_market_data_datasets_raw_symbol", "market_data_datasets", ["raw_symbol"])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    for table in reversed(_TABLES):
        if inspector.has_table(table):
            op.drop_table(table)
