"""agent_tool_audit 加 version / worker_id / session_id / error_code 列。

统一工具接入（spec: unify-agent-tool-integration Task 1）：审计需要记录工具
版本与结构化错误码，worker/session 维度供后续审批回路与指标聚合使用。
全部 nullable，存量行保持 NULL（旧审计没有这些维度，不回填）。

幂等：列已存在则跳过（新库 create_all 已按新 schema 建齐，本迁移空跑）。
本迁移 down 指向 50。

Revision ID: 51
Revises: 50
Create Date: 2026-12-04
"""

import sqlalchemy as sa

from alembic import op

revision = "51"
down_revision = "50"
branch_labels = None
depends_on = None

_TABLE = "agent_tool_audit"

_NEW_COLUMNS = (
    sa.Column("version", sa.String(20), nullable=True),
    sa.Column("worker_id", sa.Integer(), nullable=True),
    sa.Column("session_id", sa.String(64), nullable=True),
    sa.Column("error_code", sa.String(32), nullable=True),
)


def _add_column_if_missing(conn, table: str, column: sa.Column) -> None:
    """幂等加列：sqlite 无法 add_column（带 server 约束时）走 batch_alter_table"""
    cols = sa.inspect(conn).get_columns(table)
    if any(c["name"] == column.name for c in cols):
        return
    if conn.dialect.name == "sqlite":
        with op.batch_alter_table(table) as batch_op:
            batch_op.add_column(column)
    else:
        op.add_column(table, column)


def upgrade() -> None:
    conn = op.get_bind()
    # 极端场景：库未跑到 36（表不存在）时跳过，由 36/51 各自通道补齐
    if not sa.inspect(conn).has_table(_TABLE):
        return
    for col in _NEW_COLUMNS:
        _add_column_if_missing(conn, _TABLE, col)


def downgrade() -> None:
    conn = op.get_bind()
    if not sa.inspect(conn).has_table(_TABLE):
        return
    cols = [c["name"] for c in sa.inspect(conn).get_columns(_TABLE)]
    for col in reversed(_NEW_COLUMNS):
        if col.name not in cols:
            continue
        if conn.dialect.name == "sqlite":
            with op.batch_alter_table(_TABLE) as batch_op:
                batch_op.drop_column(col.name)
        else:
            op.drop_column(_TABLE, col.name)
