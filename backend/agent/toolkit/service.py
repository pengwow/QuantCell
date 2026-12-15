"""动态工具注册服务（spec: unify-agent-tool-integration Task 6）。

分层：routes 只做参数透传，本模块承载全部业务规则——
- CRUD（agent_tools 表，一行 = 一个工具的一个版本）；
- 生命周期状态机（draft/active/disabled/deprecated/archived）与激活门禁
  （内置同名冲突需 override、同 name 同 MAJOR 不允许双 active）；
- 激活快照与回滚（activated_snapshot）；
- manifest → Tool 适配器实例化（function/cli/http）与 create_registry 合并入口。

错误统一抛 ToolRegistryError（带 HTTP 语义状态码），由路由层转 HTTPException。
"""

import importlib
import json
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from utils.logger import LogType, get_logger

from ..core.audit import record_tool_call
from ..models import AgentToolRecord
from ..tools.base import Tool
from ..tools.cli_adapter import CLIFunctionTool
from .http_tool import HTTPTool
from .manifest import ToolManifest, parse_major

logger = get_logger(__name__, LogType.APPLICATION)

# 生命周期状态机合法流转表（spec: 工具生命周期与版本管理）。
# 不在此表内的流转一律 4xx 拒绝；archived 是终态。
ALLOWED_TRANSITIONS: set[tuple[str, str]] = {
    ("draft", "active"),
    ("draft", "archived"),
    ("active", "disabled"),
    ("active", "deprecated"),
    ("disabled", "active"),
    ("deprecated", "archived"),
}

# adapter=function 的模块白名单前缀：动态 manifest 可经 REST 写入，若允许 import
# 任意模块等于远程代码执行入口，因此只放行既有业务服务层模块。
# 命中规则：module == 前缀，或 module 以 "前缀." 开头（子模块一并放行）。
FUNCTION_MODULE_WHITELIST: tuple[str, ...] = (
    "backtest.service",
    "factor",
    "strategy.service",
    "collector",
    "quality",
)

# 允许编辑 manifest 的状态：active 记录改动必须先下线，防止运行中语义漂移
_EDITABLE_STATUSES = ("draft", "disabled")


class ToolRegistryError(Exception):
    """业务规则违例，status_code 供路由层映射 HTTPException。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _iso_utc(v: datetime | None) -> str | None:
    """库存 UTC naive（SQLite func.now()）→ 带 Z 的 ISO8601 串（与审计查询同口径）。"""
    if v is None:
        return None
    return v.isoformat() + ("" if v.tzinfo else "Z")


def _module_in_whitelist(module: str) -> bool:
    return any(module == p or module.startswith(p + ".") for p in FUNCTION_MODULE_WHITELIST)


def record_to_dict(record: AgentToolRecord, *, include_manifest: bool = False) -> dict[str, Any]:
    """ORM → API dict。manifest_json 解析失败不阻断列表（adapter 给 None 并保留原文）。"""
    try:
        manifest = json.loads(record.manifest_json)
    except (TypeError, ValueError):
        logger.warning(f"[tool_registry] 记录 {record.id} manifest_json 解析失败")
        manifest = {}
    item = {
        "id": record.id,
        "name": record.name,
        "version": record.version,
        "status": record.status,
        "override": bool(record.override),
        "adapter": manifest.get("adapter"),
        "category": manifest.get("category", "general"),
        "risk_level": manifest.get("risk_level", "read"),
        "long_running": manifest.get("long_running", False),
        "timeout_s": manifest.get("timeout_s", 60),
        "description": manifest.get("description", ""),
        "has_snapshot": record.activated_snapshot is not None,
        "created_at": _iso_utc(record.created_at),
        "updated_at": _iso_utc(record.updated_at),
        "created_by": record.created_by,
    }
    if include_manifest:
        item["manifest"] = manifest
    return item


def manifest_to_tool(manifest: ToolManifest) -> Tool | None:
    """manifest → 可执行 Tool 实例；任何失败 warning 后返回 None（不阻断 registry）。"""
    try:
        if manifest.adapter == "http":
            return HTTPTool(manifest)

        module_path = manifest.entry["module"]
        # function 适配器先查白名单再 import：非白名单模块根本不应被加载
        if manifest.adapter == "function" and not _module_in_whitelist(module_path):
            logger.warning(f"[manifest_to_tool] {manifest.name} function 模块 {module_path!r} 不在白名单，跳过注册")
            return None

        module = importlib.import_module(module_path)
        func = getattr(module, manifest.entry["func"])
        if not callable(func):
            logger.warning(f"[manifest_to_tool] {manifest.name} entry {module_path}:{manifest.entry['func']} 不可调用")
            return None

        # cli 与 function 共用进程内函数包装器：schema 已由 manifest 显式给出，
        # 不再从签名反射（manifest 是动态工具的唯一事实源）
        tool = CLIFunctionTool(
            func,
            name=manifest.name,
            description=manifest.description,
            risk_level=manifest.risk_level,
            category=manifest.category,
            params_schema=manifest.parameters,
        )
        tool.version = manifest.version
        tool.timeout_s = manifest.timeout_s
        tool.long_running = manifest.long_running
        return tool
    except Exception as exc:
        logger.warning(f"[manifest_to_tool] {manifest.name} 实例化失败: {type(exc).__name__}: {exc}")
        return None


def load_active_dynamic_tools() -> list[Tool]:
    """读 agent_tools 表 status=active 记录并实例化。

    DB 不可用（CLI/单测无 bind、表未迁移）时静默返回空列表——create_registry
    必须在任何环境下可构建。
    """
    try:
        # 函数内 import：与 core/audit 同口径，运行期读模块属性以兼容测试替换 SessionLocal
        from collector.db.database import SessionLocal

        if SessionLocal is None or SessionLocal.kw.get("bind") is None:
            return []
        with SessionLocal() as db:
            rows = db.scalars(select(AgentToolRecord).where(AgentToolRecord.status == "active")).all()
    except Exception as exc:
        logger.debug(f"[load_active_dynamic_tools] 数据库不可用，跳过动态工具: {type(exc).__name__}: {exc}")
        return []

    tools: list[Tool] = []
    for row in rows:
        try:
            manifest = ToolManifest(**json.loads(row.manifest_json))
        except Exception as exc:
            logger.warning(f"[load_active_dynamic_tools] 记录 {row.id} manifest 非法，跳过: {exc}")
            continue
        tool = manifest_to_tool(manifest)
        if tool is not None:
            tools.append(tool)
    return tools


def refresh_agent_dynamic_tools() -> None:
    """把 DB active 工具同步进已缓存的 Agent 单例注册表（激活/下线后即时生效）。

    重建整个 registry 再换入而非增量 diff：内置工具装配是纯构造，代价可接受，
    且天然处理同名覆盖与移除。Agent 尚未创建（CLI/单测）时为空操作。
    """
    # 函数内 import：agent.tools 包在 create_registry 内反向惰性引用本模块，
    # 且 factory 属运行期依赖，顶层 import 会形成循环
    from agent.tools import create_registry

    try:
        from agent.core import factory

        agent = getattr(factory, "_agent_instance", None)
        if agent is None:
            return
        fresh = create_registry(agent.workspace)
        agent.tools._tools = fresh._tools
        agent.tools.allow_dangerous = fresh.allow_dangerous
    except Exception as exc:
        logger.warning(f"[refresh_agent_dynamic_tools] Agent 注册表刷新失败: {type(exc).__name__}: {exc}")


class ToolRegistryService:
    """agent_tools 表的业务入口（CRUD + 状态机 + 快照回滚）。"""

    def __init__(self, db: Session):
        self._db = db

    # ---------------- CRUD ----------------

    def create(self, manifest: ToolManifest, created_by: str | None = None) -> AgentToolRecord:
        """新建记录恒为 draft：激活必须走状态机（含门禁校验），防止绕过校验直接上线。"""
        self._ensure_unique(manifest.name, manifest.version)
        record = AgentToolRecord(
            name=manifest.name,
            version=manifest.version,
            manifest_json=manifest.model_dump_json(),
            status="draft",
            override=int(manifest.override),
            created_by=created_by,
        )
        self._db.add(record)
        self._db.commit()
        self._db.refresh(record)
        return record

    def update(self, record_id: int, manifest: ToolManifest) -> AgentToolRecord:
        record = self.get(record_id)
        if record.status not in _EDITABLE_STATUSES:
            raise ToolRegistryError(f"当前状态 {record.status!r} 不允许编辑，需先置为 draft/disabled", 409)
        self._ensure_unique(manifest.name, manifest.version, exclude_id=record_id)
        record.name = manifest.name
        record.version = manifest.version
        record.override = int(manifest.override)
        record.manifest_json = manifest.model_dump_json()
        self._db.commit()
        self._db.refresh(record)
        return record

    def get(self, record_id: int) -> AgentToolRecord:
        record = self._db.get(AgentToolRecord, record_id)
        if record is None:
            raise ToolRegistryError(f"工具记录 {record_id} 不存在", 404)
        return record

    def list(self) -> list[AgentToolRecord]:
        return list(self._db.scalars(select(AgentToolRecord).order_by(AgentToolRecord.id)).all())

    def delete(self, record_id: int) -> None:
        record = self.get(record_id)
        if record.status == "active":
            raise ToolRegistryError("active 工具不能直接删除，请先 disabled/deprecated 下线", 409)
        self._db.delete(record)
        self._db.commit()

    # ---------------- 状态机 ----------------

    def transition(self, record_id: int, target: str) -> AgentToolRecord:
        record = self.get(record_id)
        if (record.status, target) not in ALLOWED_TRANSITIONS:
            raise ToolRegistryError(f"非法状态流转: {record.status} → {target}", 400)

        manifest = self._manifest_of(record)
        if target == "active":
            self._validate_activation(manifest, exclude_id=record.id)
            record.activated_snapshot = record.manifest_json
            if manifest.risk_level == "dangerous":
                # dangerous 上线属高危管理动作，无论 AI_WRITE 是否开启都落审计
                record_tool_call(
                    "tool_registry_admin",
                    {"action": "activate", "record_id": record.id, "name": manifest.name, "version": manifest.version},
                    "success",
                    version=manifest.version,
                )

        record.status = target
        self._db.commit()
        self._db.refresh(record)
        return record

    def rollback(self, record_id: int) -> AgentToolRecord:
        """把上一激活快照写回 manifest_json 并置 active（丢弃未激活的草稿改动）。"""
        record = self.get(record_id)
        if not record.activated_snapshot:
            raise ToolRegistryError(f"工具记录 {record_id} 没有激活快照，无法回滚", 400)
        manifest = self._manifest_of_json(record.activated_snapshot)
        self._validate_activation(manifest, exclude_id=record.id)

        record.manifest_json = record.activated_snapshot
        record.name = manifest.name
        record.version = manifest.version
        record.override = int(manifest.override)
        record.status = "active"
        self._db.commit()
        self._db.refresh(record)
        return record

    # ---------------- 校验 ----------------

    def _manifest_of(self, record: AgentToolRecord) -> ToolManifest:
        return self._manifest_of_json(record.manifest_json)

    @staticmethod
    def _manifest_of_json(raw: str) -> ToolManifest:
        try:
            return ToolManifest(**json.loads(raw))
        except Exception as exc:
            raise ToolRegistryError(f"manifest 解析失败: {exc}", 400) from exc

    def _ensure_unique(self, name: str, version: str, exclude_id: int | None = None) -> None:
        stmt = select(AgentToolRecord).where(AgentToolRecord.name == name, AgentToolRecord.version == version)
        if exclude_id is not None:
            stmt = stmt.where(AgentToolRecord.id != exclude_id)
        if self._db.scalars(stmt).first() is not None:
            raise ToolRegistryError(f"工具 {name} 版本 {version} 已存在（name+version 唯一）", 409)

    def _validate_activation(self, manifest: ToolManifest, exclude_id: int) -> None:
        """激活门禁：内置同名需 override；同 name 其他 active 版本仅 MAJOR 不同可并存。"""
        # 函数内 import：toolkit 与 agent.tools 互相引用（tools 合并动态工具需本模块），
        # 顶层 import 会形成循环
        from ..tools import create_registry

        try:
            builtin_names = set(create_registry(include_dynamic=False).tool_names)
        except Exception as exc:
            # 内置清单拿不到时按"无冲突"放行并告警：激活校验不应被 registry 构建故障阻断，
            # 同名遮蔽风险由 manifest.override 声明兜底
            logger.warning(f"[_validate_activation] 内置工具清单获取失败，跳过同名冲突校验: {exc}")
            builtin_names = set()
        if manifest.name in builtin_names and not manifest.override:
            raise ToolRegistryError(f"工具名 {manifest.name!r} 与内置工具冲突，需显式声明 override=true 才能激活", 409)

        others = self._db.scalars(
            select(AgentToolRecord).where(
                AgentToolRecord.name == manifest.name,
                AgentToolRecord.status == "active",
                AgentToolRecord.id != exclude_id,
            )
        ).all()
        major = parse_major(manifest.version)
        for other in others:
            if parse_major(other.version) == major:
                raise ToolRegistryError(
                    f"工具 {manifest.name} 已有 active 版本 {other.version}（同 MAJOR 不允许双活，"
                    "破坏性变更请升 MAJOR 后并存）",
                    409,
                )
