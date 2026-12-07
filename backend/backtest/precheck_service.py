"""
数据预检服务

集中承载回测前数据可用性检查的业务逻辑。按 candle_type 分发：
- stock: A 股预检，查 MarketDataDataset + 交易日历 + 公司行为覆盖
- 其余: 加密/通用预检，调 BacktestDataProvider.check_data_availability

路由层只做参数接收、HTTP 状态码和异常映射；本模块不依赖 FastAPI。
"""

from __future__ import annotations

from typing import Any

from instrument_ids import InstrumentId, to_raw_symbol
from utils.db_session import get_db_session  # stock 分支经 profile 参数复用本模块 patch 点


class PrecheckService:
    """回测前数据预检服务。"""

    # ------------------------------------------------------------------ 公开入口

    def precheck(
        self,
        *,
        instrument_ids: list[str] | None,
        raw_symbols: list[str] | None,
        intervals: list[str],
        candle_type: str,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> dict[str, Any]:
        """根据 candle_type 分发到对应预检分支。

        Args:
            instrument_ids: 完整 instrument_id 列表（与 raw_symbols 二选一，stock 分支必需）
            raw_symbols: raw symbol 列表（加密/通用分支可选入口）
            intervals: K 线周期列表，如 ["1d", "1h"]
            candle_type: "spot" / "future" / "stock"
            start_date: A 股预检请求开始日（ISO 日期 / 时间）
            end_date: A 股预检请求结束日（ISO 日期 / 时间）

        Returns:
            {"all_available": bool, "missing": [...], "available": [...]}

        Raises:
            ValueError: 参数非法（交给路由层转 HTTP 4xx）
            RuntimeError: 外部依赖或数据异常（交给路由层转 HTTP 5xx）
        """
        if candle_type == "stock":
            if not instrument_ids:
                raise ValueError("A 股预检必须提供完整 instrument_ids")
            # 从完整 ID 的 venue 解析市场 profile（预检请求可能不带 venue）；
            # 所有标的必须属于同一市场，避免把不同市场拼进一次日历/数据集查询。
            from market.base import profile_for_instrument
            from market.cn_a.profile import CN_A_PROFILE  # 触发注册

            profile = profile_for_instrument(instrument_ids[0])
            for instrument_id in instrument_ids[1:]:
                if profile_for_instrument(instrument_id).market != profile.market:
                    raise ValueError("同一批证券预检标的必须属于同一市场")
            return profile.precheck(
                instrument_ids=instrument_ids,
                intervals=intervals,
                start_date=start_date,
                end_date=end_date,
                session_factory=get_db_session,
            )
        return self._check_default(
            instrument_ids=instrument_ids,
            raw_symbols=raw_symbols,
            intervals=intervals,
            candle_type=candle_type,
        )

    # -------------------------------------------------------- 加密/通用预检

    def _check_default(
        self,
        *,
        instrument_ids: list[str] | None,
        raw_symbols: list[str] | None,
        intervals: list[str],
        candle_type: str,
    ) -> dict[str, Any]:
        """加密/通用预检：参数转换后调 BacktestDataProvider.check_data_availability。"""
        from .data_provider import BacktestDataProvider

        if bool(instrument_ids) == bool(raw_symbols):
            raise ValueError("instrument_ids 与 raw_symbols 必须且只能提供一个")

        if instrument_ids:
            try:
                id_list = [str(InstrumentId(s)) for s in instrument_ids]
                symbols_to_check = [to_raw_symbol(value) for value in id_list]
            except ValueError as exc:
                raise ValueError(f"instrument_ids 非法: {exc}") from exc
        else:
            # raw_symbols 仅用于因子/研究等尚未形成统一身份的行情预检，不做 venue 猜测。
            symbols_to_check = list(raw_symbols or [])

        if len(set(symbols_to_check)) != len(symbols_to_check):
            raise ValueError("预检列表包含同 raw symbol 的重复标的")

        if not symbols_to_check or not intervals:
            return {"all_available": True, "missing": [], "available": []}

        provider = BacktestDataProvider()
        return provider.check_data_availability(
            symbols=symbols_to_check,
            timeframes=intervals,
            candle_type=candle_type,
        )
