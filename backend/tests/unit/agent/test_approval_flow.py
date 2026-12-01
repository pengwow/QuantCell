"""dangerous 工具人工确认回路单测（spec: unify-agent-tool-integration Task 7）。

覆盖：审批通过后执行一次且 token 不复用（第二次调用需新审批）、拒绝回注提示、
超时回注提示、信任模式直接执行、worker 白名单免审批、无 emitter 退回拦截文案、
审批事件推送、REST 列表/确认端点、审计 worker_id/session_id 填充。

沿用 conftest 的 in-memory 库夹具；审批队列是进程内单例，用例间必须清空。
"""

import asyncio
import json
from typing import Any

import pytest
from fastapi import HTTPException

from agent.api.routes import ApprovalActionRequest, list_pending_approvals, resolve_pending_approval
from agent.core.approval import ApprovalError, approval_manager
from agent.core.audit import agent_caller, agent_exec_ctx
from agent.core.events import StreamEvent, stream_emitter
from agent.models import AgentToolAudit
from agent.tools.base import Tool
from agent.tools.registry import ToolRegistry


class _FakeTool(Tool):
    """可控假工具：risk_level / 返回内容由构造参数决定。"""

    def __init__(self, name: str, *, risk: str = "read", returns: str = "ok"):
        self._name = name
        self.risk_level = risk
        self._returns = returns

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return f"fake tool {self._name}"

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}

    async def execute(self, **kwargs: Any) -> str:
        return self._returns


class _Emitter:
    """捕获 StreamEvent 的假发射器（模拟 SSE 通道）。"""

    def __init__(self):
        self.events: list[StreamEvent] = []

    async def __call__(self, event: StreamEvent) -> None:
        self.events.append(event)


@pytest.fixture(autouse=True)
def _isolate(agent_session_factory):
    """全部用例挂 in-memory 审计库 + 复位三个 contextvar 与审批单例。"""
    yield
    agent_caller.set(None)
    agent_exec_ctx.set(None)
    stream_emitter.set(None)
    approval_manager.clear()


def _last_audit(factory, tool: str) -> AgentToolAudit:
    with factory() as db:
        row = db.query(AgentToolAudit).filter(AgentToolAudit.tool == tool).order_by(AgentToolAudit.id.desc()).first()
    assert row is not None, f"工具 {tool} 未落审计"
    return row


async def _wait_pending(tool_name: str, timeout: float = 2.0) -> dict:
    """轮询等待 registry 任务产生指定工具的 pending 审批（execute 在后台 task 中挂起）。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        items = [i for i in approval_manager.list_pending() if i["tool_name"] == tool_name]
        if items:
            return items[0]
        await asyncio.sleep(0.01)
    raise AssertionError(f"未产生 {tool_name} 的 pending 审批")


class TestApprovalFlow:
    async def test_approve_executes_once_and_token_not_reusable(self, agent_session_factory):
        """确认 → 执行一次；第二次调用产生新审批，旧 token 已消费不可复用。"""
        emitter = _Emitter()
        stream_emitter.set(emitter)
        registry = ToolRegistry(approval_timeout=5)
        registry.register(_FakeTool("ap_exec", risk="dangerous", returns="done"))

        task = asyncio.create_task(registry.execute("ap_exec", {"q": "x"}))
        req = await _wait_pending("ap_exec")
        # 事件负载带齐前端审批卡所需字段
        required = emitter.events[0]
        assert required.event_type == "approval_required"
        assert required.data["approval_id"] == req["approval_id"]
        assert required.data["tool_name"] == "ap_exec"
        assert "q" in required.data["params_summary"]

        approval_manager.resolve(req["approval_id"], True)
        assert await task == "done"
        assert emitter.events[1].event_type == "approval_resolved"
        assert emitter.events[1].data["status"] == "approved"
        # 一次性消费后 token 失效
        assert approval_manager.consume(req["approval_id"]) is False

        # 第二次调用：必须重新审批（新 approval_id），旧审批不复用
        task2 = asyncio.create_task(registry.execute("ap_exec", {"q": "y"}))
        req2 = await _wait_pending("ap_exec")
        assert req2["approval_id"] != req["approval_id"]
        approval_manager.resolve(req2["approval_id"], True)
        assert await task2 == "done"

        with agent_session_factory() as db:
            rows = db.query(AgentToolAudit).filter(AgentToolAudit.tool == "ap_exec").order_by(AgentToolAudit.id).all()
        assert [r.result_status for r in rows] == ["approved_executed", "approved_executed"]

    async def test_reject_returns_hint(self, agent_session_factory):
        """拒绝 → 错误[blocked_approval] 回注「用户拒绝了该操作」，审计 approval_rejected。"""
        emitter = _Emitter()
        stream_emitter.set(emitter)
        registry = ToolRegistry(approval_timeout=5)
        registry.register(_FakeTool("ap_rej", risk="dangerous"))

        task = asyncio.create_task(registry.execute("ap_rej", {"q": "rm -rf"}))
        req = await _wait_pending("ap_rej")
        approval_manager.resolve(req["approval_id"], False)
        result = await task
        assert result.startswith("错误[blocked_approval]:")
        assert "用户拒绝了该操作" in result
        assert "分析上述错误" in result
        assert emitter.events[1].data["status"] == "rejected"

        row = _last_audit(agent_session_factory, "ap_rej")
        assert row.result_status == "approval_rejected"
        assert row.error_code == "blocked_approval"

    async def test_timeout_returns_error(self, agent_session_factory):
        """无人确认 → 短超时后返回 错误[timeout]，会话可继续，审计 approval_timeout。"""
        stream_emitter.set(_Emitter())
        registry = ToolRegistry(approval_timeout=0.1)
        registry.register(_FakeTool("ap_to", risk="dangerous"))
        result = await registry.execute("ap_to", {"q": "x"})
        assert result.startswith("错误[timeout]:")
        assert "超时" in result

        row = _last_audit(agent_session_factory, "ap_to")
        assert row.result_status == "approval_timeout"
        assert row.error_code == "timeout"
        # 超时后队列内该记录已终态，不再出现在 pending 列表
        assert approval_manager.list_pending() == []

    async def test_trust_mode_executes_directly(self, agent_session_factory):
        """信任模式（env 开关落到 registry）：直接执行，不产生审批。"""
        stream_emitter.set(_Emitter())
        registry = ToolRegistry(allow_dangerous=True)
        registry.register(_FakeTool("ap_trust", risk="dangerous", returns="ran"))
        assert await registry.execute("ap_trust", {"q": "x"}) == "ran"
        assert approval_manager.list_pending() == []
        row = _last_audit(agent_session_factory, "ap_trust")
        assert row.result_status == "success"

    async def test_worker_whitelist_skips_approval(self, agent_session_factory):
        """worker config.allowed_dangerous_tools 命中 → 免审批直接执行，审计带 worker/session。"""
        from worker.models import Worker

        with agent_session_factory() as db:
            w = Worker(name="ap-whitelist-w", config=json.dumps({"allowed_dangerous_tools": ["ap_wl"]}))
            db.add(w)
            db.commit()
            wid = w.id

        agent_exec_ctx.set((wid, "sess-wl"))
        stream_emitter.set(_Emitter())
        registry = ToolRegistry(approval_timeout=5)
        registry.register(_FakeTool("ap_wl", risk="dangerous", returns="executed"))
        assert await registry.execute("ap_wl", {"q": "x"}) == "executed"
        assert approval_manager.list_pending() == []

        row = _last_audit(agent_session_factory, "ap_wl")
        assert row.result_status == "success"
        assert row.worker_id == wid
        assert row.session_id == "sess-wl"

    async def test_no_emitter_falls_back_to_blocked(self, agent_session_factory):
        """无事件通道（CLI/单测）：退回原拦截文案，不挂死、不产生 pending 审批。"""
        registry = ToolRegistry(approval_timeout=5)
        registry.register(_FakeTool("ap_nostream", risk="dangerous"))
        result = await registry.execute("ap_nostream", {"q": "x"})
        assert result.startswith("错误[blocked_approval]:")
        assert "人工确认" in result
        assert approval_manager.list_pending() == []
        row = _last_audit(agent_session_factory, "ap_nostream")
        assert row.result_status == "blocked_approval"

    async def test_read_scope_token_never_triggers_approval(self, agent_session_factory):
        """只读令牌命中 dangerous：直接 blocked_scope，不消耗人工确认。"""
        stream_emitter.set(_Emitter())
        agent_caller.set(("bot", "#1", "read"))
        registry = ToolRegistry(approval_timeout=5)
        registry.register(_FakeTool("ap_scope", risk="dangerous"))
        result = await registry.execute("ap_scope", {"q": "x"})
        assert result.startswith("错误[blocked_scope]:")
        assert approval_manager.list_pending() == []


class TestApprovalManager:
    def test_consume_is_one_shot(self):
        req = approval_manager.create_approval("tok_tool", {"a": 1})
        approval_manager.resolve(req.approval_id, True)
        assert req.token  # confirm 生成一次性 token
        assert approval_manager.consume(req.approval_id) is True
        assert approval_manager.consume(req.approval_id) is False
        approval_manager.clear()

    def test_resolve_unknown_or_twice_raises(self):
        with pytest.raises(ApprovalError) as ei:
            approval_manager.resolve("no-such-id", True)
        assert ei.value.status_code == 404
        req = approval_manager.create_approval("twice_tool", {})
        approval_manager.resolve(req.approval_id, True)
        with pytest.raises(ApprovalError) as ei:
            approval_manager.resolve(req.approval_id, False)
        assert ei.value.status_code == 409
        approval_manager.clear()


class TestApprovalREST:
    async def test_list_and_resolve_endpoints(self):
        approval_manager.create_approval("rest_tool", {"cmd": "ls"}, session_id="s1")
        approval_manager.create_approval("rest_tool", {"cmd": "pwd"}, session_id="s2")

        resp = await list_pending_approvals(session_id="s1")
        assert resp["success"] is True
        assert len(resp["items"]) == 1
        aid = resp["items"][0]["approval_id"]

        result = await resolve_pending_approval(aid, ApprovalActionRequest(action="confirm"))
        assert result["status"] == "approved"
        assert result["token"]

        # 已处理 → 409；不存在 → 404
        with pytest.raises(HTTPException) as ei:
            await resolve_pending_approval(aid, ApprovalActionRequest(action="reject"))
        assert ei.value.status_code == 409
        with pytest.raises(HTTPException) as ei:
            await resolve_pending_approval("missing-id", ApprovalActionRequest(action="confirm"))
        assert ei.value.status_code == 404

        # s2 的审批不受影响
        assert len((await list_pending_approvals(session_id=None))["items"]) == 1
