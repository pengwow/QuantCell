"""
数据预检服务

集中承载回测前数据可用性检查的业务逻辑。按 candle_type 分发：
- stock: A 股预检，查 MarketDataDataset + 交易日历 + 公司行为覆盖
- 其余: 加密/通用预检，调 BacktestDataProvider.check_data_availability

路由层只做参数接收、HTTP 状态码和异常映射；本模块不依赖 FastAPI。
"""

from __future__ import annotations

from typing import Any

from collector.db.models import MarketDataDataset
from instrument_ids import InstrumentId, to_raw_symbol
from market.cn_a.share import cn_a_share_spec
from utils.db_session import get_db_session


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
            return self._check_cn_a(
                instrument_ids=instrument_ids,
                intervals=intervals,
                start_date=start_date,
                end_date=end_date,
            )
        return self._check_default(
            instrument_ids=instrument_ids,
            raw_symbols=raw_symbols,
            intervals=intervals,
            candle_type=candle_type,
        )

    # -------------------------------------------------------- A 股预检

    def _check_cn_a(
        self,
        *,
        instrument_ids: list[str] | None,
        intervals: list[str],
        start_date: str | None,
        end_date: str | None,
    ) -> dict[str, Any]:
        """A 股预检：查专用 MarketDataDataset 表 + 交易日历覆盖。

        不查加密 Parquet：即使存在同名 600000 文件，也不是本轮授权的数据集。
        传入日期时必须核对下载区间是否覆盖本次请求，否则"曾下载过一小段"
        会被误报为 all_available=true。
        """
        # 函数内 import：该分支仅 A 股预检进入；market 层依赖 pandas/akshare
        # 重依赖，避免 service 模块加载时就拉起。
        from market.cn_a.akshare_provider import fetch_cn_trading_calendar
        from market.cn_a.data import ns_to_cn_date
        from market.cn_a.gate import (
            CnDataGateError,
            load_cn_trading_calendar,
            strict_cn_date,
        )

        if not instrument_ids:
            raise ValueError("A 股预检必须提供完整 instrument_ids")

        required_days: list[str] | None = None
        if start_date or end_date:
            try:
                if not start_date or not end_date:
                    raise CnDataGateError("A 股预检必须同时提供 start_date 和 end_date")
                start_day = strict_cn_date(start_date, field="预检开始日", raw_symbol="A 股")
                end_day = strict_cn_date(end_date, field="预检结束日", raw_symbol="A 股")
                if start_day > end_day:
                    raise CnDataGateError(f"预检开始日 {start_day} 不能晚于结束日 {end_day}")
            except CnDataGateError as exc:
                raise ValueError(str(exc)) from exc

            calendar = load_cn_trading_calendar(fetch_cn_trading_calendar())
            if not calendar.covers(start_day, end_day):
                raise ValueError(
                    f"交易日历未覆盖请求区间 {start_day} ~ {end_day}（可用范围 {calendar.first} ~ {calendar.last}）"
                )
            required_days = calendar.trade_days_between(start_day, end_day)
            if not required_days:
                raise ValueError(f"请求区间 {start_day} ~ {end_day} 内没有交易日")

        available: list[dict] = []
        missing: list[dict] = []
        with get_db_session() as db:
            for instrument_id in instrument_ids:
                spec = cn_a_share_spec(instrument_id)
                datasets = (
                    db.query(MarketDataDataset)
                    .filter_by(
                        instrument_id=spec.instrument_id,
                        source="akshare_tx",
                        data_type="kline",
                        interval="1d",
                        adjust="raw",
                    )
                    .all()
                )
                dataset = datasets[0] if len(datasets) == 1 else None
                item = {"symbol": spec.raw_symbol, "venue": spec.venue, "interval": "1d"}
                # 零条或重复绑定都不算可用；重复绑定留给引擎门禁明确拒绝。
                covered = dataset is not None
                if covered and required_days is not None:
                    if dataset.start_ts is None or dataset.end_ts is None:
                        covered = False
                    else:
                        covered = (
                            ns_to_cn_date(dataset.start_ts) <= required_days[0]
                            and ns_to_cn_date(dataset.end_ts) >= required_days[-1]
                        )
                    if not covered:
                        item["requested_start"] = required_days[0]
                        item["requested_end"] = required_days[-1]
                (available if covered else missing).append(item)

        return {
            "all_available": not missing,
            "missing": [
                {**item, "expected_path": f"stock/{item.get('venue', '')}/klines/1d/{item['symbol']}.parquet"}
                for item in missing
            ],
            "available": available,
        }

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
