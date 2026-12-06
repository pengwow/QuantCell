"""策略参数按标的覆盖解析。

合并序：公共 params < 标的覆盖；覆盖值 None/'' 视同未覆盖（与表单空值过滤口径一致）。
覆盖表的键是完整 ``SYMBOL.VENUE``，统一经 ``normalize_instrument_id_key`` 规范化；
不再把 BTCUSDT 展开成 BTC/USDT，避免不同 venue 的同一 raw symbol 共用参数。
"""

from __future__ import annotations

from typing import Any

from instrument_ids import InstrumentId

# 视同「未覆盖」的空值（与前端 cleanStrategyParams 的过滤口径一致）
_EMPTY_OVERRIDES = (None, "")


def normalize_instrument_id_key(instrument_id: str) -> str:
    """返回规范化的完整标的 ID；缺少 venue 的旧值在此明确失败。"""
    return str(InstrumentId(instrument_id))


def resolve_strategy_params(
    base_params: dict[str, Any] | None,
    by_instrument: dict[str, dict[str, Any]] | None,
    instrument_id: str | None,
) -> dict[str, Any]:
    """合并「公共参数 + 标的覆盖」并返回新 dict（不修改入参）。

    - instrument_id 为空 / by_instrument 为空或无该标的 → 返回公共参数副本；
    - 覆盖值 None/'' 不参与合并；
    - 策略 schema 默认值不在本函数职责内（由 preview 注册表 / load_strategy 模板兜底），
      这里只做「公共 < 覆盖」两层，避免出现第二套默认值逻辑。
    """
    merged = dict(base_params or {})
    if not instrument_id or not by_instrument:
        return merged
    # 存储键与查询键都过同一规范化（幂等），但不做 BASE/QUOTE 展开或 raw fallback。
    # ponytail: 每次调用重建规范化映射是 O(n)（n=标的数，通常个位数），合并唯一出口可接受；
    # 标的规模到百级时改为「先直接 get，miss 再规范化扫描」的惰性兜底。
    normalized = {normalize_instrument_id_key(k): v for k, v in by_instrument.items()}
    overrides = normalized.get(normalize_instrument_id_key(instrument_id))
    if not overrides:
        return merged
    for key, value in overrides.items():
        if value not in _EMPTY_OVERRIDES:
            merged[key] = value
    return merged
