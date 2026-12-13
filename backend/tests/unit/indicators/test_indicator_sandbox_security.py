"""指标执行前 AST 安全门禁：已知进程内逃逸链必须在 exec 前被拒绝。"""

import pandas as pd
import pytest

from indicators.executor import IndicatorExecutionError, IndicatorExecutor, validate_indicator_ast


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


@pytest.mark.asyncio
async def test_execute_blocks_escape_before_runtime():
    executor = IndicatorExecutor(timeout=2)
    result = await executor.execute(
        code="output = {'plots': [], 'signals': [], 'x': object.__subclasses__()}",
        kline_data=[],
        mock_df=pd.DataFrame({"close": [1.0, 2.0]}),
        use_mock=True,
    )
    assert result["success"] is False
    assert "双下划线" in result["error"] or "object" in result["error"]
