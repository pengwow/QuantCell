"""工具注册表 - 管理所有可用工具"""

import os
import time
from typing import TYPE_CHECKING, Any

from utils.logger import LogType, get_logger

from ..core.approval import DEFAULT_APPROVAL_TIMEOUT_S, approval_manager, worker_allows_dangerous
from ..core.audit import agent_caller, agent_exec_ctx, record_tool_call
from ..core.events import StreamEvent, stream_emitter

if TYPE_CHECKING:
    from .base import Tool

logger = get_logger(__name__, LogType.APPLICATION)


def _approval_timeout_from_env() -> float:
    """审批等待超时：env QUANTCELL_AGENT_APPROVAL_TIMEOUT（秒），非法/缺省回退 120。"""
    raw = os.environ.get("QUANTCELL_AGENT_APPROVAL_TIMEOUT", "").strip()
    try:
        return float(raw) if raw else DEFAULT_APPROVAL_TIMEOUT_S
    except ValueError:
        logger.warning(f"QUANTCELL_AGENT_APPROVAL_TIMEOUT 非法值 {raw!r}，使用默认 {DEFAULT_APPROVAL_TIMEOUT_S}s")
        return DEFAULT_APPROVAL_TIMEOUT_S


class ToolRegistry:
    """
    工具注册表

    支持动态注册和执行工具
    """

    def __init__(self, allow_dangerous: bool = False, approval_timeout: float | None = None):
        self._tools: dict[str, Tool] = {}
        # 信任模式（P2-06）：True 时 dangerous 工具直接放行，等价于人工确认已由
        # 部署方统一给予；默认 False 走 Task 7 人工确认回路
        self.allow_dangerous = allow_dangerous
        # 人工确认等待超时（秒）：显式入参 > env > 默认 120，单测可注入短超时
        self.approval_timeout = approval_timeout if approval_timeout is not None else _approval_timeout_from_env()

    def register(self, tool: Tool) -> None:
        """注册工具"""
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        """注销工具"""
        self._tools.pop(name, None)

    def get(self, name: str) -> Tool | None:
        """获取工具"""
        return self._tools.get(name)

    def has(self, name: str) -> bool:
        """检查工具是否存在"""
        return name in self._tools

    def get_definitions(self) -> list[dict[str, Any]]:
        """获取所有工具定义（OpenAI 格式）"""
        return [tool.to_schema() for tool in self._tools.values()]

    async def execute(self, name: str, params: dict[str, Any] | str) -> str:
        """执行指定工具。

        失败统一返回 ``错误[<code>]: <message>``（spec: unify-agent-tool-integration），
        code ∈ invalid_params | blocked_approval | blocked_scope | timeout | not_found
        | dependency | business | internal；所有失败路径落审计并携带 error_code。
        timeout 由 dangerous 人工确认超时或后续任务（AsyncJobTool / CLIFunctionTool）触发。
        """
        _HINT = "\n\n[分析上述错误并尝试不同的方法。]"

        tool = self._tools.get(name)
        if not tool:
            # 不存在时无版本可记，version 留空；LLM 幻觉工具名也算失败路径，须落审计
            record_tool_call(name, params, "error", error_code="not_found")
            return f"错误[not_found]: 工具 '{name}' 不存在。可用工具: {', '.join(self.tool_names)}"

        try:
            # 处理参数：如果是字符串则解析为字典
            if isinstance(params, str):
                import json

                try:
                    params = json.loads(params)
                except json.JSONDecodeError:
                    params = {}

            if not isinstance(params, dict):
                params = {}

            # 风险拦截（先于参数校验，保证危险工具无论参数对错都不执行）：
            # 1. 只读 scope 的 Agent Token 不能执行任何有副作用的工具——scope 判定
            #    前置于 dangerous 审批流：只读令牌连触发人工确认的资格都没有；
            # 2. dangerous 放行顺序：信任模式 env → worker 白名单 → 人工确认回路
            #    （spec: unify-agent-tool-integration Task 7）。
            caller = agent_caller.get()
            caller_scope = caller[2] if caller else "full"
            worker_id, session_id = agent_exec_ctx.get() or (None, None)
            if tool.risk_level in ("write", "dangerous") and caller_scope == "read":
                record_tool_call(name, params, "blocked_scope", version=tool.version, error_code="blocked_scope")
                return f"错误[blocked_scope]: 当前令牌为只读权限，不允许执行有副作用的工具 '{name}'。" + _HINT

            # 经人工确认放行（信任模式/白名单命中时保持 False，审计记 success）
            approved = False
            if (
                tool.risk_level == "dangerous"
                and not self.allow_dangerous
                and not worker_allows_dangerous(worker_id, name)
            ):
                emitter = stream_emitter.get()
                if emitter is None:
                    # 无事件通道（CLI / 单测 / 非流式 chat）：审批事件没人收到，
                    # 挂起等待只会让 execute 卡死，退回原拦截文案
                    record_tool_call(
                        name,
                        params,
                        "blocked_approval",
                        version=tool.version,
                        error_code="blocked_approval",
                        worker_id=worker_id,
                        session_id=session_id,
                    )
                    return (
                        f"错误[blocked_approval]: 工具 '{name}' 被标记为危险操作，需要人工确认后才能执行。"
                        "请改用其他方式，或由用户手动完成该操作。" + _HINT
                    )
                record = approval_manager.create_approval(name, params, session_id=session_id, worker_id=worker_id)
                await emitter(
                    StreamEvent(
                        event_type="approval_required",
                        data={
                            "approval_id": record.approval_id,
                            "tool_name": name,
                            "params_summary": record.params_summary,
                            "session_id": session_id,
                            "worker_id": worker_id,
                            "timeout_s": self.approval_timeout,
                        },
                    )
                )
                status = await approval_manager.wait(record.approval_id, self.approval_timeout)
                await emitter(
                    StreamEvent(
                        event_type="approval_resolved",
                        data={"approval_id": record.approval_id, "status": status},
                    )
                )
                # consume 一次性消费 token：即便并发出现两个 approved 等待方，
                # 同一审批也只放行一次执行
                if status == "approved" and approval_manager.consume(record.approval_id):
                    approved = True
                elif status == "rejected":
                    record_tool_call(
                        name,
                        params,
                        "approval_rejected",
                        version=tool.version,
                        error_code="blocked_approval",
                        worker_id=worker_id,
                        session_id=session_id,
                    )
                    return f"错误[blocked_approval]: 用户拒绝了该操作，工具 '{name}' 未执行。请改用其他方式。" + _HINT
                else:  # timeout
                    record_tool_call(
                        name,
                        params,
                        "approval_timeout",
                        version=tool.version,
                        error_code="timeout",
                        worker_id=worker_id,
                        session_id=session_id,
                    )
                    return f"错误[timeout]: 等待人工确认超时，工具 '{name}' 未执行，请改用其他方式。" + _HINT

            errors = tool.validate_params(params)
            if errors:
                record_tool_call(name, params, "invalid_params", version=tool.version, error_code="invalid_params")
                return f"错误[invalid_params]: 工具 '{name}' 参数无效: " + "; ".join(errors) + _HINT

            logger.debug(f"[ToolRegistry] 执行工具 {name}, 参数: {params}")
            start_time = time.time()

            result = await tool.execute(**params)

            elapsed = time.time() - start_time
            logger.info(f"[ToolRegistry] 工具 {name} 执行完成, 耗时: {elapsed:.2f}s")

            # 工具自行返回的错误串（旧 `错误:` / 新 `错误[` 前缀均命中）记为业务失败：
            # 旧口径记 success 会让指标成功率失真，这里按失败路径落审计
            if isinstance(result, str) and result.startswith("错误"):
                record_tool_call(
                    name, params, "error", duration_ms=int(elapsed * 1000), version=tool.version, error_code="business"
                )
                return result + _HINT
            # 经人工确认放行的执行记 approved_executed（spec 场景），信任模式/白名单
            # 直接执行仍记 success（指标成功率口径不变）
            record_tool_call(
                name,
                params,
                "approved_executed" if approved else "success",
                duration_ms=int(elapsed * 1000),
                version=tool.version,
            )
            return result
        except Exception as e:
            logger.error(f"[ToolRegistry] 工具 {name} 执行异常: {type(e).__name__}: {e}")
            record_tool_call(name, params, "error", version=tool.version, error_code="internal")
            return f"错误[internal]: 执行 {name} 时出错: {e!s}" + _HINT

    @property
    def tool_names(self) -> list[str]:
        """获取所有工具名称"""
        return list(self._tools.keys())

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: str) -> bool:
        return name in self._tools
