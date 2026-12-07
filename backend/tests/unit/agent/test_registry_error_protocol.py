"""统一工具接入 Task 1 单测：Tool 元数据字段、registry 错误码协议、审计新列。

错误协议：失败统一 `错误[<code>]: <message>`；所有失败路径落审计并携带 error_code。
沿用 conftest 的 in-memory 库夹具，审计行按唯一工具名过滤（session 级库跨用例累积）。
"""

import asyncio
from typing import Any

import pytest

from agent.core.audit import agent_caller, record_tool_call
from agent.models import AgentToolAudit
from agent.tools.base import Tool
from agent.tools.registry import ToolRegistry


class _FakeTool(Tool):
    """可控假工具：risk_level / 返回内容 / 是否抛异常由构造参数决定。"""

    def __init__(self, name: str, *, risk: str = "read", returns: str = "ok", raises: Exception | None = None):
        self._name = name
        self.risk_level = risk
        self._returns = returns
        self._raises = raises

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
        if self._raises:
            raise self._raises
        return self._returns


def _last_audit(factory, tool: str) -> AgentToolAudit:
    with factory() as db:
        row = db.query(AgentToolAudit).filter(AgentToolAudit.tool == tool).order_by(AgentToolAudit.id.desc()).first()
    assert row is not None, f"工具 {tool} 未落审计"
    return row


@pytest.fixture(autouse=True)
def _reset_caller():
    """agent_caller 是 contextvar，用例间必须复位，避免 scope 断言互相污染。"""
    yield
    agent_caller.set(None)


class TestToolMetadata:
    def test_default_metadata_fields(self):
        tool = _FakeTool("meta_probe")
        assert tool.version == "1.0.0"
        assert tool.category == "general"
        assert tool.timeout_s == 60
        assert tool.idempotent is True
        assert tool.long_running is False

    def test_to_schema_unchanged_by_new_fields(self):
        """新字段不得进入 LLM schema：OpenAI function 结构保持原样。"""
        schema = _FakeTool("meta_probe").to_schema()
        assert set(schema) == {"type", "function"}
        assert schema["type"] == "function"
        assert set(schema["function"]) == {"name", "description", "parameters"}


class TestRegistryErrorCodes:
    def test_not_found(self, agent_session_factory):
        registry = ToolRegistry()
        result = asyncio.run(registry.execute("no_such_tool_xyz", {}))
        assert result.startswith("错误[not_found]:")
        row = _last_audit(agent_session_factory, "no_such_tool_xyz")
        assert row.result_status == "error"
        assert row.error_code == "not_found"

    def test_invalid_params(self, agent_session_factory):
        registry = ToolRegistry()
        registry.register(_FakeTool("ep_invalid", risk="read"))
        result = asyncio.run(registry.execute("ep_invalid", {}))  # 缺 required 参数 q
        assert result.startswith("错误[invalid_params]:")
        row = _last_audit(agent_session_factory, "ep_invalid")
        assert row.result_status == "invalid_params"
        assert row.error_code == "invalid_params"
        # version 由 registry 从工具对象带入审计
        assert row.version == "1.0.0"

    def test_blocked_approval(self, agent_session_factory):
        registry = ToolRegistry(allow_dangerous=False)
        registry.register(_FakeTool("ep_danger", risk="dangerous"))
        result = asyncio.run(registry.execute("ep_danger", {"q": "x"}))
        assert result.startswith("错误[blocked_approval]:")
        assert "人工确认" in result
        row = _last_audit(agent_session_factory, "ep_danger")
        assert row.result_status == "blocked_approval"
        assert row.error_code == "blocked_approval"

    def test_blocked_scope(self, agent_session_factory):
        registry = ToolRegistry(allow_dangerous=True)
        registry.register(_FakeTool("ep_scope", risk="write"))
        agent_caller.set(("bot", "#1", "read"))
        result = asyncio.run(registry.execute("ep_scope", {"q": "x"}))
        assert result.startswith("错误[blocked_scope]:")
        row = _last_audit(agent_session_factory, "ep_scope")
        assert row.result_status == "blocked_scope"
        assert row.error_code == "blocked_scope"

    def test_business_error_from_tool_result(self, agent_session_factory):
        """工具返回错误串（旧 `错误:` 前缀）→ 审计记 error/business，仍追加 _HINT。"""
        registry = ToolRegistry()
        registry.register(_FakeTool("ep_biz", returns="错误: 上游数据缺失"))
        result = asyncio.run(registry.execute("ep_biz", {"q": "x"}))
        assert result.startswith("错误: 上游数据缺失")
        assert "分析上述错误" in result
        row = _last_audit(agent_session_factory, "ep_biz")
        assert row.result_status == "error"
        assert row.error_code == "business"

    def test_internal_error_on_exception(self, agent_session_factory):
        registry = ToolRegistry()
        registry.register(_FakeTool("ep_boom", raises=RuntimeError("boom")))
        result = asyncio.run(registry.execute("ep_boom", {"q": "x"}))
        assert result.startswith("错误[internal]:")
        assert "boom" in result
        row = _last_audit(agent_session_factory, "ep_boom")
        assert row.result_status == "error"
        assert row.error_code == "internal"

    def test_success_has_no_error_code(self, agent_session_factory):
        registry = ToolRegistry()
        registry.register(_FakeTool("ep_ok", returns="fine"))
        result = asyncio.run(registry.execute("ep_ok", {"q": "x"}))
        assert result == "fine"
        row = _last_audit(agent_session_factory, "ep_ok")
        assert row.result_status == "success"
        assert row.error_code is None


class TestAuditNewColumns:
    def test_record_tool_call_persists_new_columns(self, agent_session_factory):
        record_tool_call(
            "ep_direct",
            {"a": 1},
            "error",
            duration_ms=5,
            version="2.1.0",
            error_code="dependency",
            worker_id=42,
            session_id="sess-abc",
        )
        row = _last_audit(agent_session_factory, "ep_direct")
        assert row.version == "2.1.0"
        assert row.worker_id == 42
        assert row.session_id == "sess-abc"
        assert row.error_code == "dependency"

    def test_backward_compatible_positional_call(self, agent_session_factory):
        """旧调用形态（4 个位置参数）不受签名扩展影响，新列留空。"""
        record_tool_call("ep_legacy", {"a": 1}, "success", 7)
        row = _last_audit(agent_session_factory, "ep_legacy")
        assert row.result_status == "success"
        assert row.duration_ms == 7
        assert (row.version, row.worker_id, row.session_id, row.error_code) == (None, None, None, None)
