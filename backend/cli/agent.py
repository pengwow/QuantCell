#!/usr/bin/env python3
"""
Agent 管理 CLI

当前口径：`tool` / `params` / `action` 三组命令为真实功能（反射 backend/agent 的
工具注册表与参数配置；action 子命令进程内直调 `registry.execute`，
spec: unify-agent-tool-integration Task 11）；`session` / `chat` / `workspace`
尚未接入实现，一律显式失败（`typer.Exit(1)` + 提示语），不做静默 no-op / 假成功。
"""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, NoReturn

import typer

backend_path = Path(__file__).resolve().parent.parent
if str(backend_path) not in sys.path:
    sys.path.insert(0, str(backend_path))

from cli._common import echo_error, echo_json

app = typer.Typer(help="Agent 管理命令行工具")

WORKSPACE = Path(__file__).resolve().parent.parent / "workspace"

_SESSION_HINT = (
    "CLI 会话暂未接入持久层；请用 Web `/agent` 页的会话功能，"
    "或直接使用 `backend/agent/session/manager.py` 的落盘实现（SessionManager）。"
)
_WORKSPACE_HINT = "workspace 功能规划中；文件读写请直接用 shell 或 Web `/agent` 页。"


def _not_implemented(feature: str, hint: str) -> NoReturn:
    """显式失败：功能未实现，绝不静默返回 None / 打印假成功。"""
    typer.echo(f"错误: {feature} 未实现。{hint}", err=True)
    raise typer.Exit(1)


def _get_tools_from_registry():
    """从注册表获取工具列表（含统一接入元数据 version/category/risk_level）"""
    try:
        from agent.tools import create_registry

        registry = create_registry()
        tools = []
        for name in registry.tool_names:
            tool = registry.get(name)
            if tool:
                tools.append(
                    {
                        "name": name,
                        "description": getattr(tool, "description", ""),
                        "version": getattr(tool, "version", "1.0.0"),
                        "category": getattr(tool, "category", "general"),
                        "risk_level": getattr(tool, "risk_level", "read"),
                    }
                )
        return tools
    except Exception:
        return []


def _run_tool_async(tool_name: str, **kwargs) -> Any:
    """进程内执行 Agent 工具（spec: unify-agent-tool-integration Task 11）

    非信任模式构造 registry：dangerous 工具在 CLI 无 SSE 审批通道时由 registry
    退回 `错误[blocked_approval]:` 拦截文案（预期显式失败，不做绕过）。
    不存在的工具返回 `错误[not_found]:`，registry.execute 兜底，命令侧统一按失败退出。

    函数内 import：顶层 import agent.tools 会触发 registry 全量扫描与后端单例
    初始化，拖慢无关 CLI 子命令启动（与 tool_info / params 组同一口径）。
    """
    from agent.tools import create_registry

    registry = create_registry()
    return asyncio.run(registry.execute(tool_name, kwargs))


def _render_tool_result(result: Any) -> None:
    """action 子命令统一输出：错误串 → exit 1；JSON → echo_json；纯文本原样输出"""
    # registry 失败契约是 `错误[<code>]: ...` 字符串（含工具自身返回的旧 `错误:` 前缀）
    if isinstance(result, str) and result.startswith("错误"):
        echo_error(result)
    data = result
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            # 工具返回非 JSON 文本（如 exec 的 stdout 摘要）：原样输出，不硬包装
            typer.echo(result)
            return
    if isinstance(data, dict):
        echo_json(data)
    else:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


def _run_action(tool_name: str, **kwargs) -> None:
    """执行工具并渲染结果；registry 之外的异常（import 失败等）也显式 exit 1"""
    try:
        result = _run_tool_async(tool_name, **kwargs)
    except typer.Exit:
        raise
    except Exception as e:
        echo_error(f"{tool_name} 执行失败: {e}")
    _render_tool_result(result)


# ==================== Session 命令组 ====================


def session_list(
    format: str = typer.Option("text", "--format", "-f", help="输出格式 (text/json)"),
):
    """列出所有会话（未实现）"""
    _not_implemented("agent session list", _SESSION_HINT)


def session_info(
    session_id: str = typer.Argument(..., help="会话ID"),
):
    """查看会话详情（未实现）"""
    _not_implemented("agent session info", _SESSION_HINT)


def session_create(
    name: str = typer.Option("", "--name", "-n", help="会话名称"),
):
    """创建新会话（未实现）"""
    _not_implemented("agent session create", _SESSION_HINT)


def session_delete(
    session_id: str = typer.Argument(..., help="会话ID"),
    force: bool = typer.Option(False, "--force", "-f", help="跳过确认"),
):
    """删除会话（未实现）"""
    _not_implemented("agent session delete", _SESSION_HINT)


def session_clear(
    session_id: str = typer.Argument(..., help="会话ID"),
):
    """清空会话历史（未实现）"""
    _not_implemented("agent session clear", _SESSION_HINT)


# ==================== Tool 命令组 ====================


def tool_list(
    format: str = typer.Option("text", "--format", "-f", help="输出格式 (text/json)"),
):
    """列出所有工具"""
    tools = _get_tools_from_registry()

    if not tools:
        typer.echo("暂无工具")
        return

    if format == "json":
        typer.echo(json.dumps(tools, ensure_ascii=False, indent=2))
    else:
        typer.echo(f"共 {len(tools)} 个工具:")
        for t in tools:
            # 一行展示元数据徽标：风险/分类/版本（spec Task 11.2）
            typer.echo(
                f"  {t.get('name')} [{t.get('risk_level', 'read')}/{t.get('category', 'general')}"
                f" v{t.get('version', '1.0.0')}] - {t.get('description', '')}"
            )


def tool_info(
    tool_name: str = typer.Argument(..., help="工具名称"),
):
    """查看工具详情"""
    try:
        from agent.tools import create_registry

        registry = create_registry()

        if tool_name not in registry.tool_names:
            typer.echo(f"工具 {tool_name} 不存在")
            raise typer.Exit(1)

        tool = registry.get(tool_name)
        if tool is None:
            typer.echo(f"工具 {tool_name} 不存在")
            raise typer.Exit(1)

        typer.echo(f"工具: {tool_name}")
        typer.echo(f"描述: {tool.description}")
        typer.echo(f"类: {tool.__class__.__module__}.{tool.__class__.__name__}")

        if hasattr(tool, "parameters") and tool.parameters:
            typer.echo("参数:")
            properties = tool.parameters.get("properties", {})
            required = tool.parameters.get("required", [])
            for param_name, param_info in properties.items():
                req = " (必填)" if param_name in required else ""
                typer.echo(f"  {param_name}: {param_info.get('type', 'any')}{req}")
                if "description" in param_info:
                    typer.echo(f"    描述: {param_info['description']}")
    except typer.Exit:
        raise
    except Exception as e:
        typer.echo(f"错误: {e}")
        raise typer.Exit(1)


# ==================== Chat 命令组 ====================


def chat_send(
    message: str = typer.Argument(..., help="消息内容"),
    session_id: str | None = typer.Option(None, "--session", "-s", help="会话ID"),
):
    """发送消息"""
    try:
        asyncio.run(_run_chat(message, session_id))
        typer.echo("消息已发送")
    except Exception as e:
        typer.echo(f"错误: {e}", err=True)
        raise typer.Exit(1)


async def _run_chat(message: str, session_id: str | None):
    """运行聊天（未实现：CLI 侧尚未接入 AgentLoop）

    显式失败而不是静默返回 None，避免 `chat send` 打印「消息已发送」却什么都没做。
    """
    raise NotImplementedError(
        "chat send 未实现：CLI 尚未接入 AgentLoop，请改用 `POST /api/v1/agent/chat/stream` 或 Web 前端对话。"
    )


def chat_history(
    session_id: str = typer.Argument(..., help="会话ID"),
):
    """查看聊天历史（未实现）"""
    _not_implemented("agent chat history", _SESSION_HINT)


# ==================== Workspace 命令组 ====================


def workspace_list():
    """列出工作空间文件（未实现）"""
    _not_implemented("agent workspace list", _WORKSPACE_HINT)


def workspace_cat(
    file_name: str = typer.Argument(..., help="文件名"),
):
    """查看工作空间文件内容（未实现）"""
    # 不再走 `WORKSPACE / file_name` 的必然失败路径（backend/workspace 不存在）
    _not_implemented("agent workspace cat", _WORKSPACE_HINT)


def workspace_clean(
    force: bool = typer.Option(False, "--force", "-f", help="跳过确认"),
):
    """清理工作空间"""
    if not force:
        confirm = typer.confirm("确认清理工作空间中的所有文件?")
        if not confirm:
            typer.echo("已取消")
            return

    count = 0
    if WORKSPACE.exists():
        for item in WORKSPACE.iterdir():
            if item.is_file():
                item.unlink()
                count += 1

    typer.echo(f"已清理 {count} 个文件")


# ==================== Params 命令组 ====================


def params_tools():
    """显示所有可配置参数的工具"""
    try:
        from agent.config.manager import ToolParamManager

        manager = ToolParamManager()
        tools = manager.get_registered_tools()
        typer.echo("已注册的工具:")
        for t in tools:
            typer.echo(f"  {t.get('name')} - 参数: {t.get('param_count', 0)}, 已配置: {t.get('configured_count', 0)}")
    except Exception as e:
        typer.echo(f"错误: {e}")


def params_show(
    tool_name: str = typer.Argument(..., help="工具名称"),
):
    """显示工具的所有参数"""
    try:
        from agent.config.manager import ToolParamManager

        manager = ToolParamManager()
        params = manager.get_tool_params(tool_name)

        typer.echo(f"工具: {tool_name}")
        for param_name, param_info in params.items():
            sensitive = param_info.get("sensitive", False)
            value = "****" if sensitive else param_info.get("value", "")
            typer.echo(f"  {param_name}: {value} ({param_info.get('type', 'str')})")
            if "description" in param_info:
                typer.echo(f"    描述: {param_info['description']}")
    except Exception as e:
        typer.echo(f"错误: {e}")


def params_set(
    tool_name: str = typer.Argument(..., help="工具名称"),
    param_name: str = typer.Argument(..., help="参数名"),
    value: str = typer.Argument(..., help="参数值"),
):
    """设置工具参数"""
    try:
        from agent.config.manager import ToolParamManager

        ToolParamManager.set_tool_param(tool_name, param_name, value)
        typer.echo(f"参数 {tool_name}.{param_name} 已更新")
    except ValueError as e:
        typer.echo(f"错误: {e}")
        raise typer.Exit(1)
    except Exception as e:
        typer.echo(f"错误: {e}")
        raise typer.Exit(1)


def params_delete(
    tool_name: str = typer.Argument(..., help="工具名称"),
    param_name: str = typer.Argument(..., help="参数名"),
):
    """删除工具参数"""
    try:
        from agent.config.manager import ToolParamManager

        success = ToolParamManager.delete_tool_param(tool_name, param_name)
        if success:
            typer.echo(f"参数 {tool_name}.{param_name} 已删除")
        else:
            typer.echo(f"参数 {tool_name}.{param_name} 不存在")
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except Exception as e:
        typer.echo(f"错误: {e}")
        raise typer.Exit(1)


def params_import(
    file_path: str = typer.Argument(..., help="JSON文件路径"),
):
    """从JSON文件导入参数配置"""
    try:
        if not os.path.exists(file_path):
            typer.echo(f"文件 {file_path} 不存在")
            raise typer.Exit(1)

        with open(file_path) as f:
            data = json.load(f)

        from agent.config.manager import ToolParamManager

        imported, skipped, errors = ToolParamManager.import_config(data)
        typer.echo(f"导入完成: 成功 {imported}, 跳过 {skipped}, 失败 {len(errors)}")
    except Exception as e:
        typer.echo(f"错误: {e}")
        raise typer.Exit(1)


def params_export(
    output: str = typer.Option("params_export.json", "--output", "-o", help="输出文件"),
):
    """导出参数配置到JSON"""
    try:
        from agent.config.manager import ToolParamManager

        data = ToolParamManager.export_config()

        with open(output, "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        typer.echo(f"参数配置已导出到 {output}")
    except Exception as e:
        typer.echo(f"错误: {e}")
        raise typer.Exit(1)


def params_validate(
    tool_name: str = typer.Argument(..., help="工具名称"),
):
    """验证工具参数配置"""
    try:
        from agent.config.templates import get_tool_template
        from agent.config.tool_params import ToolParamResolver

        template = get_tool_template(tool_name)
        all_ok = True

        for param_name, param_config in template.items():
            required = param_config.get("required", False)
            value = ToolParamResolver.resolve(tool_name, param_name)

            if required and value is None:
                typer.echo(f"  {param_name}: 未配置 (必填)")
                all_ok = False
            else:
                typer.echo(f"  {param_name}: 已配置")

        if all_ok:
            typer.echo("所有必要参数已正确配置")
    except Exception as e:
        typer.echo(f"错误: {e}")
        raise typer.Exit(1)


# ==================== Action 命令组 ====================
# 进程内直调 registry.execute（spec: unify-agent-tool-integration Task 11）。
# 注意：generate_strategy / analyze_backtest / optimize_params / diagnose /
# fetch_market / deploy 目前对应 _strategy_experimental.py 中未注册的工具，
# registry 返回 `错误[not_found]:` → exit 1，属预期显式失败（不假成功）；
# 工具迁移注册后即可用，命令侧无需再改。


def action_generate_strategy(
    requirement: str = typer.Option(..., "--requirement", "-r", help="策略需求描述"),
    name: str = typer.Option(..., "--name", "-n", help="策略名称"),
):
    """AI 生成策略（执行 generate_strategy 工具）"""
    _run_action("generate_strategy", requirement=requirement, name=name)


def action_analyze_backtest(
    backtest_id: str = typer.Option(..., "--backtest-id", help="回测ID"),
):
    """分析回测结果（执行 analyze_backtest 工具）"""
    _run_action("analyze_backtest", backtest_id=backtest_id)


def action_optimize_params(
    strategy_name: str = typer.Option(..., "--strategy-name", help="策略名称"),
    param_ranges: str = typer.Option(..., "--param-ranges", help="参数范围JSON"),
):
    """优化策略参数（执行 optimize_params 工具）"""
    _run_action("optimize_params", strategy_name=strategy_name, param_ranges=param_ranges)


def action_diagnose(
    strategy_name: str = typer.Option(..., "--strategy-name", help="策略名称"),
):
    """诊断策略（执行 diagnose 工具）"""
    _run_action("diagnose", strategy_name=strategy_name)


def action_fetch_market(
    symbol: str = typer.Option(..., "--symbol", help="交易对"),
):
    """获取市场数据（执行 fetch_market 工具；registry 现名 fetch_market_data，未迁移前返回 not_found）"""
    _run_action("fetch_market", symbol=symbol)


def action_deploy(
    strategy_name: str = typer.Option(..., "--strategy-name", help="策略名称"),
    symbols: str = typer.Option(..., "--symbols", help="交易对，逗号分隔"),
):
    """部署策略（执行 deploy 工具）

    dangerous 语义命令：CLI 无 SSE 审批通道，即便工具已注册且标记 dangerous，
    registry 也会退回 `错误[blocked_approval]:` 显式失败（exit 1），不会静默执行。
    """
    _run_action("deploy", strategy_name=strategy_name, symbols=symbols)


# ==================== 子命令组注册 ====================

session_app = typer.Typer(help="会话管理")
tool_app = typer.Typer(help="工具管理")
chat_app = typer.Typer(help="对话交互")
workspace_app = typer.Typer(help="工作空间管理")
params_app = typer.Typer(help="参数管理")
action_app = typer.Typer(help="高级操作")

app.add_typer(session_app, name="session")
app.add_typer(tool_app, name="tool")
app.add_typer(chat_app, name="chat")
app.add_typer(workspace_app, name="workspace")
app.add_typer(params_app, name="params")
app.add_typer(action_app, name="action")

# 将命令注册到对应的子 app
# Session
session_app.command("list")(session_list)
session_app.command("info")(session_info)
session_app.command("create")(session_create)
session_app.command("delete")(session_delete)
session_app.command("clear")(session_clear)

# Tool
tool_app.command("list")(tool_list)
tool_app.command("info")(tool_info)

# Chat
chat_app.command("send")(chat_send)
chat_app.command("history")(chat_history)

# Workspace
workspace_app.command("list")(workspace_list)
workspace_app.command("cat")(workspace_cat)
workspace_app.command("clean")(workspace_clean)

# Params
params_app.command("tools")(params_tools)
params_app.command("show")(params_show)
params_app.command("set")(params_set)
params_app.command("delete")(params_delete)
params_app.command("import")(params_import)
params_app.command("export")(params_export)
params_app.command("validate")(params_validate)

# Action
action_app.command("generate-strategy")(action_generate_strategy)
action_app.command("analyze-backtest")(action_analyze_backtest)
action_app.command("optimize-params")(action_optimize_params)
action_app.command("diagnose")(action_diagnose)
action_app.command("fetch-market")(action_fetch_market)
action_app.command("deploy")(action_deploy)


if __name__ == "__main__":
    app()
