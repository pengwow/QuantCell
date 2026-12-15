"""
结果格式化服务模块（基于 axond 体系）

负责将回测引擎的原始结果转换为QuantCell标准格式，
包括单品种和多品种场景的结果格式化、绩效指标计算等。
支持 axond 回测引擎和事件驱动引擎的结果格式化。

作者: QuantCell Team
版本: 2.0.0
日期: 2026-06-29
"""

from datetime import UTC, datetime
from typing import Any

from backtest import derived_metrics, robustness
from utils.logger import LogType, get_logger

# 获取模块日志器
logger = get_logger(__name__, LogType.APPLICATION)


def _normalize_rejection_reasons(value: Any) -> dict[str, int]:
    """只接受非负整数计数；旧结果或缺字段统一为空映射。"""
    if not isinstance(value, dict):
        return {}
    reasons: dict[str, int] = {}
    for reason, count in value.items():
        try:
            normalized = int(count)
        except (TypeError, ValueError):
            continue
        if normalized > 0:
            reasons[str(reason)] = normalized
    return dict(sorted(reasons.items()))


class ResultFormatterService:
    """
    回测结果格式化服务

    提供统一的结果格式化接口，支持：
    - 单品种事件驱动结果格式化
    - 多品种事件驱动结果格式化
    - 时间周期转换
    - 绩效指标计算

    使用示例：
        formatted = ResultFormatterService.format_event_results(
            results=raw_results,
            instrument_id="BTCUSDT.BINANCE",
            timeframe="1h",
            strategy_name="sma_cross"
        )
    """

    @staticmethod
    def convert_timeframe_to_event(timeframe: str) -> str:
        """
        将时间周期转换为事件驱动引擎格式

        Args:
            timeframe: 时间周期字符串（如 1h, 15m, 1d）

        Returns:
            str: 事件驱动引擎格式（如 1-HOUR, 15-MINUTE, 1-DAY）
        """
        mapping = {
            "1m": "1-MINUTE",
            "3m": "3-MINUTE",
            "5m": "5-MINUTE",
            "15m": "15-MINUTE",
            "30m": "30-MINUTE",
            "1h": "1-HOUR",
            "2h": "2-HOUR",
            "4h": "4-HOUR",
            "6h": "6-HOUR",
            "8h": "8-HOUR",
            "12h": "12-HOUR",
            "1d": "1-DAY",
            "3d": "3-DAY",
            "1w": "1-WEEK",
            "1M": "1-MONTH",
        }

        return mapping.get(timeframe, "1-HOUR")

    @staticmethod
    def format_event_results(results: dict, instrument_id: str, timeframe: str, strategy_name: str) -> dict:
        """格式化事件驱动回测结果（单标的），使用完整 instrument_id。

        Args:
            results: 事件驱动回测原始结果
            instrument_id: 统一标的 ID
            timeframe: 时间周期
            strategy_name: 策略名称

        Returns:
            dict: 格式化的回测结果
        """
        key = f"{instrument_id}_{timeframe}"

        formatted = {
            key: {
                "instrument_id": instrument_id,
                "timeframe": timeframe,
                "metrics": results.get("metrics", {}),
                "trades": results.get("trades", []),
                "positions": results.get("positions", []),
                "equity_curve": results.get("equity_curve", []),
            }
        }

        # 添加全局账户信息
        formatted["account"] = results.get("account", {})

        # 添加投资组合汇总（单品种时与品种结果相同）
        formatted["portfolio"] = {
            "metrics": results.get("metrics", {}),
            "trades": results.get("trades", []),
            "equity_curve": results.get("equity_curve", []),
        }

        # 添加元数据
        now = datetime.now()
        formatted["_meta"] = {
            "engine": "event",
            "strategy": strategy_name,
            "timestamp": int(now.timestamp()),
            "formatted_time": now.strftime("%Y-%m-%d %H:%M:%S"),
        }

        return formatted

    @staticmethod
    def format_event_results_multi(
        results: dict,
        instrument_ids: list[str],
        timeframe: str,
        strategy_name: str,
        instruments: dict,
    ) -> dict:
        """格式化多标的事件驱动结果，按完整 instrument_id 过滤成交和持仓。

        Args:
            results: 事件驱动回测原始结果
            instrument_ids: 完整标的 ID 列表
            timeframe: 时间周期
            strategy_name: 策略名称
            instruments: Instrument映射

        Returns:
            dict: 格式化的多品种回测结果
        """
        formatted = {}

        # ✅ 从正确的位置提取全局数据
        all_trades = results.get("trades", [])  # 来自 _process_results()
        all_positions = results.get("positions", [])  # 来自 _process_results()
        account = results.get("account", {})  # 账户信息
        global_metrics = results.get("metrics", {})  # 全局指标
        equity_curve = results.get("equity_curve", [])  # 权益曲线

        logger.info(f"[format_event_results_multi] 开始格式化，共 {len(instrument_ids)} 个标的")
        logger.info(f"[format_event_results_multi] 总交易数: {len(all_trades)}, 总持仓数: {len(all_positions)}")

        # 为每个标的提取单独结果
        for instrument_id in instrument_ids:
            key = f"{instrument_id}_{timeframe}"
            instrument_trades = [
                trade for trade in all_trades if isinstance(trade, dict) and trade.get("instrument_id") == instrument_id
            ]
            instrument_positions = [
                position
                for position in all_positions
                if isinstance(position, dict) and position.get("instrument_id") == instrument_id
            ]
            logger.debug(f"[{key}] 过滤结果: trades={len(instrument_trades)}, positions={len(instrument_positions)}")
            instrument_metrics = ResultFormatterService.calculate_symbol_metrics(
                trades=instrument_trades, positions=instrument_positions, account=account
            )
            instrument_equity_curve = ResultFormatterService._extract_symbol_equity_curve(
                global_equity_curve=equity_curve,
                symbol=instrument_id,
                positions=instrument_positions,
            )
            formatted[key] = {
                "instrument_id": instrument_id,
                "timeframe": timeframe,
                "metrics": instrument_metrics,
                "trades": instrument_trades,
                "positions": instrument_positions,
                "equity_curve": instrument_equity_curve,
            }

        # 添加全局账户信息
        formatted["account"] = account

        # 添加投资组合汇总（包含所有品种的数据）
        formatted["portfolio"] = {
            "metrics": global_metrics,  # 使用全局计算的指标
            "trades": all_trades,  # 所有交易
            "positions": all_positions,  # 所有持仓
            "equity_curve": equity_curve,  # 全局权益曲线
        }

        # 添加元数据
        now = datetime.now()
        formatted["_meta"] = {
            "engine": "event",
            "strategy": strategy_name,
            "instrument_count": len(instrument_ids),
            "timestamp": int(now.timestamp()),
            "formatted_time": now.strftime("%Y-%m-%d %H:%M:%S"),
        }

        logger.info(f"[ResultFormatterService] 多标的结果格式化完成，共 {len(instrument_ids)} 个标的")

        return formatted

    @staticmethod
    def _extract_symbol_equity_curve(global_equity_curve: list[dict], symbol: str, positions: list[dict]) -> list[dict]:
        """
        提取单个品种的权益曲线

        如果无法按品种分离，则返回全局权益曲线（因为所有品种共享同一账户）

        Args:
            global_equity_curve: 全局权益曲线
            symbol: 品种名称
            positions: 该品种的持仓列表

        Returns:
            List[Dict]: 权益曲线数据
        """
        # 当前实现：返回全局权益曲线
        # TODO: 未来可以基于持仓价值变化计算每个品种的贡献
        return global_equity_curve

    @staticmethod
    def calculate_symbol_metrics(trades, positions, account):
        """
        计算单品种绩效指标（支持字典和对象两种格式）

        Args:
            trades: 交易记录列表（字典或对象）
            positions: 持仓记录列表
            account: 账户信息（字典或对象）

        Returns:
            dict: 绩效指标字典
        """

        # ✅ 辅助函数：安全获取属性/键值（支持 dict 和 object）
        def get_attr_or_get(obj, attr, default=0):
            """安全获取属性值，兼容字典和对象"""
            if isinstance(obj, dict):
                return obj.get(attr, default)
            else:
                return getattr(obj, attr, default)

        metrics = {}

        try:
            if not trades or len(trades) == 0:
                return {
                    "total_return": 0.0,
                    "total_trades": 0,
                    "win_rate": 0.0,
                    "profit_factor": 0.0,
                    "max_drawdown": 0.0,
                    "sharpe_ratio": 0.0,
                    "total_pnl": 0.0,
                }

            # ✅ 使用安全的属性访问方法
            total_pnl = sum(get_attr_or_get(t, "pnl", get_attr_or_get(t, "realized_pnl", 0)) for t in trades)
            winning_trades = [t for t in trades if (get_attr_or_get(t, "pnl", 0) > 0)]
            losing_trades = [t for t in trades if (get_attr_or_get(t, "pnl", 0) <= 0)]

            win_rate = len(winning_trades) / len(trades) * 100 if trades else 0

            total_wins = sum(get_attr_or_get(t, "pnl", 0) for t in winning_trades)
            total_losses = abs(sum(get_attr_or_get(t, "pnl", 0) for t in losing_trades))
            profit_factor = total_wins / total_losses if total_losses > 0 else float("inf")

            # ✅ 使用安全的属性访问方法
            initial_balance = get_attr_or_get(
                account,
                "starting_balance",
                get_attr_or_get(account, "initial_balance", 10000),
            )
            final_balance = get_attr_or_get(account, "balance", initial_balance) + total_pnl
            total_return = ((final_balance - initial_balance) / initial_balance) * 100

            metrics = {
                "total_return": round(total_return, 2),
                "total_pnl": round(total_pnl, 8),  # PnL保留8位精度
                "total_trades": len(trades),
                "winning_trades": len(winning_trades),
                "losing_trades": len(losing_trades),
                "win_rate": round(win_rate, 2),
                "profit_factor": round(profit_factor, 4),  # 盈亏比保留4位
            }

        except Exception as e:
            logger.warning(f"[ResultFormatterService] 计算单品种指标失败: {e}")

        return metrics

    @staticmethod
    def calculate_portfolio_metrics(trades, positions, equity_curve, instrument_ids, account):
        """
        计算组合级别绩效指标

        Args:
            trades: 所有交易记录
            positions: 所有持仓记录
            equity_curve: 权益曲线数据
            instrument_ids: 统一标的 ID 列表
            account: 账户信息

        Returns:
            dict: 组合级别绩效指标
        """
        from statistics import mean

        metrics = {}

        try:
            if not trades or len(trades) == 0:
                return {
                    "total_return": 0.0,
                    "total_trades": 0,
                    "win_rate": 0.0,
                    "avg_trade_return": 0.0,
                    "max_drawdown": 0.0,
                    "sharpe_ratio": 0.0,
                }

            total_pnl = sum(getattr(t, "pnl", getattr(t, "realized_pnl", 0)) for t in trades)
            winning_trades = [t for t in trades if (getattr(t, "pnl", 0) > 0)]
            losing_trades = [t for t in trades if (getattr(t, "pnl", 0) <= 0)]

            win_rate = len(winning_trades) / len(trades) * 100 if trades else 0

            trade_returns = [getattr(t, "pnl", 0) for t in trades]
            avg_trade = mean(trade_returns) if trade_returns else 0

            total_wins = sum(getattr(t, "pnl", 0) for t in winning_trades)
            total_losses = abs(sum(getattr(t, "pnl", 0) for t in losing_trades))
            profit_factor = total_wins / total_losses if total_losses > 0 else float("inf")

            initial_balance = getattr(account, "starting_balance", 10000)
            final_balance = getattr(account, "balance", initial_balance) + total_pnl
            total_return = ((final_balance - initial_balance) / initial_balance) * 100

            # 计算最大回撤
            max_drawdown = 0.0
            if equity_curve and len(equity_curve) > 1:
                peak = equity_curve[0].get("equity", initial_balance)
                for eq in equity_curve[1:]:
                    eq_val = eq.get("equity", 0)
                    if eq_val > peak:
                        peak = eq_val
                    drawdown = (peak - eq_val) / peak * 100 if peak > 0 else 0
                    if drawdown > max_drawdown:
                        max_drawdown = drawdown

            # 计算夏普比率（简化版）
            sharpe_ratio = 0.0
            if trade_returns and len(trade_returns) > 1:
                avg_return = mean(trade_returns)
                std_return = (sum((x - avg_return) ** 2 for x in trade_returns) / (len(trade_returns) - 1)) ** 0.5
                if std_return > 0:
                    risk_free_rate = 0.02 / 252  # 假设年化无风险利率2%，日化
                    sharpe_ratio = (avg_return - risk_free_rate) / std_return

            metrics = {
                "total_return": round(total_return, 2),
                "total_pnl": round(total_pnl, 2),
                "total_trades": len(trades),
                "instrument_count": len(instrument_ids),
                "winning_trades": len(winning_trades),
                "losing_trades": len(losing_trades),
                "win_rate": round(win_rate, 2),
                "avg_trade_return": round(avg_trade, 4),
                "profit_factor": round(profit_factor, 2),
                "max_drawdown": round(max_drawdown, 2),
                "sharpe_ratio": round(sharpe_ratio, 4),
            }

        except Exception as e:
            logger.warning(f"[ResultFormatterService] 计算组合指标失败: {e}")
        return metrics

    @staticmethod
    def format_axon_results(
        results: dict,
        instrument_id: str,
        timeframe: str,
        strategy_name: str,
        engine_to_instrument: dict[str, str] | None = None,
    ) -> dict:
        """格式化 axon 回测结果；结果键与标的字段均使用完整 instrument_id。

        Args:
            results: 引擎结果字典
            instrument_id: 统一标的 ID；组合视图传 PORTFOLIO
            timeframe: 时间周期
            strategy_name: 策略名称

        Returns:
            dict: 格式化的回测结果（与事件驱动格式兼容）
        """
        key = "portfolio" if instrument_id == "PORTFOLIO" else f"{instrument_id}_{timeframe}"

        initial_capital = results.get("initial_capital", 100000.0)
        final_nav = results.get("final_nav", 0.0)
        total_pnl = results.get("total_pnl", 0.0)
        trade_count = results.get("trade_count", 0)
        fills_count = results.get("fills", 0)
        max_dd_pct = results.get("max_drawdown_pct", 0.0)
        win_rate = results.get("win_rate", 0.0)
        sharpe_ratio = results.get("sharpe_ratio", 0.0)
        total_fees = results.get("total_fees", 0.0)
        nav_peak = results.get("nav_peak", initial_capital)
        total_return_pct = ResultFormatterService._calc_return_from_pnl(total_pnl, initial_capital)

        # 保证金模拟字段必须跟着结果走：详情接口只做字段挑选、不重建数据，
        # 这里不带上，强平事件与穿仓损失就永远到不了详情页（旧结果缺字段按契约兜底）
        liquidation_events = ResultFormatterService._normalize_liquidation_events(
            results.get("liquidation_events"), instrument_id, engine_to_instrument
        )
        insurance_fund_loss = float(results.get("insurance_fund_loss") or 0.0)
        price_basis = str(results.get("price_basis") or "close")
        # 生效保证金回显：引擎回填的实际规格 + 强平/缩量统计；旧结果缺键时按契约兜底
        margin_applied = bool(results.get("margin_applied"))
        margin_specs_effective = ResultFormatterService._normalize_margin_specs(
            results.get("margin_specs_effective"), instrument_id, engine_to_instrument
        )
        liquidation_count = int(results.get("liquidation_count") or 0)
        # 旧结果只有事件列表、没有计数键：用事件条数兜底，避免「有强平记录却显示 0 次」
        if liquidation_count == 0 and liquidation_events:
            liquidation_count = len(liquidation_events)
        shortfall_count = int(results.get("shortfall_count") or 0)

        # 计算额外指标
        trades = [
            {**trade, "instrument_id": trade.get("instrument_id") or instrument_id}
            if isinstance(trade, dict)
            else trade
            for trade in results.get("trades", [])
        ]
        fills_detail = ResultFormatterService._normalize_engine_rows(
            results.get("fills_detail", []), instrument_id, engine_to_instrument
        )
        positions = ResultFormatterService._normalize_engine_rows(
            results.get("positions", []), instrument_id, engine_to_instrument
        )

        # 派生指标：此前 8 项写死 0，改用落盘数据就地计算（口径/归属见 spec §7）
        equity_curve_input = results.get("equity_curve", [])
        data_start_ns = int(results.get("data_start_ns", 0) or 0)
        data_end_ns = int(results.get("data_end_ns", 0) or 0)
        periods = derived_metrics.periods_per_year(timeframe)
        avg_drawdown_value = derived_metrics.avg_drawdown_pct(equity_curve_input)
        volatility_value = derived_metrics.annualized_volatility_pct(equity_curve_input, periods)
        sqn_value = derived_metrics.sqn(trades)
        kelly_value = derived_metrics.kelly_fraction(trades)
        exposure_value = derived_metrics.exposure_time_pct(trades, data_start_ns, data_end_ns)
        duration_days_value = derived_metrics.duration_days(data_start_ns, data_end_ns)
        avg_trade_hours, max_trade_hours = derived_metrics.trade_duration_hours(trades)
        # Deflated Sharpe（P1-04）：按年分段试验口径直调内核 DSR；不足两个有效年段
        # 或内核缺位时为 None（不降级为伪值），展示层显示"—"
        robustness_value = robustness.deflated_sharpe(robustness.yearly_sharpes(equity_curve_input))
        # P1-05 稳健性组：block bootstrap 置信区间 + 成本压力曲线 + PBO（组合级注入）+ 评级。
        # pbo 由 engine_service 在多品种独立资金池下注入 results["robustness_pbo"]，
        # 单品种/共享资金池保持 None（没有品种间比较对象）
        sharpe_ci = robustness.block_bootstrap_sharpe(robustness.log_returns(equity_curve_input))
        cost_curve = robustness.cost_stress(equity_curve_input, trades)
        pbo_value = results.get("robustness_pbo")
        grade = robustness.robustness_grade({"deflated_sharpe": robustness_value, "pbo": pbo_value})
        cagr_value = derived_metrics.annualized_return_pct(total_return_pct, data_start_ns, data_end_ns)

        winning_trades = len([t for t in trades if isinstance(t, dict) and t.get("PnL", t.get("pnl", 0)) > 0])
        losing_trades = trade_count - winning_trades if trade_count > 0 else 0
        total_wins = sum(
            t.get("PnL", t.get("pnl", 0)) for t in trades if isinstance(t, dict) and t.get("PnL", t.get("pnl", 0)) > 0
        )
        total_losses = abs(
            sum(
                t.get("PnL", t.get("pnl", 0))
                for t in trades
                if isinstance(t, dict) and t.get("PnL", t.get("pnl", 0)) <= 0
            )
        )
        profit_factor = total_wins / total_losses if total_losses > 0 else (float("inf") if total_wins > 0 else 0.0)

        # 构建 metrics 数组（前端期望格式：[{name, key, value, description, type}]）
        metrics_list = [
            {
                "name": "总收益率",
                "key": "total_return",
                "value": total_return_pct,
                "description": "总收益率",
                "type": "percentage",
            },
            {
                "name": "年化收益率",
                "key": "cagr",
                "value": cagr_value,
                "description": "年化收益率（按数据时间范围复利年化）",
                "type": "percentage",
            },
            {
                "name": "夏普比率",
                "key": "sharpe_ratio",
                "value": round(sharpe_ratio, 4),
                "description": "夏普比率",
                "type": "number",
            },
            {
                "name": "最大回撤",
                "key": "max_drawdown",
                "value": round(max_dd_pct, 2),
                "description": "最大回撤百分比",
                "type": "percentage",
            },
            {
                "name": "胜率",
                "key": "win_rate",
                "value": round(win_rate, 2),
                "description": "胜率",
                "type": "percentage",
            },
            {
                "name": "盈亏比",
                "key": "profit_factor",
                "value": round(profit_factor, 4) if profit_factor != float("inf") else 999.99,
                "description": "盈亏比",
                "type": "number",
            },
            {
                "name": "交易次数",
                "key": "total_trades",
                "value": fills_count,
                "description": "总成交笔数(开仓+平仓)",
                "type": "number",
            },
            {
                "name": "盈利交易",
                "key": "winning_trades",
                "value": winning_trades,
                "description": "盈利交易数",
                "type": "number",
            },
            {
                "name": "亏损交易",
                "key": "losing_trades",
                "value": losing_trades,
                "description": "亏损交易数",
                "type": "number",
            },
            {
                "name": "总盈亏",
                "key": "total_pnl",
                "value": round(total_pnl, 2),
                "description": "总盈亏",
                "type": "number",
            },
            {
                "name": "初始权益",
                "key": "initial_equity",
                "value": initial_capital,
                "description": "初始权益",
                "type": "number",
            },
            {
                "name": "最终权益",
                "key": "final_equity",
                "value": final_nav,
                "description": "最终权益",
                "type": "number",
            },
            {
                "name": "权益峰值",
                "key": "equity_peak",
                "value": nav_peak,
                "description": "权益峰值",
                "type": "number",
            },
            {
                "name": "索提诺比率",
                "key": "sortino_ratio",
                "value": 0.0,
                "description": "索提诺比率（待计算）",
                "type": "number",
            },
            {
                "name": "卡尔马比率",
                "key": "calmar_ratio",
                "value": round((total_return_pct / max_dd_pct), 4) if max_dd_pct > 0 else 0.0,
                "description": "卡尔马比率",
                "type": "number",
            },
            {
                "name": "平均回撤",
                "key": "avg_drawdown",
                "value": avg_drawdown_value,
                "description": "平均回撤",
                "type": "percentage",
            },
            {
                "name": "年化波动率",
                "key": "volatility",
                "value": volatility_value,
                "description": "年化波动率（逐 bar log 收益年化）",
                "type": "percentage",
            },
            {
                "name": "期望收益",
                "key": "expectancy",
                "value": round(total_pnl / trade_count, 4) if trade_count > 0 else 0.0,
                "description": "每笔期望收益",
                "type": "number",
            },
            {
                "name": "平均交易",
                "key": "avg_trade",
                "value": round(total_return_pct / trade_count, 4) if trade_count > 0 else 0.0,
                "description": "平均交易收益率",
                "type": "percentage",
            },
            {
                "name": "最佳交易",
                "key": "best_trade",
                "value": round(
                    max(
                        (
                            t.get("PnL", t.get("pnl", 0))
                            / (
                                t.get("EntryPrice", t.get("entry_price", 1))
                                * t.get("Size", t.get("quantity", t.get("size", 1)))
                            )
                            * 100
                            for t in trades
                            if isinstance(t, dict)
                        ),
                        default=0.0,
                    ),
                    2,
                ),
                "description": "最佳交易收益率",
                "type": "percentage",
            },
            {
                "name": "最差交易",
                "key": "worst_trade",
                "value": round(
                    min(
                        (
                            t.get("PnL", t.get("pnl", 0))
                            / (
                                t.get("EntryPrice", t.get("entry_price", 1))
                                * t.get("Size", t.get("quantity", t.get("size", 1)))
                            )
                            * 100
                            for t in trades
                            if isinstance(t, dict)
                        ),
                        default=0.0,
                    ),
                    2,
                ),
                "description": "最差交易收益率",
                "type": "percentage",
            },
            {
                "name": "总手续费",
                "key": "total_commission",
                "value": round(total_fees, 2),
                "description": "总手续费",
                "type": "number",
            },
            {
                "name": "阿尔法",
                "key": "alpha",
                "value": 0.0,
                "description": "阿尔法（待计算）",
                "type": "number",
            },
            {
                "name": "贝塔",
                "key": "beta",
                "value": 0.0,
                "description": "贝塔（待计算）",
                "type": "number",
            },
            {
                "name": "SQN",
                "key": "sqn",
                "value": sqn_value,
                "description": "系统质量数",
                "type": "number",
            },
            {
                "name": "凯利准则",
                "key": "kelly_criterion",
                "value": kelly_value,
                "description": "凯利准则",
                "type": "number",
            },
            {
                "name": "暴露时间",
                "key": "exposure_time",
                "value": exposure_value,
                "description": "暴露时间",
                "type": "percentage",
            },
            {
                "name": "回测天数",
                "key": "duration_days",
                "value": duration_days_value,
                "description": "回测天数",
                "type": "number",
            },
            {
                "name": "平均持仓时间",
                "key": "avg_trade_duration_hours",
                "value": avg_trade_hours,
                "description": "平均持仓时间（小时）",
                "type": "number",
            },
            {
                "name": "最长持仓时间",
                "key": "max_trade_duration_hours",
                "value": max_trade_hours,
                "description": "最长持仓时间（小时）",
                "type": "number",
            },
            {
                "name": "Deflated Sharpe",
                "key": "deflated_sharpe",
                "value": round(robustness_value, 4) if robustness_value is not None else None,
                "description": "缩水夏普比率（按年分段试验剔除运气成分；None=不足两个有效年段或内核缺位）",
                "type": "number",
            },
            {
                "name": "PBO 过拟合概率",
                "key": "pbo",
                "value": round(pbo_value, 4) if pbo_value is not None else None,
                "description": "CSCV 回测过拟合概率（0~1，越低越好；多品种独立资金池下的品种间比较。None=品种数不足或资金池共享）",
                "type": "number",
            },
            {
                "name": "稳健性评级",
                "key": "robustness_grade",
                "value": grade,
                "description": "A=PBO<0.30 且 DSR>0；B=PBO<0.45 或 DSR>-0.5；其余 C",
                "type": "string",
            },
        ]

        # 逐笔对账：未被任何 round-trip 引用的悬空 fill（开仓未平仓）。指标卡 fills
        # 计数 = Σ回合内 fill + Σ悬空 fill，数据齐了详情页才能完整对账；否则
        # "指标卡 4 笔、回合表只展开出 2 笔"的缺口无处可解释。
        # 入参有两种 fill 契约，字段取值需兼容：
        # - Rust 引擎原始字段：timestamp_ns(纳秒) / taker_side("Buy"/"Sell")
        # - RL 链预格式化 fill_rows：timestamp(秒) / side(小写) / 自带 formatted_time
        fills_detail_raw = fills_detail or []
        used_fill_ids = {f.get("fill_id") for rt in trades for f in (rt.get("fills") or [])}

        def _unclosed_time(fd: dict) -> tuple[int, str]:
            """归一悬空 fill 的时间：优先直接复用预格式化值，避免双契约下重复换算。"""
            pre = fd.get("formatted_time")
            if pre:
                return int(fd.get("timestamp") or 0), str(pre)
            ts_sec = int(fd.get("timestamp_ns") or 0) // 1_000_000_000
            return ts_sec, datetime.fromtimestamp(ts_sec, tz=UTC).strftime("%Y-%m-%d %H:%M:%S")

        unclosed_fills = []
        for fd in fills_detail_raw:
            if fd.get("fill_id") in used_fill_ids:
                continue
            ts_sec, fmt = _unclosed_time(fd)
            unclosed_fills.append(
                {
                    "fill_id": fd.get("fill_id"),
                    "instrument_id": fd.get("instrument_id") or instrument_id,
                    # 悬空 fill 只可能是开仓方向（平仓 fill 必然落在某个回合里）
                    "side": str(fd.get("taker_side") or fd.get("side") or "").lower(),
                    "offset": "open",
                    "price": float(fd.get("price") or 0.0),
                    "quantity": float(fd.get("quantity") or 0.0),
                    "timestamp": ts_sec,
                    "formatted_time": fmt,
                    "status": "filled",
                }
            )

        # 证券/期货元数据：新结果用 market_metadata，旧 A 股结果用 cn_a_metadata。
        _market_meta = results.get("market_metadata") or results.get("cn_a_metadata")
        _futures_report = results.get("futures")
        rejection_reasons = _normalize_rejection_reasons(results.get("orders_rejected_by_reason"))
        formatted = {
            key: {
                "instrument_id": instrument_id,
                "timeframe": timeframe,
                "metrics": metrics_list,
                "trades": trades,
                # 逐笔成交明细（fill 粒度）：round-trip trades 天然稀疏（如 RL 目标
                # 仓位策略持仓长期不归零）时由详情页兜底展示；缺省空时前端不渲染
                "fills_detail": fills_detail,
                "unclosed_fills": unclosed_fills,
                "positions": positions,
                "equity_curve": results.get("equity_curve", []),
                # 清洗后的 K 线（回放页 kline_data 数据源，仅存结果 JSON）
                "klines": results.get("klines", []),
                # 因子分析载荷（仅当回测配置了 factor_names 时存在）
                "factors": results.get("factors", {}),
                # 保证金模拟结果（逐档强平审计视图）
                "liquidation_events": liquidation_events,
                "insurance_fund_loss": insurance_fund_loss,
                "price_basis": price_basis,
                "margin_applied": margin_applied,
                "margin_specs_effective": margin_specs_effective,
                "liquidation_count": liquidation_count,
                "shortfall_count": shortfall_count,
                # 订单守门可观测性：拒单/撤单计数从引擎 stats 透传到品种条目，
                # 否则保证金守门拒绝在详情页不可见；旧结果缺键兜底 0
                "orders_accepted": int(results.get("orders_accepted") or 0),
                "orders_rejected": int(results.get("orders_rejected") or 0),
                "orders_rejected_by_reason": rejection_reasons,
                "orders_cancelled": int(results.get("orders_cancelled") or 0),
                **({"currency": _market_meta.get("currency")} if _market_meta else {}),
                **({"market_metadata": _market_meta} if _market_meta else {}),
                **({"futures": _futures_report} if _futures_report else {}),
                # 稳健性指标组（P1-04 起；值为 None 表示数据不足或内核缺位）
                "robustness": {
                    "deflated_sharpe": robustness_value,
                    "pbo": pbo_value,
                    "sharpe_ci": sharpe_ci,
                    "cost_curve": cost_curve,
                    "grade": grade,
                },
            }
        }

        # 全局账户信息
        formatted["account"] = {
            "starting_balance": initial_capital,
            **({"currency": _market_meta.get("currency")} if _market_meta else {}),
            "final_nav": final_nav,
            "total_pnl": total_pnl,
            "liquidation_events": liquidation_events,
            "insurance_fund_loss": insurance_fund_loss,
            "price_basis": price_basis,
            "margin_applied": margin_applied,
            "margin_specs_effective": margin_specs_effective,
            "liquidation_count": liquidation_count,
            "shortfall_count": shortfall_count,
            "orders_accepted": int(results.get("orders_accepted") or 0),
            "orders_rejected": int(results.get("orders_rejected") or 0),
            "orders_rejected_by_reason": rejection_reasons,
            "orders_cancelled": int(results.get("orders_cancelled") or 0),
            **({"futures": _futures_report} if _futures_report else {}),
        }

        # 投资组合汇总
        formatted["portfolio"] = {
            "metrics": metrics_list,
            **({"currency": _market_meta.get("currency")} if _market_meta else {}),
            "trades": trades,
            "equity_curve": results.get("equity_curve", []),
            "liquidation_events": liquidation_events,
            "insurance_fund_loss": insurance_fund_loss,
            "price_basis": price_basis,
            "margin_applied": margin_applied,
            "margin_specs_effective": margin_specs_effective,
            "liquidation_count": liquidation_count,
            "shortfall_count": shortfall_count,
            "orders_accepted": int(results.get("orders_accepted") or 0),
            "orders_rejected": int(results.get("orders_rejected") or 0),
            "orders_rejected_by_reason": rejection_reasons,
            "orders_cancelled": int(results.get("orders_cancelled") or 0),
        }

        # 元数据
        now = datetime.now()
        formatted["_meta"] = {
            "engine": "axon",
            "strategy": strategy_name,
            "timestamp": int(now.timestamp()),
            "formatted_time": now.strftime("%Y-%m-%d %H:%M:%S"),
        }

        return formatted

    @staticmethod
    def _normalize_engine_rows(
        rows: Any,
        instrument_id: str,
        engine_to_instrument: dict[str, str] | None = None,
    ) -> list[dict]:
        """把引擎行内旧 Instrument/symbol 字段收敛为完整 instrument_id。

        单标的结果可把缺失身份的行归入当前标的；多标的组合视图必须提供显式
        映射，无法识别的行不得默认归到首个标的，只保留原始行在组合结果中。
        """
        if not isinstance(rows, list):
            return []
        mapping = engine_to_instrument or {}
        normalized: list[dict] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            item = dict(row)
            raw_identity = item.get("instrument_id") or item.get("instrument") or item.get("symbol")
            resolved = ResultFormatterService._resolve_engine_identity(raw_identity, mapping)
            if resolved is None and not mapping and instrument_id != "PORTFOLIO":
                resolved = instrument_id
            if resolved is not None:
                item["instrument_id"] = resolved
                item.pop("symbol", None)
            # 组合聚合若暂时无法归因，保留原始 symbol/instrument 到后续显式
            # 多标的映射阶段；不能在这里删除唯一身份后再按标的过滤。
            normalized.append(item)
        return normalized

    @staticmethod
    def _resolve_engine_identity(value: Any, mapping: dict[str, str]) -> str | None:
        """仅通过本次请求建立的显式映射解析引擎身份，不做包含匹配。"""
        if value is None:
            return None
        if isinstance(value, dict):
            explicit = value.get("instrument_id")
            if explicit and str(explicit) in mapping.values():
                return str(explicit)
            value = value.get("symbol") or (
                f"{value['base']}/{value['quote']}" if value.get("base") and value.get("quote") else None
            )
        elif isinstance(value, (list, tuple)):
            if len(value) >= 3 and all(isinstance(part, str) for part in value[1:3]):
                value = f"{value[1]}/{value[2]}"
            else:
                return None
        if value is None:
            return None
        text = str(value)
        if text in mapping.values():
            return text
        if text in mapping:
            return mapping[text]
        try:
            from vocab import expand_symbol

            return mapping.get(expand_symbol(text))
        except Exception:
            return None

    @staticmethod
    def _normalize_liquidation_events(
        events,
        instrument_id: str,
        engine_to_instrument: dict[str, str] | None = None,
    ) -> list[dict]:
        """强平事件规范化并输出完整 instrument_id，时间戳统一成 int。"""
        rows = ResultFormatterService._normalize_engine_rows(events, instrument_id, engine_to_instrument)
        normalized: list[dict] = []
        for item in rows:
            if item.get("instrument_id") not in {instrument_id, None} and instrument_id != "PORTFOLIO":
                continue
            item = {k: (int(v) if k == "timestamp_ns" and v is not None else v) for k, v in item.items()}
            item.setdefault("timestamp_ns", 0)
            normalized.append(item)
        return normalized

    @staticmethod
    def _normalize_margin_specs(
        specs,
        instrument_id: str,
        engine_to_instrument: dict[str, str] | None = None,
    ) -> list[dict]:
        """生效保证金规格输出完整 instrument_id；非 dict 项丢弃。"""
        rows = ResultFormatterService._normalize_engine_rows(specs, instrument_id, engine_to_instrument)
        return [
            item for item in rows if instrument_id == "PORTFOLIO" or item.get("instrument_id") in {instrument_id, None}
        ]

    @staticmethod
    def _calc_return_from_pnl(total_pnl: float, initial_capital: float) -> float:
        """从 PnL 和初始资金计算回报率（百分比）

        Args:
            total_pnl: 总盈亏
            initial_capital: 初始资金

        Returns:
            float: 回报率（百分比）
        """
        if initial_capital <= 0:
            return 0.0
        return round((total_pnl / initial_capital) * 100.0, 2)
