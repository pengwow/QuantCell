"""CLI 命令候选清单端点单测（spec: unify-agent-tool-integration Task 10）。

覆盖：候选枚举（module/func/path/help/parameters 反射）、子命令组路径区分、
非法模块静默跳过、REST 路由函数返回契约。
"""

import asyncio

from agent.api.routes import list_cli_commands
from agent.toolkit.cli_commands import list_cli_command_candidates


class TestCliCommandCandidates:
    def test_factor_commands_reflected(self):
        items = list_cli_command_candidates()
        hit = next((it for it in items if it["module"] == "cli.factor" and it["func"] == "list_factors"), None)
        assert hit is not None, "cli.factor:list_factors 应出现在候选清单"
        assert hit["command"] == "list" and hit["path"] == "factor list"
        assert hit["help"]  # typer help 或 docstring 首行
        # parameters 走 reflect_typer_params：顶层 object + kind 参数带默认值
        assert hit["parameters"]["type"] == "object"
        assert "kind" in hit["parameters"]["properties"]
        assert "kind" not in hit["parameters"]["required"]

    def test_sub_app_group_path_distinguishes_same_command(self):
        items = list_cli_command_candidates()
        paths = {it["path"] for it in items if it["module"] == "cli.factor"}
        # expression/code/composite 各有 validate/add 同名子命令，path 必须带组名区分
        assert "factor expression validate" in paths
        assert "factor code validate" in paths

    def test_bad_module_skipped(self):
        assert list_cli_command_candidates(modules=("no.such.cli_module",)) == []

    def test_route_returns_success_body(self):
        body = asyncio.run(list_cli_commands())
        assert body["success"] is True
        assert isinstance(body["items"], list) and body["items"]
        first = body["items"][0]
        assert set(first) == {"module", "func", "command", "group", "path", "help", "parameters"}
