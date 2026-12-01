"""agent_tools 建表（动态工具 manifest 注册表）。

统一工具接入（spec: unify-agent-tool-integration Task 6）：DB 动态注册工具与
生命周期状态机的存储层。列定义与 agent.models.AgentToolRecord 严格对齐。

幂等：表已存在则跳过（新库 create_all 已建齐，本迁移空跑）。
本迁移 down 指向 51。

Revision ID: 52
Revises: 51
Create Date: 2026-12-04
"""

import sqlalchemy as sa

from alembic import op

revision = "52"
down_revision = "51"
branch_labels = None
depends_on = None

_TABLE = "agent_tools"


def upgrade() -> None:
    conn = op.get_bind()
    if sa.inspect(conn).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("version", sa.String(20), nullable=False),
        sa.Column("manifest_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("override", sa.Integer(), nullable=False),
        sa.Column("activated_snapshot", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(100), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{_TABLE}"),
        sa.UniqueConstraint("name", "version", name=f"uq_{_TABLE}_name_version"),
    )
    # 索引与模型 index=True 对齐（SQLite batch 下 create_index 独立语句即可）
    op.create_index(f"ix_{_TABLE}_name", _TABLE, ["name"])
    op.create_index(f"ix_{_TABLE}_status", _TABLE, ["status"])


def downgrade() -> None:
    conn = op.get_bind()
    if sa.inspect(conn).has_table(_TABLE):
        op.drop_table(_TABLE)
