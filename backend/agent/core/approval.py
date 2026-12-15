"""dangerous 工具人工确认回路（spec: unify-agent-tool-integration Task 7）。

ApprovalManager 是进程内 pending 审批队列（单事件循环，无持久化）：
- create_approval：registry 命中 dangerous 拦截时登记 pending 记录并返回；
- resolve：REST 确认端点调用，置 approved/rejected（approve 时生成一次性 token）并唤醒等待方；
- wait：registry.execute 挂起等待终态（approved/rejected/timeout），默认 120s 可配置；
- consume：执行前消费 token，一次审批只放行一次执行（第二次调用需新审批）。

ponytail: 状态仅存进程内存，服务重启即丢 pending 审批（等待方随请求取消，
LLM 会收到超时/错误提示）；升级路径 = 落库 + 启动恢复。过期记录采用惰性清理
（create/list 时顺带扫描），不引入后台定时任务。
"""

import asyncio
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from utils.logger import LogType, get_logger

from .audit import redact_secrets

logger = get_logger(__name__, LogType.APPLICATION)

# registry 等待人工确认的默认超时（秒）；QUANTCELL_AGENT_APPROVAL_TIMEOUT 可覆盖
DEFAULT_APPROVAL_TIMEOUT_S = 120.0
# 终态记录的保留时长（秒）：前端可能在确认后立刻轮询 /approvals 展示结果，不即删
_RETENTION_S = 600.0
# 事件/前端展示用的参数摘要截断长度（已脱敏，仍防超长命令刷屏）
_SUMMARY_MAX_CHARS = 300


class ApprovalError(Exception):
    """审批操作违例，status_code 供路由层映射 HTTPException（404 不存在 / 409 已处理）。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class ApprovalRequest:
    """一条 pending 审批记录。status: pending → approved/rejected/timeout。"""

    approval_id: str
    tool_name: str
    params_summary: str
    session_id: str | None
    worker_id: int | None
    created_at: float = field(default_factory=time.time)
    status: str = "pending"
    # resolve(approve=True) 时生成；consume 后即置 None（一次性）
    token: str | None = None
    event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "tool_name": self.tool_name,
            "params_summary": self.params_summary,
            "session_id": self.session_id,
            "worker_id": self.worker_id,
            "created_at": self.created_at,
            "status": self.status,
        }


def _summarize_params(params: Any) -> str:
    """参数摘要：脱敏后序列化并截断，供审批卡展示（不落完整敏感参数）。"""
    try:
        raw = json.dumps(redact_secrets(params), ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        raw = str(params)
    return raw[:_SUMMARY_MAX_CHARS] + ("…" if len(raw) > _SUMMARY_MAX_CHARS else "")


class ApprovalManager:
    """pending 审批队列（进程内单例，见模块底部 approval_manager）。"""

    def __init__(self, retention_s: float = _RETENTION_S):
        self._records: dict[str, ApprovalRequest] = {}
        self._retention_s = retention_s

    def create_approval(
        self,
        tool_name: str,
        params: Any,
        *,
        session_id: str | None = None,
        worker_id: int | None = None,
    ) -> ApprovalRequest:
        """登记一条 pending 审批并返回记录（registry 侧持有 approval_id 等待）。"""
        self._sweep()
        record = ApprovalRequest(
            approval_id=uuid.uuid4().hex,
            tool_name=tool_name,
            params_summary=_summarize_params(params),
            session_id=session_id,
            worker_id=worker_id,
        )
        self._records[record.approval_id] = record
        logger.info(f"[approval] 创建待审批: {record.approval_id} tool={tool_name} session={session_id}")
        return record

    def get(self, approval_id: str) -> ApprovalRequest | None:
        return self._records.get(approval_id)

    def resolve(self, approval_id: str, approve: bool) -> ApprovalRequest:
        """用户确认/拒绝。approve=True 时生成一次性 token；重复处理抛 409。"""
        record = self._records.get(approval_id)
        if record is None:
            raise ApprovalError(f"审批 {approval_id} 不存在或已过期", 404)
        if record.status != "pending":
            raise ApprovalError(f"审批 {approval_id} 已处理（当前状态 {record.status}）", 409)
        record.status = "approved" if approve else "rejected"
        if approve:
            record.token = secrets.token_urlsafe(16)
        record.event.set()
        logger.info(f"[approval] 审批 {approval_id} → {record.status}")
        return record

    async def wait(self, approval_id: str, timeout: float) -> str:
        """等待审批终态。超时且仍 pending 时置 timeout 并返回。

        resolve 与超时置位都发生在同一事件循环线程内（检查-赋值之间无 await），
        不存在竞态；wait 返回后 status 即终态。
        """
        record = self._records.get(approval_id)
        if record is None:
            # 记录已被清理（等待方之外不应发生），按超时处理让调用方走失败分支
            return "timeout"
        try:
            await asyncio.wait_for(record.event.wait(), timeout)
        except TimeoutError:
            if record.status == "pending":
                record.status = "timeout"
        return record.status

    def consume(self, approval_id: str) -> bool:
        """一次性放行校验：仅 approved 且 token 未消费时返回 True，消费后 token 失效。"""
        record = self._records.get(approval_id)
        if record is None or record.status != "approved" or not record.token:
            return False
        record.token = None
        return True

    def list_pending(self, session_id: str | None = None) -> list[dict[str, Any]]:
        """列出 pending 审批（可按会话过滤），created_at 升序（先问先审）。"""
        self._sweep()
        items = [
            r.to_dict()
            for r in sorted(self._records.values(), key=lambda x: x.created_at)
            if r.status == "pending" and (session_id is None or r.session_id == session_id)
        ]
        return items

    def clear(self) -> None:
        """清空队列（进程重启/单测隔离用）。"""
        self._records.clear()

    def _sweep(self) -> None:
        """惰性清理：终态记录超过保留期即删；pending 超过 2× 保留期（等待方早已
        按 wait 超时退出）也删——防止无人消费的记录无限堆积。"""
        now = time.time()
        stale = [
            aid
            for aid, r in self._records.items()
            if (r.status != "pending" and now - r.created_at > self._retention_s)
            or (r.status == "pending" and now - r.created_at > self._retention_s * 2)
        ]
        for aid in stale:
            self._records.pop(aid, None)


# worker dangerous 白名单键：workers.config JSON 内的列表
WORKER_ALLOWED_TOOLS_KEY = "allowed_dangerous_tools"


def worker_allows_dangerous(worker_id: int | None, tool_name: str) -> bool:
    """worker 级免审批白名单判定（spec Task 7.3）。

    白名单存 workers.config JSON 的 allowed_dangerous_tools: list[str]。
    函数内 import：worker 模型链依赖完整 DB 元数据，agent 工具层在 DB 初始化前
    就可能被导入，顶层 import 会把 agent 与 worker 模块硬耦合；DB 不可用、worker
    不存在、配置非法一律返回 False（fail-closed，仍走人工确认）。
    """
    if not worker_id:
        return False
    try:
        # 运行期读模块属性 SessionLocal：与 core/audit 同口径，兼容单测替换
        from collector.db.database import SessionLocal

        if SessionLocal is None or SessionLocal.kw.get("bind") is None:
            return False
        from worker import crud as worker_crud

        with SessionLocal() as db:
            worker = worker_crud.get_worker(db, worker_id)
        if worker is None:
            return False
        allowed = worker.get_config_dict().get(WORKER_ALLOWED_TOOLS_KEY)
        return isinstance(allowed, list) and tool_name in allowed
    except Exception as exc:
        logger.warning(f"[approval] 读取 worker {worker_id} 白名单失败，按空白名单处理: {type(exc).__name__}: {exc}")
        return False


# 进程内单例：registry（挂起等待）与 REST 端点（resolve）共用同一队列。
# 注意 asyncio.Event 不跨事件循环：生产环境 uvicorn 单循环无此问题；
# TestClient 会起独立线程循环，单测中 resolve 与 wait 须在同一循环内并发。
approval_manager = ApprovalManager()
