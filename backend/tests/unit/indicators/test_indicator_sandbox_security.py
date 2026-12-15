"""指标执行前 AST 安全门禁：已知进程内逃逸链必须在 exec 前被拒绝。"""

import asyncio
import os
import sys

import pandas as pd
import pytest

from indicators.executor import (
    IndicatorExecutionError,
    IndicatorExecutor,
    _get_sandbox_loop,
    _sandbox_launch_command,
    validate_indicator_ast,
)


@pytest.mark.parametrize(
    "code",
    [
        # object 继承链逃逸
        "output = {'plots': [], 'signals': [], 'x': object.__subclasses__()}",
        "output = {'plots': [], 'signals': [], 'x': (1).__class__.__mro__}",
        "output = {'plots': [], 'signals': [], 'x': getattr(df, 'x')}",
        "output = {'plots': [], 'signals': [], 'x': type(df)}",
        # 直接执行/文件/全局访问
        "output = {'plots': [], 'signals': [], 'x': open('/etc/passwd').read()}",
        "output = {'plots': [], 'signals': [], 'x': globals()}",
        "output = {'plots': [], 'signals': [], 'x': __import__('os')}",
    ],
)
def test_reject_escape_payloads(code: str):
    with pytest.raises(IndicatorExecutionError) as exc:
        validate_indicator_ast(code)
    assert exc.value.error_type == "security"


def test_normal_indicator_code_passes():
    code = """
df['ma'] = df['close'].rolling(5).mean()
output = {
    'plots': [{'name': 'MA', 'data': df['ma'].tolist(), 'overlay': True}],
    'signals': [],
}
"""
    validate_indicator_ast(code)  # 不抛即通过


def test_missing_bwrap_message_points_to_container_userns(monkeypatch):
    """bwrap 缺失/不可用时，文案要能区分「容器缺 userns 权限」，而不是只让人去装包。"""
    if not sys.platform.startswith("linux"):
        pytest.skip("只有 Linux 沙箱路径依赖 bwrap")
    monkeypatch.setattr("indicators.executor.shutil.which", lambda _name: None)
    with pytest.raises(IndicatorExecutionError) as exc:
        _sandbox_launch_command()
    message = str(exc.value)
    assert "bubblewrap" in message
    assert "userns" in message


@pytest.mark.asyncio
async def test_execute_blocks_escape_before_runtime():
    executor = IndicatorExecutor(timeout=30)
    result = await executor.execute(
        code="output = {'plots': [], 'signals': [], 'x': object.__subclasses__()}",
        kline_data=[],
        mock_df=pd.DataFrame({"close": [1.0, 2.0]}),
        use_mock=True,
    )
    assert result["success"] is False
    assert "双下划线" in result["error"] or "object" in result["error"]


_NORMAL_CODE = """
print('user print must go to stderr')
df['ma'] = df['close'].rolling(2).mean()
output = {
    'plots': [{'name': 'MA', 'data': df['ma'].tolist(), 'overlay': True}],
    'signals': [],
}
"""


@pytest.mark.asyncio
async def test_real_subprocess_json_protocol_and_print_isolation():
    executor = IndicatorExecutor(timeout=30)
    try:
        first = await executor.execute(_NORMAL_CODE, [], use_mock=True)
        second = await executor.execute(_NORMAL_CODE, [], use_mock=True)
        assert first["success"] is True, first["error"]
        assert second["success"] is True, second["error"]
        assert first["plots"][0]["name"] == "MA"
        # NaN 已转 None，保证 JSON 安全
        assert first["plots"][0]["data"][0] is None
    finally:
        await executor.close()


@pytest.mark.asyncio
async def test_runtime_capabilities_blocked_through_library_attributes(tmp_path, monkeypatch):
    """pd/np 自身暴露 os/ctypes，绕过 AST 后仍不能触达文件、命令与父进程。"""
    secret = tmp_path / "indicator-secret.txt"
    secret.write_text("super-secret", encoding="utf-8")
    monkeypatch.setenv("JWT_SECRET_KEY", "must-not-leak")
    executor = IndicatorExecutor(timeout=30)
    try:
        cases = {
            "command": "pd.io.common.os.system('echo SHOULD_NOT_RUN')",
            "read": f"pd.io.common.Path({str(secret)!r}).read_text()",
            "kill_parent": f"pd.io.common.os.kill({os.getpid()}, 15)",
            "network": "pd.io.common.urlopen('http://127.0.0.1:9', timeout=1)",
        }
        for label, expression in cases.items():
            code = f"output = {{'plots': [], 'signals': [], 'x': {expression}}}"
            result = await executor.execute(code, [], use_mock=True)
            assert result["success"] is False, f"{label} 不应执行成功"
            assert any(word in result["error"] for word in ("PermissionError", "Operation not permitted", "禁止")), (
                f"{label} 必须被权限边界拒绝，而不是因属性不存在等无关错误失败: {result['error']}"
            )
            assert executor._proc is not None, f"{label} 不应导致父进程/沙箱崩溃"

        # 环境变量即使可读也只能看到最小白名单，后端密钥不得继承进沙箱。
        env_code = "output = {'plots': [], 'signals': [], 'calculatedVars': {'env': dict(pd.io.common.os.environ)}}"
        env_result = await executor.execute(env_code, [], use_mock=True)
        assert env_result["success"] is True, env_result["error"]
        assert "must-not-leak" not in str(env_result["calculatedVars"])
    finally:
        await executor.close()


@pytest.mark.asyncio
async def test_wall_timeout_kills_runaway_and_next_execution_recovers():
    executor = IndicatorExecutor(timeout=2)
    try:
        # 冷启动导入不计入 2s 用户代码预算，首次正常代码必须成功。
        first = await executor.execute(_NORMAL_CODE, [], use_mock=True)
        assert first["success"] is True, first["error"]

        timeout_result = await executor.execute("while True:\n    pass", [], use_mock=True)
        assert timeout_result["success"] is False
        assert "超时" in timeout_result["error"]

        recovered = await executor.execute(_NORMAL_CODE, [], use_mock=True)
        assert recovered["success"] is True, recovered["error"]
    finally:
        await executor.close()


@pytest.mark.asyncio
async def test_large_stderr_does_not_block_user_print():
    """用户 print 转发到 stderr；父进程必须持续排空，否则管道写满会假超时。"""
    executor = IndicatorExecutor(timeout=10)
    try:
        code = """
print('x' * 40000000)
output = {'plots': [], 'signals': []}
"""
        result = await executor.execute(code, [], use_mock=True)
        assert result["success"] is True, result["error"]
    finally:
        await executor.close()
    assert len(executor._stderr_tail) <= 4096


@pytest.mark.asyncio
async def test_large_plot_payload_exceeds_default_stream_line_limit():
    """2000 点 plot JSON 会超过 asyncio 默认 64KiB，必须能完整回传。"""
    executor = IndicatorExecutor(timeout=30)
    try:
        code = """
output = {
    'plots': [{'name': 'large', 'data': [123456.789] * 2000}],
    'signals': [],
}
"""
        result = await executor.execute(code, [], use_mock=True)
        assert result["success"] is True, result["error"]
        assert len(result["plots"][0]["data"]) == 2000
    finally:
        await executor.close()


def test_executor_reuses_process_across_asyncio_runs():
    """告警线程每条规则都 asyncio.run，同一执行器不能因此反复冷启动。"""
    executor = IndicatorExecutor(timeout=30)
    try:
        first = asyncio.run(executor.execute(_NORMAL_CODE, [], use_mock=True))
        proc = executor._proc
        second = asyncio.run(executor.execute(_NORMAL_CODE, [], use_mock=True))
        assert first["success"] is True, first["error"]
        assert second["success"] is True, second["error"]
        assert executor._proc is proc
    finally:
        asyncio.run(executor.close())


@pytest.mark.asyncio
async def test_sandbox_recovers_after_process_killed():
    executor = IndicatorExecutor(timeout=30)
    try:
        assert (await executor.execute(_NORMAL_CODE, [], use_mock=True))["success"] is True
        proc = executor._proc
        assert proc is not None
        # 子进程归后台沙箱 loop 所有，kill/wait 也必须在该 loop 上等待。
        future = asyncio.run_coroutine_threadsafe(executor._discard_proc(kill=True), _get_sandbox_loop())
        await asyncio.wrap_future(future)
        assert proc.returncode is not None
        # 下次执行应自动拉起新进程，而不是复用坏句柄
        result = await executor.execute(_NORMAL_CODE, [], use_mock=True)
        assert result["success"] is True, result["error"]
    finally:
        await executor.close()
