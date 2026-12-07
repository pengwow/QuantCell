"""CLI 命令候选清单反射（spec: unify-agent-tool-integration Task 10）。

前端「工具管理 → 创建动态工具」表单在 adapter=cli 时需要一份可选命令清单：
遍历固定白名单 CLI 模块里的 typer.Typer 实例，从 registered_commands 取
命令名 / 回调函数 / help，并用 cli_adapter.reflect_typer_params 反射参数
JSON Schema，供表单直接带出 parameters 预览（用户确认后写入 manifest）。

安全边界：只枚举 CLI_COMMAND_MODULES 白名单模块（与 manifest 的 function
模块白名单同思路），不做任意 import；单模块 import 失败只跳过并告警。
"""

import importlib
from typing import Any

import typer

from utils.logger import LogType, get_logger

from ..tools.cli_adapter import reflect_typer_params

logger = get_logger(__name__, LogType.APPLICATION)

# 可包装为工具的 CLI 模块白名单：spec 聚焦 market/factor/strategy 高频查询，
# data/news/research/jobs 一并放行（均为 backend/cli 既有只读/轻量子命令）。
# backtest/rl 属长任务（AsyncJobTool 通道），不在 CLI 包装候选内。
CLI_COMMAND_MODULES: tuple[str, ...] = (
    "cli.market",
    "cli.factor",
    "cli.strategy",
    "cli.data",
    "cli.news",
    "cli.research",
    "cli.jobs",
)


def _command_help(cmd: Any, func: Any) -> str:
    """命令说明优先取 typer 装饰器 help，缺省回落函数 docstring 首行。"""
    help_text = getattr(cmd, "help", None) or getattr(cmd, "short_help", None)
    if help_text:
        return str(help_text).strip()
    doc = (getattr(func, "__doc__", "") or "").strip()
    return doc.splitlines()[0] if doc else ""


def _group_prefixes(instances: list[typer.Typer]) -> dict[int, str]:
    """按 registered_groups 关系算每个 Typer 实例的组路径（如 "expression"）。

    根 app（未被其他 app add_typer 过）前缀为空串；子命令 path 形如
    "factor expression validate"，保证前端下拉里同名子命令（多个 validate）可区分。
    """
    prefixes: dict[int, str] = {}

    def walk(t: typer.Typer, prefix: str) -> None:
        if id(t) in prefixes:  # 同一实例被多个属性引用时防环/防重复
            return
        prefixes[id(t)] = prefix
        for group in t.registered_groups:
            child = group.typer_instance
            if child is not None:
                walk(child, f"{prefix} {group.name or ''}".strip())

    child_ids = {id(g.typer_instance) for t in instances for g in t.registered_groups if g.typer_instance is not None}
    for t in instances:
        if id(t) not in child_ids:
            walk(t, "")
    return prefixes


def list_cli_command_candidates(modules: tuple[str, ...] = CLI_COMMAND_MODULES) -> list[dict[str, Any]]:
    """枚举白名单 CLI 模块的全部 typer 命令，返回 manifest 可直接引用的候选项。

    每项：module / func / command / group / path / help / parameters。
    entry 坐标即 {module, func}，与 ToolManifest(adapter=cli) 的校验口径一致。
    """
    items: list[dict[str, Any]] = []
    for module_path in modules:
        try:
            module = importlib.import_module(module_path)
        except Exception as exc:
            logger.warning(f"[cli_commands] import {module_path} 失败，跳过: {type(exc).__name__}: {exc}")
            continue
        cli_name = module_path.rsplit(".", 1)[-1]
        instances = [v for v in vars(module).values() if isinstance(v, typer.Typer)]
        prefixes = _group_prefixes(instances)
        for t in instances:
            group_path = prefixes.get(id(t), "")
            for cmd in t.registered_commands:
                func = cmd.callback
                if func is None:
                    continue
                func_name = getattr(func, "__name__", "")
                command_name = cmd.name or func_name
                try:
                    parameters = reflect_typer_params(func)
                except Exception as exc:
                    # 个别命令签名反射失败不影响清单整体（表单可再手工调 parameters）
                    logger.warning(f"[cli_commands] {module_path}:{func_name} 参数反射失败: {exc}")
                    parameters = {"type": "object", "properties": {}}
                items.append(
                    {
                        "module": module_path,
                        "func": func_name,
                        "command": command_name,
                        "group": group_path,
                        "path": " ".join(p for p in (cli_name, group_path, command_name) if p),
                        "help": _command_help(cmd, func),
                        "parameters": parameters,
                    }
                )
    return items
