"""Agent 模块数据模型（P2-06）：Agent Token 与工具调用审计表。

存放于独立模块以便加入 collector.db 的模型导入清单（与 universe.models 同模式）。
"""

from sqlalchemy import Column, DateTime, Integer, String, Text, UniqueConstraint, func

from collector.db.database import Base


class AgentToken(Base):
    """代理访问令牌：供外部 Agent（MCP 等调用方）以 token 而非用户 JWT 访问。

    仅存 token 的 sha256 摘要，明文只在签发响应中出现一次。
    expires_at / last_used_at / created_at 均为 UTC naive（与 SQLite func.now() 口径一致）。
    """

    __tablename__ = "agent_tokens"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    # sha256(raw_token) 的十六进制摘要，64 字符
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    # read：仅调用只读工具；write：允许执行有副作用的工具
    scope = Column(String(20), nullable=False, default="read", index=True)
    # NULL 表示永不过期
    expires_at = Column(DateTime, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    use_count = Column(Integer, nullable=False, default=0)
    revoked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())


class AgentToolAudit(Base):
    """Agent 工具调用审计：工具名、参数摘要/脱敏原文、结果状态、调用方身份。

    args_hash 用于等幂比对（sha256(canonical json)），args_redacted 存脱敏后 JSON
    以便问题排查不落明文密钥。
    """

    __tablename__ = "agent_tool_audit"

    id = Column(Integer, primary_key=True, index=True)
    tool = Column(String(100), nullable=False, index=True)
    args_hash = Column(String(64), nullable=True)
    args_redacted = Column(Text, nullable=True)
    result_status = Column(String(20), nullable=False, default="success", index=True)
    # 调用方：JWT 用户 sub 或 agent_token 名称
    user = Column(String(100), nullable=True)
    # 令牌来源标识："jwt" 或 "#<token_id>"
    token = Column(String(50), nullable=True)
    duration_ms = Column(Integer, nullable=True)
    # ---- 统一工具接入审计扩展（spec: unify-agent-tool-integration Task 1）----
    # 调用时工具的 Semver 版本：动态工具升级/回滚后可追溯是哪个版本出的错
    version = Column(String(20), nullable=True)
    # 触发工具的 worker 上下文（当前 registry 拿不到则为 NULL，worker 级审批/指标用）
    worker_id = Column(Integer, nullable=True)
    # agent 会话标识（同上，取不到留空）
    session_id = Column(String(64), nullable=True)
    # 结构化错误码（invalid_params/blocked_approval/blocked_scope/not_found/
    # business/internal 等），成功为 NULL；指标端点按此聚合失败原因
    error_code = Column(String(32), nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())


class AgentToolRecord(Base):
    """动态工具注册表（spec: unify-agent-tool-integration Task 6）。

    一行 = 一个工具的一个版本（name+version 唯一）。manifest_json 是当前生效的
    manifest 序列化；activated_snapshot 保存最近一次成功激活时的 manifest 快照，
    rollback 即"把快照写回 manifest_json 并置 active"，用于丢弃未激活的草稿改动。
    status 生命周期：draft → active ⇄ disabled → deprecated → archived（draft 可直接
    archived），状态机由 agent.toolkit.service.ToolRegistryService 校验。
    """

    __tablename__ = "agent_tools"
    __table_args__ = (UniqueConstraint("name", "version", name="uq_agent_tools_name_version"),)

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False, index=True)
    version = Column(String(20), nullable=False)
    # ToolManifest.model_dump_json()；列存 TEXT 规避 SQLite JSON 扩展依赖
    manifest_json = Column(Text, nullable=False)
    status = Column(String(20), nullable=False, default="draft", index=True)
    # 允许覆盖同名内置工具（激活门禁字段，与 manifest.override 同步）
    override = Column(Integer, nullable=False, default=0)
    # 最近一次激活成功的 manifest 快照（JSON），未激活过为 NULL
    activated_snapshot = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())
    # 创建人（JWT sub / token 名），CLI 或系统内置为 NULL
    created_by = Column(String(100), nullable=True)
