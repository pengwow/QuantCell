"""CLI 命令函数 → Agent 工具适配器（spec: unify-agent-tool-integration Task 3）。

把 backend/cli 的 typer 命令函数以进程内方式包装为 Tool：
- 参数 JSON Schema 从函数签名的 typer.Option / typer.Argument 声明自动反射
  （类型映射、必填、help→description、min/max→minimum/maximum、Enum→enum）；
- execute 经 asyncio.to_thread 调用同步函数，不阻塞事件循环；
- typer.Exit / CLIBusinessError → ``错误[business]:``，其他异常 → ``错误[internal]:``，
  与 registry 的统一错误协议（Task 1）对齐，命令失败不中断会话。
"""

import asyncio
import inspect
import json
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from types import UnionType
from typing import Any, Union, get_args, get_origin

import typer
from typer.models import ParameterInfo

from utils.logger import LogType, get_logger

from .base import Tool

logger = get_logger(__name__, LogType.APPLICATION)

# CLI 的输出控制参数对工具调用无意义（工具天然拿结构化返回值，不需要 --json / -o），
# 反射时剔除；typer 把 json_output / as_json 映射为 `--json` flag。
_OUTPUT_CONTROL_PARAMS = {"as_json", "json_output", "output"}

_PY_TO_JSON = {str: "string", int: "integer", float: "number", bool: "boolean"}


class CLIBusinessError(Exception):
    """进程内包装函数的业务性失败（如"因子不存在"）。

    CLI 原生路径用 ``typer.Exit(1)`` 表达同类失败；包装函数直接调用底层数据函数时
    没有 Exit 可抛，用本异常保持 execute 的 ``错误[business]`` 语义。
    """


def _unwrap_annotated(annotation: Any) -> tuple[Any, ParameterInfo | None]:
    """Annotated[X, typer.Option(...)] → (X, OptionInfo)；普通标注原样返回。"""
    metadata = getattr(annotation, "__metadata__", None)
    if metadata:
        info = next((m for m in metadata if isinstance(m, ParameterInfo)), None)
        return annotation.__origin__, info
    return annotation, None


def _json_schema_type(annotation: Any) -> dict[str, Any]:
    """Python 类型标注 → JSON Schema 类型片段（含 Enum→enum、list→array）。"""
    origin = get_origin(annotation)
    # Optional[X] / X | None：剔除 NoneType 后取唯一分支
    if origin in (Union, UnionType):
        args = [a for a in get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return _json_schema_type(args[0])
    if origin in (list, set, frozenset, tuple):
        args = get_args(annotation)
        return {"type": "array", "items": _json_schema_type(args[0]) if args else {"type": "string"}}
    if isinstance(annotation, type):
        if issubclass(annotation, Enum):
            # typer 的 choices 由 Enum 标注表达；基础类型取成员值类型
            values = [m.value for m in annotation]
            value_types = {type(v) for v in values}
            base = _PY_TO_JSON.get(next(iter(value_types)), "string") if len(value_types) == 1 else "string"
            return {"type": base, "enum": values}
        if annotation is Path:
            return {"type": "string"}
        return {"type": _PY_TO_JSON.get(annotation, "string")}
    # 空标注 / Any / 未识别类型：保守按 string 处理，LLM 传字符串由函数自行解析
    return {"type": "string"}


def reflect_typer_params(func: Callable[..., Any]) -> dict[str, Any]:
    """从 typer 命令函数签名反射 JSON Schema（object）。

    兼容两种声明风格（与 typer.utils.get_params_from_function 同口径）：
    - 旧式：``name: str = typer.Option("x", "--name", help=...)``，默认值即 ParameterInfo；
    - Annotated 式：``name: Annotated[str, typer.Option("--name")] = "x"``，
      typer.Option 的首个位置参是 param_decl 而非默认值，真实默认值来自签名 ``=``。
    """
    properties: dict[str, Any] = {}
    required: list[str] = []
    try:
        # eval_str：cli/factor.py 有 `from __future__ import annotations`，标注是字符串
        sig = inspect.signature(func, eval_str=True)
    except Exception:
        sig = inspect.signature(func)

    for pname, param in sig.parameters.items():
        if pname in _OUTPUT_CONTROL_PARAMS or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        base_type, info = _unwrap_annotated(param.annotation)
        if isinstance(param.default, ParameterInfo):
            # 旧式：ParameterInfo 在默认值位置
            info = param.default
            has_default = info.default is not Ellipsis
            default = info.default
        else:
            # Annotated 式 / 普通参数：typer 声明里的 "default" 实为 param_decl，忽略
            has_default = param.default is not param.empty
            default = param.default

        schema = _json_schema_type(base_type)
        help_text = getattr(info, "help", None) if info is not None else None
        if help_text:
            schema["description"] = help_text
        # min/max 仅数字约束有意义（typer.Option 直接透传给 click.IntRange/FloatRange）
        for attr, key in (("min", "minimum"), ("max", "maximum")):
            bound = getattr(info, attr, None) if info is not None else None
            if bound is not None:
                schema[key] = bound
        if has_default:
            if default is not None:
                schema["default"] = default
        else:
            required.append(pname)
        properties[pname] = schema

    return {"type": "object", "properties": properties, "required": required}


class CLIFunctionTool(Tool):
    """把一个（typer 声明的）可调用函数包装为 Agent 工具。

    自动发现机制（tools/__init__._discover_tool_classes）会跳过本类：
    它没有无参构造，必须由工厂显式装配。
    """

    _is_abstract = True

    def __init__(
        self,
        func: Callable[..., Any],
        name: str,
        description: str,
        risk_level: str = "read",
        category: str = "general",
        params_schema: dict[str, Any] | None = None,
    ):
        self._func = func
        self._name = name
        self._description = description
        self.risk_level = risk_level
        self.category = category
        # 缺省从 func 自身签名反射；工厂里 func 为底层包装函数时可显式传入 CLI 函数的反射结果
        self._params = params_schema if params_schema is not None else reflect_typer_params(func)

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    @property
    def parameters(self) -> dict[str, Any]:
        return self._params

    async def execute(self, **kwargs: Any) -> str:
        try:
            result = await asyncio.to_thread(self._func, **kwargs)
        except typer.Exit as exc:
            # typer 命令用 Exit 表达"正常结束/业务失败"（如 _fail → Exit(1)）
            if exc.exit_code == 0:
                result = None
            else:
                logger.warning(f"[CLIFunctionTool] {self._name} 以退出码 {exc.exit_code} 失败")
                return f"错误[business]: {self._name} 执行失败（退出码 {exc.exit_code}）"
        except CLIBusinessError as exc:
            logger.warning(f"[CLIFunctionTool] {self._name} 业务失败: {exc}")
            return f"错误[business]: {exc}"
        except Exception as exc:
            logger.error(f"[CLIFunctionTool] {self._name} 执行异常: {type(exc).__name__}: {exc}")
            return f"错误[internal]: {self._name} 执行异常: {type(exc).__name__}: {exc}"

        if isinstance(result, str):
            return result
        # default=str 兜住 datetime/Path 等 JSON 原生不支持但可打印的对象
        return json.dumps(result, ensure_ascii=False, default=str)


# ----------------------------- 首批工厂：factor / strategy 只读查询 -----------------------------
#
# CLI 命令函数在 as_json=True 时走 echo_json → typer.echo 打印 stdout 并返回 None，
# 进程内直接调用会污染服务端日志流且拿不到返回值，故工厂统一包装底层数据函数、
# 返回 dict（execute 序列化为 JSON 字符串）；schema 仍从 CLI 命令函数反射以复用
# typer 声明的 help/min/max 元数据。


def _run_factor_list(kind: str = "all") -> dict[str, Any]:
    # 函数内 import：agent.tools 包在 FastAPI 启动期加载，顶层 import 业务模块
    # 会把 DB/因子引擎重依赖拖进工具发现链路，且 cli.factor 有 CLI_MODE 环境变量副作用
    from factor.service import FactorService

    # 过滤逻辑与 cli.factor list 一致（kind 命中 kind 字段或 category 后缀）
    details = FactorService().get_factor_details()
    if kind != "all":
        details = [d for d in details if d.get("kind") == kind or d.get("category", "").endswith(kind)]
    return {"factors": details}


def _run_factor_get(name: str) -> dict[str, Any]:
    from factor.service import FactorService

    detail = next((d for d in FactorService().get_factor_details() if d["name"] == name), None)
    if detail is None:
        raise CLIBusinessError(f"因子不存在：{name}")
    return detail


def _run_list_instruments(candle_type: str = "spot") -> dict[str, Any]:
    from quality.parquet_provider import ParquetDataProvider

    return {"symbols": ParquetDataProvider().list_available_symbols(candle_type=candle_type)}


def _run_strategy_list() -> dict[str, Any]:
    from cli.strategy import _query_strategy_rows

    return {"strategies": _query_strategy_rows()}


def _run_strategy_get(strategy_id: int) -> dict[str, Any]:
    from cli.strategy import _query_strategy_detail

    row = _query_strategy_detail(strategy_id)
    if row is None:
        raise CLIBusinessError(f"策略 {strategy_id} 不存在")
    return {"strategy": row}


def build_cli_tools() -> list[Tool]:
    """构造首批 CLI 只读查询工具（cli.factor / cli.strategy 高频命令）。

    单个命令装配失败只跳过并告警，不阻断 registry 构建。
    """
    from cli import factor as factor_cli
    from cli import strategy as strategy_cli

    # (工具名, CLI 命令函数[反射 schema 用], 进程内包装函数, category, description)
    specs: list[tuple[str, Callable[..., Any], Callable[..., Any], str, str]] = [
        (
            "list_factors",
            factor_cli.list_factors,
            _run_factor_list,
            "factor",
            "列出全部因子（内置/表达式/代码/合成）的名称、说明与可计算性。"
            "用于回答「有哪些因子」、确认因子名是否存在。参数 kind 按类型过滤：all|builtin|expression|code|composite。",
        ),
        (
            "get_factor",
            factor_cli.get_factor,
            _run_factor_get,
            "factor",
            "查看单个因子的明细（名称/说明/类型/分类/是否可计算）。参数 name 为因子名称，因子不存在时返回业务错误。",
        ),
        (
            "list_instruments",
            factor_cli.list_instruments,
            _run_list_instruments,
            "factor",
            "扫描本地 parquet 数据，列出可做因子分析的品种及各品种可用的 K 线周期。"
            "参数 candle_type：spot（现货）或 future（合约）。",
        ),
        (
            "list_strategies",
            strategy_cli.list_strategies,
            _run_strategy_list,
            "strategy",
            "列出系统中全部策略的 ID、名称、类型与状态，无需参数。用于按名称定位策略 ID 或盘点策略现状。",
        ),
        (
            "get_strategy_detail",
            strategy_cli.get_strategy_detail,
            _run_strategy_get,
            "strategy",
            "按 ID 查看策略详情（名称/描述/类型/状态/创建与更新时间）。参数 strategy_id 为策略 ID（整数），不存在时返回业务错误。",
        ),
    ]

    tools: list[Tool] = []
    for name, cli_func, runner, category, description in specs:
        try:
            tools.append(
                CLIFunctionTool(
                    runner,
                    name=name,
                    description=description,
                    risk_level="read",
                    category=category,
                    params_schema=reflect_typer_params(cli_func),
                )
            )
        except Exception as exc:
            logger.warning(f"[build_cli_tools] CLI 工具 {name} 装配失败: {type(exc).__name__}: {exc}")
    return tools
