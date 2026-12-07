"""统一工具接入 Task 3 单测：typer 元数据反射、CLIFunctionTool 执行契约、registry 装配。

覆盖 spec「CLIFunctionTool 适配器」两个场景：
- 反射 schema 与 typer 声明一致（类型/required/help→description/min·max/Enum→enum）；
- 命令异常不中断会话：typer.Exit(非零) → 错误[business]，其他异常 → 错误[internal]。
"""

import asyncio
import json
from enum import StrEnum
from typing import Annotated

import pytest
import typer

from agent.tools import create_registry
from agent.tools.base import Tool
from agent.tools.cli_adapter import CLIBusinessError, CLIFunctionTool, build_cli_tools, reflect_typer_params


class Color(StrEnum):
    RED = "red"
    BLUE = "blue"


def sample_cmd(
    name: str = typer.Argument(..., help="名称"),
    count: int = typer.Option(1, "--count", min=0, max=10, help="数量"),
    ratio: float = typer.Option(0.5, "--ratio", help="比例"),
    color: Color = typer.Option(Color.RED, "--color", help="颜色"),
    flag: bool = typer.Option(False, "--flag/--no-flag", help="开关"),
    as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
):
    """旧式声明：typer.Option/Argument 作为参数默认值。"""


def annotated_cmd(
    symbol: Annotated[str, typer.Option("--symbol", "-s", help="交易对")],
    limit: Annotated[int, typer.Option("--limit", help="条数")] = 100,
    as_json: Annotated[bool, typer.Option("--json", help="输出 JSON")] = False,
):
    """Annotated 式声明：typer.Option 首个位置参是 param_decl，默认值来自签名 =。"""


class TestReflectTyperParams:
    def test_old_style_schema(self):
        schema = reflect_typer_params(sample_cmd)
        assert schema["type"] == "object"
        props = schema["properties"]
        # 输出控制参数 --json 被剔除，工具调用天然拿结构化结果
        assert set(props) == {"name", "count", "ratio", "color", "flag"}
        assert schema["required"] == ["name"]
        assert props["name"] == {"type": "string", "description": "名称"}
        assert props["count"]["type"] == "integer"
        assert props["count"]["minimum"] == 0
        assert props["count"]["maximum"] == 10
        assert props["count"]["default"] == 1
        assert props["ratio"]["type"] == "number"
        assert props["flag"]["type"] == "boolean"
        # typer 的 choices 由 Enum 标注表达 → enum
        assert props["color"]["enum"] == ["red", "blue"]

    def test_annotated_style_schema(self):
        schema = reflect_typer_params(annotated_cmd)
        props = schema["properties"]
        assert set(props) == {"symbol", "limit"}
        # Annotated 无 `=` 默认值 → 必填；有 `=` → 取签名默认值
        assert schema["required"] == ["symbol"]
        assert props["symbol"]["description"] == "交易对"
        assert props["limit"]["default"] == 100

    def test_real_cli_factor_reflection(self):
        from cli import factor as factor_cli

        schema = reflect_typer_params(factor_cli.list_factors)
        assert set(schema["properties"]) == {"kind"}
        assert schema["properties"]["kind"]["default"] == "all"
        schema_get = reflect_typer_params(factor_cli.get_factor)
        assert schema_get["required"] == ["name"]
        assert "as_json" not in schema_get["properties"]


def _ok(x: str) -> dict:
    return {"echo": x}


def _plain() -> str:
    return "plain text"


def _boom() -> None:
    raise RuntimeError("boom")


def _exit_nonzero() -> None:
    raise typer.Exit(1)


def _exit_zero() -> None:
    raise typer.Exit(0)


def _biz_fail() -> None:
    raise CLIBusinessError("因子不存在：foo")


def _make_tool(func) -> CLIFunctionTool:
    return CLIFunctionTool(func, name=f"cli_{func.__name__}", description="测试用 CLI 工具")


class TestCLIFunctionToolExecute:
    def test_dict_result_serialized_as_json(self):
        tool = _make_tool(_ok)
        assert asyncio.run(tool.execute(x="hi")) == '{"echo": "hi"}'

    def test_str_result_returned_as_is(self):
        tool = _make_tool(_plain)
        assert asyncio.run(tool.execute()) == "plain text"

    def test_exception_maps_to_internal(self):
        result = asyncio.run(_make_tool(_boom).execute())
        assert result.startswith("错误[internal]:")
        assert "boom" in result

    def test_typer_exit_nonzero_maps_to_business(self):
        result = asyncio.run(_make_tool(_exit_nonzero).execute())
        assert result.startswith("错误[business]:")

    def test_typer_exit_zero_is_success(self):
        # Exit(0) 视为正常结束，无返回值 → JSON null
        assert asyncio.run(_make_tool(_exit_zero).execute()) == "null"

    def test_business_error_maps_to_business(self):
        result = asyncio.run(_make_tool(_biz_fail).execute())
        assert result == "错误[business]: 因子不存在：foo"

    def test_metadata_and_risk_level(self):
        tool = CLIFunctionTool(_ok, name="cli_meta", description="元数据检查", risk_level="read", category="factor")
        assert isinstance(tool, Tool)
        assert tool.risk_level == "read"
        assert tool.category == "factor"
        assert tool.version == "1.0.0"
        # 具体类但禁止被 create_registry 的自动发现实例化
        assert CLIFunctionTool._is_abstract is True


class TestBuildCliTools:
    def test_factory_returns_readonly_tools(self):
        tools = build_cli_tools()
        names = [t.name for t in tools]
        assert names == ["list_factors", "get_factor", "list_instruments", "list_strategies", "get_strategy_detail"]
        for tool in tools:
            assert tool.risk_level == "read"
            schema = tool.to_schema()
            assert schema["type"] == "function"
            assert schema["function"]["parameters"]["type"] == "object"
            assert len(tool.description) >= 10
            # 首批均为只读查询，不应暴露输出控制参数
            assert "as_json" not in schema["function"]["parameters"]["properties"]

    def test_reflected_schema_passes_validation(self):
        """反射出的 schema 能被 Tool.validate_params 正常消费（required/enum/范围）。"""
        tool = next(t for t in build_cli_tools() if t.name == "list_factors")
        assert tool.validate_params({}) == []  # kind 有默认值，可缺省
        assert tool.validate_params({"kind": "builtin"}) == []

    def test_create_registry_includes_cli_tools(self):
        registry = create_registry()
        for name in ("list_factors", "list_strategies"):
            assert registry.has(name), f"registry 缺少 CLI 工具 {name}"
        # CLIFunctionTool 本身不应被自动发现注册成无参实例
        assert not any(t.name == "CLIFunctionTool" for t in registry._tools.values())
        schema = registry.get("list_factors").to_schema()
        assert json.dumps(schema)  # to_schema 可序列化即结构合法
        assert "kind" in schema["function"]["parameters"]["properties"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
