"""notifications 表加 display JSON 列（语言中立渲染载荷）

UP：加 display nullable 列；存量行保持 NULL（前端回退原文 title/content）。
DOWN：drop display 列。
"""

import sqlalchemy as sa

from alembic import op

revision = "50"
down_revision = "49"
branch_labels = None
depends_on = None

_TABLE = "notifications"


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
    _add_column_if_missing(conn, _TABLE, sa.Column("display", sa.JSON(), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    cols = [c["name"] for c in sa.inspect(conn).get_columns(_TABLE)]
    if "display" in cols:
        if conn.dialect.name == "sqlite":
            with op.batch_alter_table(_TABLE) as batch_op:
                batch_op.drop_column("display")
        else:
            op.drop_column(_TABLE, "display")
