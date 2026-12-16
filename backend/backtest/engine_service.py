"""
回测引擎服务模块（基于 axon_quant 体系）

默认回测路径：BaseStrategy → RustStrategyAdapter → axon_quant worker.Kernel
（统一内核，Rust 侧完成撮合编排）；两个回退口：
- engine_config['runner']='legacy'（或旧名 'rust'）→ worker.BacktestRunner（M6 删除）
- engine_config['runner']='python' → BaseStrategy → BacktestLoop →
  axon_quant backtest.BacktestEngine

本模块负责数据加载、因子特征注入与结果格式化，两条引擎路径的编排差异
必须在 Rust 侧复刻（parity 由 tests/unit/backtest/test_rust_runner_parity.py 守护）。
放行的 data_type 见下方 `RUST_RUNNER_DATA_TYPES`（含两个语义边界说明）。

作者: QuantCell Team
版本: 2.0.0
日期: 2026-08-14
"""

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import pairwise
from math import log, sqrt
from typing import Any

import pandas as pd

from backtest import robustness
from backtest.backtest_loop import BacktestLoop, BacktestResult, clean_ohlcv_df
from backtest.margin_specs import build_margin_specs
from backtest.schemas import CffexIfAccountConfig
from backtest.stop_control import BacktestCancelled
from strategy.decision_recording import list_decisions_from_file
from utils.logger import LogType, get_logger

# 获取模块日志器
logger = get_logger(__name__, LogType.APPLICATION)


def _annualized_sharpe_from_nav(nav_curve, periods_per_year: float) -> float:
    """按实际逐 bar NAV 计算对数收益 Sharpe。

    A 股日线每年约 252 个交易日，不能沿用引擎为 15m 加密 bar 写死的 900 秒
    年化因子。少于两个收益或零波动时返回 0，与引擎短样本口径一致。
    """
    values = [float(nav) for _, nav in (nav_curve or []) if float(nav) > 0]
    if len(values) < 2:
        return 0.0
    log_returns = [log(current / previous) for previous, current in pairwise(values)]
    if len(log_returns) < 2:
        return 0.0
    mean = sum(log_returns) / len(log_returns)
    variance = sum((value - mean) ** 2 for value in log_returns) / (len(log_returns) - 1)
    if variance <= 0.0:
        return 0.0
    return mean / sqrt(variance) * sqrt(periods_per_year)


# 逐品种进度回调：参数为 (已完成品种数, 品种总数, 当前开始回测的品种)
# ponytail: 粒度只到品种级，单品种回测在引擎执行期间没有中间进度（需 Rust 引擎支持 bar 级回调）
SymbolProgressCallback = Callable[[int, int, str], None]

# 放行 Rust BacktestRunner 的 data_type：四类适配器（KlineAdapter / TickAdapter /
# OrderBookAdapter / DerivAdapter）已把它们聚合成 bar 形状（大写 OHLCV + int64 纳秒
# timestamp），`clean_ohlcv_df` → `_df_to_rust_bars` 可直接消费。
#
# 两个必须守住的语义边界：
# - `fundingRate` 作为 data_type 是 DerivAdapter 产出的特征列（feature_funding_rate），
#   与 `_build_rust_funding` 的资金费结算通道（仅 futures 且 provider 有费率时生效）
#   不是一回事，二者不得混用，否则双重计费；
# - `bookDepth` / `bookTicker` 聚合出的是 mid-price 合成价，不是可撮合盘口深度。
#
# 不在放行范围：原生 tick / 逐档 book 驱动的撮合（需 Rust L2/L3 + 非 bar 步进编排）。
RUST_RUNNER_DATA_TYPES = frozenset(
    {
        "kline",
        "markPriceKlines",
        "indexPriceKlines",
        "premiumIndexKlines",
        "aggTrades",
        "trades",
        "bookDepth",
        "bookTicker",
        "fundingRate",
        "openInterest",
    }
)

# market → 永续保证金结算方式（spot 无 settle 概念，缺省按 U 本位）
_SWAP_SETTLE_BY_MARKET = {"um": "usd_margin", "cm": "coin_margin"}


def _make_rust_runner(
    *,
    initial_cash: float,
    futures: bool,
    force_liquidate: bool,
    settle: str,
    contract_size: float,
    interval: str | None,
    engine_config: dict | None,
    equity: bool = False,
    sell_extra_fee_rate: float | None = None,
    buy_extra_fee_rate: float | None = None,
    equity_currency: str = "CNY",
    equity_lot_size: float = 100.0,
    equity_t_plus_one: bool = True,
    future_specs: dict[str, dict] | None = None,
):
    """按 engine_config['runner'] 构造 Rust 编排器（单/多品种两条路径共用）。

    - `runner ∈ ("legacy", "rust")` → `worker.BacktestRunner`（旧路径，M6 删除）
    - 其余（默认 `"kernel"`）→ `worker.Kernel`（统一内核）

    `interval` 是真实 K 线周期，内核据此推导 bar 收市时刻（bar.timestamp + interval，
    引擎时钟再回退到 bar 起点，故不影响撮合数值）。为 None 时不传，交给内核默认周期。
    """
    from axon_quant import worker

    if (engine_config or {}).get("runner") in ("legacy", "rust"):
        return worker.BacktestRunner(
            initial_cash=initial_cash,
            futures=futures,
            force_liquidate=force_liquidate,
            settle=settle,
            contract_size=contract_size,
        )
    interval_kwargs = {} if interval is None else {"interval": interval}
    if equity:
        # A 股只走统一 Kernel；legacy BacktestRunner 未实现 T+1/整手，明确拒绝
        if (engine_config or {}).get("runner") in ("legacy", "rust"):
            raise ValueError("A 股回测不支持 runner=legacy/rust（缺少 T+1/整手语义），请使用默认 kernel")
        commission_rate = (engine_config or {}).get("commission_rate")
        if commission_rate is None:
            # A 股佣金未单独配置时回退 commission（而非 Rust 默认 0.001）
            commission_rate = float((engine_config or {}).get("commission", 0.001))
        return worker.Kernel(
            initial_cash=initial_cash,
            futures=False,
            equity=True,
            force_liquidate=force_liquidate,
            interval=interval or "1d",
            fee_rate=float(commission_rate),
            sell_extra_fee_rate=sell_extra_fee_rate,
            buy_extra_fee_rate=buy_extra_fee_rate,
            # equity 规格由调用方从 MarketProfile 透传（cn_a=CNY/100/T+1，us=USD/1/T+0）
            equity_currency=equity_currency,
            equity_lot_size=equity_lot_size,
            equity_t_plus_one=equity_t_plus_one,
        )
    kwargs = dict(
        initial_cash=initial_cash,
        futures=False if future_specs else futures,
        force_liquidate=force_liquidate,
        settle=settle,
        contract_size=contract_size,
        **interval_kwargs,
    )
    if future_specs:
        # 仅 IF 新路径传新参数；旧 wheel/测试替身与 crypto/A 股调用保持原签名。
        kwargs["future_specs"] = future_specs
    return worker.Kernel(**kwargs)


def _margin_value(item: Any, key: str, default: Any = None) -> Any:
    """读取保证金配置，兼容 Pydantic 对象和任务 JSON dict。"""
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def adapter_feature_frame(df: pd.DataFrame) -> pd.DataFrame | None:
    """从适配器输出的 `feature_*` 列派生逐 bar 特征帧（供策略 ctx.features 消费）。

    适配器把特征作为列挂在 data 上（feature_mid_price / feature_spread /
    feature_funding_rate / feature_open_interest* 等），而 `clean_ohlcv_df`
    只保留 timestamp + OHLCV，这些列会被丢弃 —— 因此在清洗前抽出来单独成帧。

    - 列名去掉 `feature_` 前缀（与因子库的命名口径一致，策略里直接读 `mid_price` 等）；
    - 索引对齐 bar 时间戳（data 的 `timestamp` 列，纳秒）。
    拿不到时间列且索引不是 DatetimeIndex 时返回 None：宁可不注入特征，
    也不能把特征错位到别的 bar 上。
    """
    cols = [c for c in df.columns if str(c).lower().startswith("feature_")]
    if not cols:
        return None

    # 用 dict 构帧（列名就地去掉 feature_ 前缀），避免 df[cols] 的分支推断歧义
    out = pd.DataFrame({str(c)[len("feature_") :]: df[c] for c in cols}, index=df.index)

    if "timestamp" in df.columns:
        out.index = pd.to_datetime(df["timestamp"], utc=True)
    elif not isinstance(df.index, pd.DatetimeIndex):
        return None  # 拿不到时间列且索引不是时间索引
    return out


class EventDrivenBacktestService:
    """
    事件驱动回测引擎服务（基于 axond 体系）

    封装事件驱动引擎的完整生命周期管理：
    1. 数据加载（通过 BacktestDataProvider）
    2. 引擎初始化（BacktestEngine）
    3. 数据转换并加载到引擎
    4. 策略加载和实例化
    5. 回测执行
    6. 结果格式化

    使用示例：
        from backtest.data_provider import BacktestDataProvider
        from backtest.engine_service import EventDrivenBacktestService

        provider = BacktestDataProvider()
        service = EventDrivenBacktestService(provider)

        results = service.run_backtest(
            strategy_name="sma_crossover",
            strategy_params={"fast_period": 10},
            instrument_ids=["BTCUSDT.BINANCE"],
            timeframes=["1h"],
            engine_config={"initial_capital": 100000}
        )
    """

    def __init__(self, data_provider):
        """
        初始化引擎服务

        Args:
            data_provider: BacktestDataProvider 实例
        """
        self.provider = data_provider

    @staticmethod
    def _build_raw_instrument_map(instrument_ids: list[str]) -> dict[str, str]:
        """构造 ``normalize_symbol(raw) -> instrument_id`` 的唯一映射。

        本地 K 线和多数因子适配器只有 raw symbol，且没有 venue / instrument_class
        维度。两个完整 ID 若归一化后共用 raw（例如不同交易所，或现货与永续），
        当前数据层无法证明它们来自不同文件，必须显式拒绝而不是静默共用数据。
        """
        from instrument_ids import raw_instrument_map

        return raw_instrument_map(instrument_ids)

    @staticmethod
    def _resolve_loaded_instrument(
        data_key: str,
        timeframes: list[str],
        raw_to_instrument: dict[str, str],
    ) -> tuple[str, str]:
        """从 provider 的 ``{raw_symbol}_{timeframe}`` 键还原完整 ID。

        raw 自身可能含 ``_``（如 BTC_USDT），因此不能直接 rsplit 后把左半段与
        紧缩 raw 比较；只按本次请求的 timeframe 精确去后缀，再用 normalize_symbol
        统一分隔符。无法唯一识别时明确报错，不做包含匹配或首标的 fallback。
        """
        from vocab import normalize_symbol

        matched: set[str] = set()
        for timeframe in timeframes:
            suffix = f"_{timeframe}"
            if data_key.endswith(suffix) and len(data_key) > len(suffix):
                raw_part = data_key[: -len(suffix)]
                instrument_id = raw_to_instrument.get(normalize_symbol(raw_part))
                if instrument_id is not None:
                    matched.add(instrument_id)
        if len(matched) == 1:
            from instrument_ids import to_raw_symbol

            instrument_id = next(iter(matched))
            return instrument_id, to_raw_symbol(instrument_id)
        if len(matched) > 1:
            raise ValueError(f"数据键无法唯一映射 instrument_id: {data_key}")
        raise ValueError(f"无法从数据键识别请求标的: {data_key}（timeframes={timeframes}）")

    @staticmethod
    def _engine_instrument_key(instrument_id: str) -> str:
        """完整 ID → axon 内部路由键。

        股票与加密的身份结构不同：Equity 没有 BASE/QUOTE，Rust 兼容路由键是
        ``{symbol}/{currency}``（A 股 ``600000/CNY``、美股 ``AAPL/USD``）；完整
        ``600000.XSHG`` 仍用于 frames、策略上下文和 API。币种由 venue 对应的
        MarketProfile 推导，不硬编码。这是引擎规格/状态映射的唯一转换点，
        不能把股票丢进加密报价币拆分。
        """
        from instrument_ids import InstrumentId, engine_instrument_key

        # 函数内 import：触发市场 profile 注册并按 venue 取币种，避免硬编码 CNY/USD。
        from market.base import profile_for_venue
        from market.cn_a.profile import CN_A_PROFILE  # 触发注册
        from market.us.profile import US_PROFILE  # 触发注册

        parsed = InstrumentId(instrument_id)
        try:
            profile = profile_for_venue(parsed.venue)
        except ValueError:
            # 非证券 venue（加密/期货）走原有 BASE/QUOTE 拆分。
            return engine_instrument_key(instrument_id)
        return f"{parsed.symbol}/{profile.currency}"

    def _engine_to_instrument_map(self, instrument_ids: list[str]) -> dict[str, str]:
        mapping = {value: value for value in instrument_ids}
        mapping.update({self._engine_instrument_key(value): value for value in instrument_ids})
        return mapping

    @staticmethod
    def _instrument_id_from_engine_value(value: Any, engine_to_instrument: dict[str, str]) -> str | None:
        """把 axon 旧版结构化 Instrument / 新版 instrument_id 精确还原为完整 ID。"""
        if value is None:
            return None
        candidate: Any = value
        if isinstance(value, dict):
            explicit = value.get("instrument_id")
            if explicit:
                text = str(explicit)
                if text in engine_to_instrument.values():
                    return text
                candidate = value.get("symbol") or explicit
            elif value.get("base") and value.get("quote"):
                candidate = f"{value['base']}/{value['quote']}"
            else:
                return None
        elif isinstance(value, (list, tuple)):
            # 旧 PyO3 Instrument 序列形如 [kind, base, quote, ...]；只按固定位置取，
            # 不做字符串包含匹配。新版若只返回单元素 ID，也走标量分支。
            if len(value) >= 3 and all(isinstance(part, str) for part in value[1:3]):
                candidate = f"{value[1]}/{value[2]}"
            elif len(value) == 1:
                candidate = value[0]
            else:
                return None

        text = str(candidate)
        # 新版 axon / 已规范化结果可能直接给完整 instrument_id。
        if text in engine_to_instrument.values():
            return text
        if text in engine_to_instrument:
            return engine_to_instrument[text]
        # 兼容 BTCUSDT / BTC_USDT 等旧序列化形式，但仍只在本次显式映射表中查找。
        from vocab import expand_symbol

        return engine_to_instrument.get(expand_symbol(text))

    def run_backtest(
        self,
        strategy_name: str,
        strategy_params: dict[str, Any],
        instrument_ids: list[str],
        timeframes: list[str],
        engine_config: dict | None = None,
        strategy_params_by_instrument: dict[str, dict[str, Any]] | None = None,
        show_progress: bool = False,
        data_type: str = "kline",
        market: str = "spot",
        factor_names: list[str] | None = None,
        on_instrument_progress: SymbolProgressCallback | None = None,
        on_bar_progress: callable | None = None,
        stop_event: threading.Event | None = None,
        task_id: Any = None,
    ) -> dict:
        """
        执行完整的事件驱动回测流程

        Args:
            strategy_name: 策略名称
            strategy_params: 策略参数
            instrument_ids: 完整统一标的 ID 列表（SYMBOL.VENUE）
            timeframes: 时间周期列表
            engine_config: 引擎配置（可选），需含 asset_class / instrument_class / venue
            strategy_params_by_instrument: 按完整 instrument_id 覆盖参数，
                逐标的与 strategy_params 合并后加载/运行；None/空 = 共享基础参数
            show_progress: 是否显示进度
            data_type: 数据类型 (kline/aggTrades/fundingRate/bookDepth 等)
            market: 市场类型 (spot/um/cm)
            factor_names: 参与回测的因子名称列表（可选）
            on_instrument_progress: 逐标的进度回调，每个标的开跑前以
                (已完成标的数, 标的总数, 当前 instrument_id) 触发（可选）
            on_bar_progress: 逐 bar 进度回调，load_frames 先报 (0, total)，之后每帧
                以 (已处理帧数, 总帧数) 触发一次，由 axon_quant kernel 内调用；
                仅 runner=kernel 默认路径生效，legacy / python runner 无回调（可选）
            stop_event: 协作式取消令牌（可选）。置位后在每个品种边界抛
                BacktestCancelled 提前结束；单品种的单次阻塞循环无法中途取消
            task_id: 回测任务 ID（可选）。有值时 cascade 策略的决策录制文件
                按 task_id 命名（data/decision_replay/{task_id}.jsonl），
                与详情页 decisions 字段一一对应；无值（CLI 等）退回
                loader 生成的时间戳文件名

        Returns:
            dict: 格式化的回测结果
        """
        # 解析默认配置
        engine_cfg = engine_config or {}
        logger.info(
            f"[EventDrivenBacktestService] 开始执行回测: {strategy_name}, data_type={data_type}, asset_class={engine_cfg.get('asset_class')}"
        )
        # 旧调用只给 market（spot/um/cm）时仅作为非 K 线适配器提示；资产/合约类别
        # 一律由 asset_class + instrument_ids 推导，不从 market 猜测。
        adapter_market = str(engine_cfg.get("market") or market or "")
        # 键名归一化：CLI 传 initial_capital/time_range，REST API 契约（BacktestConfig schema）
        # 是 initial_cash/start_time + end_time。只认一种会导致另一侧配置静默失效：
        # 资金跌回默认值、时间范围退化为全量历史数据。
        # 默认 100_000 与 BacktestLoop / LiveDriver 的 initial_cash 默认口径一致（B7 统一）
        init_cash = engine_cfg.get("initial_capital", engine_cfg.get("initial_cash", 100_000))
        # 资金使用方式：per_symbol=各品种独立资金池（现状，N×init_cash）；
        # shared=组合共享资金池（单账户，总名义敞口 ≤ init_cash × leverage）
        capital_mode = engine_cfg.get("capital_mode", "per_symbol")
        leverage = float(engine_cfg.get("leverage", 1.0) or 1.0)
        time_range = engine_cfg.get("time_range")
        start_time, end_time = engine_cfg.get("start_time"), engine_cfg.get("end_time")
        if not time_range and start_time and end_time:
            # parse_time_range 支持的 "start-end" 拼接格式（ISO datetime 含空格可正确分割）
            time_range = f"{start_time}-{end_time}"
        if time_range and (not start_time or not end_time):
            # CLI/直接服务调用只给 time_range 时，也必须为 A 股数据门禁与
            # 公司行为查询提供起止日期，不能留下未绑定局部变量。
            from utils.validation import parse_time_range

            start_dt, end_dt = parse_time_range(time_range)
            start_time = start_dt.strftime("%Y-%m-%d")
            end_time = end_dt.strftime("%Y-%m-%d")
        # 资产类别 / 合约类别：engine_config 已由 routes/service 写入；直接服务调用
        # （CLI/测试）缺少时从完整 ID 的 Venue 推导，绝不读取旧 trading_mode。
        from instrument_ids import InstrumentId, to_raw_symbol

        from .markets import infer_asset_class, resolve_selection

        normalized_instrument_ids = [str(InstrumentId(value)) for value in instrument_ids]
        if not normalized_instrument_ids:
            raise ValueError("instrument_ids 不能为空")
        first_venue = InstrumentId(normalized_instrument_ids[0]).venue
        asset_class = str(
            engine_cfg.get("asset_class") or infer_asset_class(engine_cfg.get("venue") or first_venue)
        ).lower()
        venue = str(engine_cfg.get("venue") or first_venue).upper()
        selection = resolve_selection(asset_class, venue, normalized_instrument_ids)
        instrument_class = selection.instrument_class
        # 直接 service/CLI 绕过 Pydantic 时，也要拒绝与完整 ID 冲突的账户
        # 币种、旧 market 提示和 instrument_class，不能在错误标签下按 CNY 成交。
        for key in ("base_currency", "currency"):
            requested_currency = engine_cfg.get(key)
            if requested_currency not in (None, "") and str(requested_currency).upper() != selection.currency:
                raise ValueError(
                    f"{key}={requested_currency} 与 {venue} {asset_class} 的账户币种 {selection.currency} 不一致"
                )
        requested_instrument_class = engine_cfg.get("instrument_class")
        if requested_instrument_class not in (None, "") and str(requested_instrument_class).lower() != instrument_class:
            raise ValueError(f"instrument_class={requested_instrument_class} 与标的推导类别 {instrument_class} 不一致")
        is_equity_market = asset_class == "stock"
        is_futures_market = asset_class == "futures"
        is_cffex_if = is_futures_market and selection.market == "cffex_if"
        requested_market = str(engine_cfg.get("market") or "")
        if is_futures_market and requested_market not in ("", selection.market, "futures"):
            market_label = "CFFEX 股指期货" if is_cffex_if else "商品期货"
            raise ValueError(f"market={requested_market} 不适用于 {market_label}日线回测")
        candle_type = {"spot": "spot", "swap": "future", "equity": "stock", "futures": "future"}[instrument_class]
        adapter_market = adapter_market or ("um" if instrument_class == "swap" else "spot")
        # 股票/证券路径的市场差异（费用、日期、数据加载、结果元数据）由 venue
        # 对应的 MarketProfile 提供；crypto 保持 market_profile=None 原路径。
        market_profile = None
        sell_extra_fee_rate = None
        buy_extra_fee_rate = None
        if is_equity_market:
            from market.base import profile_for_venue
            from market.cn_a.profile import CN_A_PROFILE  # 触发注册
            from market.us.profile import US_PROFILE  # 触发注册

            market_profile = profile_for_venue(venue)
            fee_cfg = market_profile.fee_config(engine_cfg)
            sell_extra_fee_rate = fee_cfg["sell_extra"]
            buy_extra_fee_rate = fee_cfg["buy_extra"]
            # 佣金默认值按市场对齐：内核 fee_rate 回退与 fee_model 披露必须同源，
            # 否则未显式配佣金时美股会出现"披露 0 实收 0.001"。cn_a 默认 0.001 不变。
            if engine_cfg.get("commission_rate") is None and engine_cfg.get("commission") is None:
                engine_cfg["commission_rate"] = fee_cfg["assumptions"]["commission_rate"]
        # equity 规格透传给内核：从 profile 取币种/整手/T+1；crypto（profile=None）
        # 走 equity=False 分支，这些值不被使用，给默认即可。
        equity_currency = market_profile.currency if market_profile else "CNY"
        equity_lot_size = float(market_profile.expected_lot_size) if market_profile else 100.0
        equity_t_plus_one = market_profile.expected_t_plus_one if market_profile else True

        # 永续合约口径：保证金结算方式由 market 推导（"cm" 币本位 → coin_margin，
        # 其余含 "um" → usd_margin）；合约乘数由调用方经 engine_config 显式提供。
        #
        # ponytail: 乘数默认 1.0 —— 仓库内没有离线可用的合约面值来源（collector 落地的
        # exchangeInfo 不含 contractSize），且 axon 引擎目前只把乘数当品种元数据、
        # 未计入名义价值/盈亏（axon-backtest engine.rs 挂着 0.8.0 待办），所以币本位
        # 只有结算方式被如实标注，账务仍是近似。要真做对需要「面值表 + 引擎侧乘数入账」
        # + 「ratio → 合约张数」的换算，属独立立项。
        swap_settle = str(engine_cfg.get("settle") or selection.settle or "usd_margin")
        contract_size = float(engine_cfg.get("contract_size", 1.0))
        futures_account_cfg = engine_cfg.get("futures_account") if is_futures_market else None
        if is_futures_market and not futures_account_cfg:
            raise ValueError("期货回测缺少 futures_account 固定保证金/费用假设")
        if is_futures_market and leverage != 1.0:
            raise ValueError("期货回测的杠杆固定为 1，资金与敞口由期货保证金率控制")
        if futures_account_cfg is not None and hasattr(futures_account_cfg, "model_dump"):
            futures_account_cfg = futures_account_cfg.model_dump()
        if is_futures_market:
            # 直接服务调用/历史任务绕过 Pydantic 时，也不能把缺字段、负数费率或
            # 0 保证金悄悄交给 Rust 默认值；与 API 使用同一份六字段校验。
            futures_account_cfg = CffexIfAccountConfig.model_validate(futures_account_cfg).model_dump()

        # 保证金模拟：只支持 U 本位永续。币本位乘数尚未入账（见上方 ponytail 说明），
        # 强平与保证金都会算错，所以硬拒绝而不是给出一份看起来正常的结果。
        # 旧任务行落库的配置键名是 margin_settings，回退一行避免历史任务丢杠杆配置
        specs_cfg = list(engine_cfg.get("margin_specs") or engine_cfg.get("margin_settings") or [])
        if is_futures_market and specs_cfg:
            raise ValueError("期货不接受加密永续 margin_specs，请使用 futures_account")
        if specs_cfg and swap_settle == "coin_margin":
            msg = "币本位合约暂不支持杠杆与保证金模拟，请改用 U 本位合约"
            raise ValueError(msg)

        # 先建立完整 ID ↔ raw symbol 的唯一映射。本地 Parquet/因子适配器只有
        # raw symbol，没有 venue；同一 raw 对应多个 ID 时无法区分数据来源，必须拒绝。
        if is_equity_market or is_futures_market:
            market_label = "A 股" if is_equity_market else ("CFFEX 股指期货" if is_cffex_if else "商品期货")
            # schema 已校验 API 请求；直接服务调用/历史任务也必须过同一市场边界。
            if timeframes != ["1d"]:
                raise ValueError(f"{market_label}回测仅支持 1d 日线")
            if capital_mode != "per_symbol":
                raise ValueError(f"{market_label}回测仅支持 capital_mode=per_symbol")
            if specs_cfg and not is_futures_market:
                raise ValueError("A 股回测不支持杠杆/保证金配置")
            if engine_cfg.get("runner", "kernel") != "kernel":
                raise ValueError(f"{market_label}回测仅支持 runner=kernel")
            if data_type != "kline":
                raise ValueError(f"{market_label}回测仅支持 data_type=kline 的 1d 专用行情")
            from market.base import profile_for_venue
            from market.cn_a.profile import CN_A_PROFILE  # 触发注册
            from market.us.profile import US_PROFILE  # 触发注册

            if is_futures_market:
                from market.cffex_if.profile import CFFEX_IF_PROFILE
                from market.cn_futures.profile import CN_FUTURES_PROFILE

            market_profile = profile_for_venue(venue)
            market_profile.validate_request_dates(
                start_time,
                end_time,
                reverse_message="回测开始日 {start} 不能晚于回测结束日 {end}",
            )
            specs = [market_profile.parse(value) for value in normalized_instrument_ids]
            if len({spec.venue for spec in specs}) > 1:
                raise ValueError(f"{market_label}多标的首轮仅支持同 venue")
        if len(set(normalized_instrument_ids)) != len(normalized_instrument_ids):
            raise ValueError("instrument_ids 不能重复")
        raw_to_instrument = self._build_raw_instrument_map(normalized_instrument_ids)
        instrument_to_raw = {instrument_id: raw for raw, instrument_id in raw_to_instrument.items()}
        raw_symbols = list(raw_to_instrument)
        # 数据层按 raw 落盘但按 Venue 分区；把选中的 instrument_id 里的 venue 带下去，
        # 否则同一 raw 在 BINANCE / OKX 都有文件时读取端只能报歧义
        venue_by_symbol = {raw: InstrumentId(instrument_id).venue for raw, instrument_id in raw_to_instrument.items()}

        # 每品种保证金规格（空 dict = 不启用）。启用即**全品种参与**：未配置的品种
        # 按 1x / cross 默认注入，否则全仓的 ΣMMR 会漏算品种，强平判定失真。
        # margin_specs 对外以完整 ID 为键；build_margin_specs 内部集中转换为当前
        # axon 引擎使用的 BASE/QUOTE 规格键，不能让引擎键泄漏回 API/报告。
        margin_specs: dict[str, dict] = {}
        if specs_cfg:
            # 直接服务调用可能传 Pydantic 模型，路由/任务反序列化后则是 dict。
            configured = {str(InstrumentId(_margin_value(item, "instrument_id"))): item for item in specs_cfg}
            unknown = set(configured) - set(normalized_instrument_ids)
            if unknown:
                raise ValueError(f"margin_specs 中的标的不在回测列表内: {sorted(unknown)}")
            settings = []
            for instrument_id in normalized_instrument_ids:
                item = configured.get(instrument_id)
                raw = instrument_to_raw[instrument_id]
                if item is None:
                    settings.append((raw, 1.0, "cross"))
                else:
                    settings.append(
                        (
                            raw,
                            float(_margin_value(item, "leverage")),
                            _margin_value(item, "margin_mode", "cross"),
                        )
                    )
            engine_margin_specs = build_margin_specs(settings)
            for instrument_id in normalized_instrument_ids:
                engine_key = self._engine_instrument_key(instrument_id)
                if engine_key in engine_margin_specs:
                    margin_specs[instrument_id] = engine_margin_specs[engine_key]
            if leverage != 1.0:
                logger.warning(
                    "保证金已启用，全局 leverage 被每品种杠杆接管",
                    extra={"leverage": leverage},
                )

        # 1. 加载数据。数据层键是 raw symbol，结果层再通过 raw_to_instrument 还原。
        # 无数据被剔除的品种：{instrument_id: 原因}。
        skipped_instrument_ids: dict[str, str] = {}
        loaded_data: dict[str, Any] = {}
        market_metadata_by_id: dict[str, dict] = {}
        future_specs: dict[str, dict] = {}
        if data_type == "kline":
            if market_profile is not None:
                # 股票/IF 走市场专属数据层（parquet/数据集门禁/规格校验），
                # 不用加密 parquet provider；session 由这里统一开启。
                from utils.db_session import get_db_session

                with get_db_session() as db:
                    loaded_by_id, market_metadata_by_id = market_profile.load_backtest_data(
                        db, normalized_instrument_ids, start_time, end_time
                    )
                loaded_data.update(loaded_by_id)
                if is_futures_market:
                    for instrument_id in normalized_instrument_ids:
                        # 规格已由 prepare_cffex_if_data / prepare_cn_futures_data 校验；
                        # metadata 含目录/官方 last_trade_date 与逐合约乘数。
                        meta = loaded_data[instrument_id]["market_metadata"]
                        future_specs[instrument_id] = {
                            "symbol": meta["raw_symbol"],
                            "currency": meta["currency"],
                            "multiplier": float(meta["multiplier"]),
                            "lot_size": float(meta["lot_size"]),
                            "price_tick": float(meta["price_tick"]),
                            "last_trade_date": meta["last_trade_date"],
                        }
                data_dict = {}
            else:
                # K线数据：使用原有加载逻辑
                data_dict, _ = self.provider.load_multiple(
                    symbols=raw_symbols,
                    timeframes=timeframes,
                    candle_type=candle_type,
                    time_range=time_range,
                    auto_download=False,
                    show_progress=show_progress,
                    venue_by_symbol=venue_by_symbol,
                )
            # 转换为统一格式
            for key, df in data_dict.items():
                instrument_id, _ = self._resolve_loaded_instrument(key, timeframes, raw_to_instrument)
                raw_symbol = to_raw_symbol(instrument_id)
                # 时间范围内无数据的品种剔除：空 df 进回测会产出全 fallback 的假
                # 结果（初始权益 100000 / 最终权益 0），污染详情页按品种视图
                if df is None or df.empty:
                    logger.warning(f"{instrument_id} 在配置时间范围内无数据，已跳过该标的")
                    skipped_instrument_ids[instrument_id] = "配置时间范围内无数据"
                    continue
                loaded_data[key] = {
                    "data": df,
                    "features": None,
                    "feature_dataframe": None,
                    "data_type": "kline",
                    "instrument_id": instrument_id,
                    "raw_symbol": raw_symbol,
                }
        else:
            # 非K线数据：通过适配器加载；适配器只接受 raw symbol
            adapter_dict, _ = self.provider.load_multiple_data(
                symbols=raw_symbols,
                timeframes=timeframes,
                data_type=data_type,
                market=adapter_market,
                time_range=time_range,
                show_progress=show_progress,
            )
            for key, result in adapter_dict.items():
                instrument_id, _ = self._resolve_loaded_instrument(key, timeframes, raw_to_instrument)
                raw_symbol = to_raw_symbol(instrument_id)
                # 同 kline 分支：无数据品种剔除，避免空结果条目污染详情页
                if result.data is None or result.data.empty:
                    logger.warning(f"{instrument_id} 在配置时间范围内无数据，已跳过该标的")
                    skipped_instrument_ids[instrument_id] = "配置时间范围内无数据"
                    continue
                loaded_data[key] = {
                    "data": result.data,
                    "features": result.metadata.get("features_dict"),
                    # 适配器一般把特征作为 feature_* 列挂在 data 上（AdapterResult.features
                    # 常为 None），这里回退成从列派生，否则非 K 线回测拿不到任何特征
                    "feature_dataframe": result.features
                    if result.features is not None and not result.features.empty
                    else adapter_feature_frame(result.data),
                    "data_type": data_type,
                    "instrument_id": instrument_id,
                    "raw_symbol": raw_symbol,
                }

        if not loaded_data:
            msg = "没有成功加载任何数据，回测无法继续"
            raise ValueError(msg)

        # 因子特征帧：回测后用于详情页因子分析（时序、归因、交易时点因子值）
        feature_frames: dict[str, pd.DataFrame] | None = None

        # 因子特征：用因子库预计算逐品种特征帧并回填，BacktestLoop 逐 bar 注入
        if factor_names and data_type == "kline":
            from factor.features import attach_feature_frames, build_feature_frames

            f_start = f_end = None
            if time_range:
                try:
                    from utils.validation import parse_time_range

                    f_start_dt, f_end_dt = parse_time_range(time_range)
                    f_start = f_start_dt.strftime("%Y-%m-%d")
                    f_end = f_end_dt.strftime("%Y-%m-%d")
                except Exception as e:
                    logger.warning(f"因子取数时间范围解析失败，改用全量数据: {e}")

            rank_factor = (strategy_params or {}).get("factor_name") or factor_names[0]
            frames = build_feature_frames(
                factor_names=factor_names,
                symbols=raw_symbols,
                interval=timeframes[0],
                candle_type=candle_type,
                start=f_start,
                end=f_end,
                rank_factor=rank_factor if len(raw_symbols) >= 2 else None,
            )
            feature_frames = frames
            attach_feature_frames(loaded_data, frames)

        # 2. 加载策略（先判断策略基类，决定走共享引擎还是逐品种独立回测）
        from backtest.strategy_loader_service import StrategyLoaderService

        # cascade 决策录制按任务命名：loader 对显式 replay_file 是尊重的，
        # 这里注入 {task_id}.jsonl，让「决策分析」能通过 task_id 关联回测；
        # 重新绑定避免污染调用方的 task dict（task 会被持久化）。
        # 注入必须放在 resolve 之前：resolve 只合并「公共 + 覆盖」，不能把
        # task_id 派生键（replay_file）再被覆盖表意外改写。
        if task_id is not None:
            strategy_params = {**strategy_params, "replay_file": f"{task_id}.jsonl"}

        # 按标的参数覆盖（spec 2026-11-28 §5）：resolver 是合并唯一出口。
        # 函数内 import：与上方 StrategyLoaderService 同款循环依赖约定
        from strategy.param_resolver import resolve_strategy_params

        by_instrument = strategy_params_by_instrument or {}
        bar_types = list(timeframes) * len(normalized_instrument_ids)

        # 单品种：一次加载（有该标的覆盖则合并进参数，无覆盖 = 旧行为不变）。
        # 多品种的加载延后到下方分支（共享资金池逐标的加载；独立资金池有覆盖
        # 才逐标的加载、无覆盖复用单一实例——回归守护）。此处不为多品种额外
        # 预加载，否则「多品种 + 覆盖」会多出一个无覆盖语义的冗余实例。
        strategy = None
        if len(normalized_instrument_ids) == 1:
            only_instrument_id = normalized_instrument_ids[0]
            strategy = StrategyLoaderService.load_strategy(
                strategy_name=strategy_name,
                strategy_params=resolve_strategy_params(strategy_params, by_instrument, only_instrument_id),
                instrument_ids=[only_instrument_id],
                bar_types=bar_types,
                # 回测不允许真实请求 LLM：mode='llm' 的策略在此被强制包成 ReplayProvider
                run_mode="backtest",
            )
            if strategy is None:
                msg = f"无法加载策略: {strategy_name}"
                raise ValueError(msg)

        # 多标的结果占位（单标的路径不赋值，保持 None）
        per_instrument_results: dict[str, dict[str, Any]] | None = None

        # 3. 执行回测 —— 唯一路径：BaseStrategy → BacktestLoop（ctx 注入 features/funding/account）
        loop = BacktestLoop(initial_cash=init_cash)
        force_liquidate = (engine_config or {}).get("force_liquidate", False)

        # 回测编排路径选择：默认走 axon_quant 统一内核（worker.Kernel），
        # engine_config['runner']='python' 回退 Python BacktestLoop；
        # 'legacy' / 旧名 'rust' 回退 worker.BacktestRunner（M6 删除）。
        #
        # 放行条件：data_type ∈ RUST_RUNNER_DATA_TYPES（见模块常量，kline 家族 / tick /
        # orderbook / deriv 共 10 类，均由适配器聚合为 bar 形状）。期货资金费、逐 bar
        # 特征注入、force_liquidate 均已由 Rust 侧支持；多品种按「每品种独立跑一个内核」
        # 执行（与 BacktestLoop 每品种独立资金池口径一致），跨品种聚合仍在 Python 侧。
        # 真实 K 线周期：内核用它推导 bar 收市时刻（缺省 "1h" 与下方格式化口径一致）
        bar_interval = timeframes[0] if timeframes else "1h"
        runner_mode = (engine_config or {}).get("runner", "kernel")
        use_rust_runner = runner_mode != "python" and data_type in RUST_RUNNER_DATA_TYPES
        if is_equity_market and runner_mode != "kernel":
            raise ValueError("A 股回测仅支持默认 kernel 路径（python/legacy 缺少 T+1/整手语义）")
        if is_futures_market and (runner_mode != "kernel" or not use_rust_runner):
            raise ValueError("期货回测仅支持 kernel + kline 路径")
        if is_futures_market and capital_mode != "per_symbol":
            raise ValueError("期货仅支持逐合约独立资金池")
        if is_futures_market and len(normalized_instrument_ids) != len(future_specs):
            raise ValueError("期货缺少完整官方/目录合约规格，拒绝启动引擎")

        # 协作式取消：stop 令牌置位后，每个品种开跑前（及结果汇总前）提前退出
        def _check_cancelled() -> None:
            if stop_event is not None and stop_event.is_set():
                raise BacktestCancelled("停止令牌已置位")

        _check_cancelled()

        if len(normalized_instrument_ids) == 1:
            first_key = next(iter(loaded_data.keys()))
            entry = loaded_data[first_key]
            df = entry["data"]
            instrument_id = entry["instrument_id"]
            raw_symbol = entry["raw_symbol"]
            if on_instrument_progress:
                on_instrument_progress(0, 1, instrument_id)
            if use_rust_runner:
                # Rust 原生编排：内核逐 bar 调策略，结果映射回同一契约
                result = self._run_rust_single(
                    strategy=strategy,
                    df=df,
                    instrument_id=instrument_id,
                    init_cash=init_cash,
                    force_liquidate=force_liquidate,
                    feature_dataframe=entry.get("feature_dataframe"),
                    funding_df=self._load_funding(raw_symbol, instrument_class, time_range),
                    futures=(instrument_class == "swap"),
                    settle=swap_settle,
                    contract_size=contract_size,
                    margin_specs=margin_specs,
                    interval=bar_interval,
                    engine_config=engine_config,
                    on_bar_progress=on_bar_progress,
                    equity=is_equity_market,
                    sell_extra_fee_rate=sell_extra_fee_rate,
                    buy_extra_fee_rate=buy_extra_fee_rate,
                    equity_currency=equity_currency,
                    equity_lot_size=equity_lot_size,
                    equity_t_plus_one=equity_t_plus_one,
                    future_spec=future_specs.get(instrument_id),
                    futures_account=futures_account_cfg,
                )
            else:
                result = loop.run(
                    strategy=strategy,
                    data=df,
                    instrument_id=instrument_id,
                    force_liquidate=force_liquidate,
                    features=entry.get("features"),
                    feature_dataframe=entry.get("feature_dataframe"),
                    data_type=entry.get("data_type", "kline"),
                    instrument_class=instrument_class,
                    funding_df=self._load_funding(raw_symbol, instrument_class, time_range),
                    settle=swap_settle,
                    contract_size=contract_size,
                )
            raw_results = self._convert_backtest_result(
                result,
                currency=market_profile.currency if market_profile else None,
                engine_to_instrument=self._engine_to_instrument_map([instrument_id]),
            )
            if market_profile is not None:
                raw_results["market_metadata"] = entry.get("market_metadata")
                raw_results["currency"] = market_profile.currency
            # 清洗后 K 线写入结果，供回放页 kline_data（只进结果 JSON，不入 DB）
            raw_results["klines"] = self._build_kline_records(clean_ohlcv_df(df), engine_config, time_range)
        elif capital_mode == "shared":
            # 组合共享资金池：所有品种的**策略实例**注册到**同一个** runner（单 engine、
            # 一笔 init_cash），总名义敞口受 init_cash × leverage 约束。与下面 else 的
            # 「各品种独立资金池」循环是两条互斥路径，后者逐字保持原样。
            if on_instrument_progress:
                # 共享模式是单次阻塞调用，无法逐标的上报（见设计文档「7. 进度上报」）
                on_instrument_progress(0, 1, "组合共享资金池")
            _check_cancelled()
            strategies_by_instrument: dict[str, Any] = {}
            entries_for_multi: dict[str, dict[str, Any]] = {}
            for entry in loaded_data.values():
                instrument_id = entry["instrument_id"]
                # 每个标的一个独立策略实例：共享账户下策略内部的滚动状态必须隔离，
                # 否则会互相污染指标窗口；参数按完整 ID 合并（resolver 唯一出口）。
                instrument_strategy = StrategyLoaderService.load_strategy(
                    strategy_name=strategy_name,
                    strategy_params=resolve_strategy_params(strategy_params, by_instrument, instrument_id),
                    instrument_ids=[instrument_id],
                    bar_types=[timeframes[0]] if timeframes else ["15m"],
                    # 与单品种路径一致：LLM 策略在回测中只读 replay
                    run_mode="backtest",
                )
                if instrument_strategy is None:
                    msg = f"无法加载策略: {strategy_name} ({instrument_id})"
                    raise ValueError(msg)
                strategies_by_instrument[instrument_id] = instrument_strategy
                entries_for_multi[instrument_id] = entry
            multi_result, per_instrument_trades, per_instrument_fills = self._run_rust_multi(
                strategies_by_instrument=strategies_by_instrument,
                entries=entries_for_multi,
                init_cash=init_cash,
                # 保证金启用后由引擎按每品种档位做资金约束，shared 的敞口预算
                # 会把杠杆放大后的目标等比砍回原样（互斥，见设计 §3.3）
                capital_budget=None if margin_specs else init_cash * leverage,
                force_liquidate=force_liquidate,
                futures=(instrument_class == "swap"),
                settle=swap_settle,
                contract_size=contract_size,
                instrument_class=instrument_class,
                time_range=time_range,
                margin_specs=margin_specs,
                interval=bar_interval,
                engine_config=engine_config,
                on_bar_progress=on_bar_progress,
            )
            raw_results = multi_result
            per_instrument_results = {}
            for instrument_id, entry in entries_for_multi.items():
                # 各标的条目是同一共享账户的**拆分视图**：
                # - 成交派生指标（盈亏、收益率、成交笔数、胜率…）按完整 ID 归因，
                #   否则切换标的时详情页看到的是同一组聚合数字；
                # - 账户级口径（初始/最终权益、权益峰值、夏普、回撤、手续费）属于整个
                #   共享账户，无法按标的拆分 → 保持 agg 真值。
                instrument_result = dict(multi_result)
                instrument_trades = per_instrument_trades.get(instrument_id, [])
                instrument_result["trades"] = instrument_trades
                instrument_result["trade_count"] = len(instrument_trades)
                instrument_result["fills"] = per_instrument_fills.get(instrument_id, 0)
                # 引擎 realized_pnl 可加：按标的汇总即该标的对账户盈亏的贡献。
                instrument_pnl = sum(float(t.get("pnl") or 0.0) for t in instrument_trades)
                instrument_result["total_pnl"] = instrument_pnl
                instrument_wins = sum(1 for t in instrument_trades if float(t.get("pnl") or 0.0) > 0)
                instrument_result["win_rate"] = (
                    (instrument_wins / len(instrument_trades) * 100.0) if instrument_trades else 0.0
                )
                instrument_result["equity_curve"] = list(multi_result["equity_curve"])
                instrument_result["klines"] = self._build_kline_records(
                    clean_ohlcv_df(entry["data"]), engine_config, time_range
                )
                per_instrument_results[instrument_id] = instrument_result
        else:
            aggregated_metrics: dict[str, Any] = {}
            per_instrument_results = {}
            loaded_entries = list(loaded_data.items())
            # 有按标的覆盖时逐标的加载独立实例（参数各自合并）；
            # 无覆盖沿用单一 strategy 实例（与旧行为逐字段一致，回归守护）。
            # 多品种 + 无覆盖时 strategy 尚未加载（单品种路径才在加载块实例化），
            # 此处补一次加载供全品种复用。
            per_instrument_strategies: dict[str, Any] | None = None
            if by_instrument:
                per_instrument_strategies = {}
                for entry in loaded_data.values():
                    instrument_id = entry["instrument_id"]
                    per_instrument_strategies[instrument_id] = StrategyLoaderService.load_strategy(
                        strategy_name=strategy_name,
                        strategy_params=resolve_strategy_params(strategy_params, by_instrument, instrument_id),
                        instrument_ids=[instrument_id],
                        bar_types=[timeframes[0]] if timeframes else ["15m"],
                        run_mode="backtest",
                    )
            elif strategy is None:
                strategy = StrategyLoaderService.load_strategy(
                    strategy_name=strategy_name,
                    strategy_params=strategy_params,
                    instrument_ids=normalized_instrument_ids,
                    bar_types=bar_types,
                    run_mode="backtest",
                )
                if strategy is None:
                    msg = f"无法加载策略: {strategy_name}"
                    raise ValueError(msg)
            for idx, (_key, entry) in enumerate(loaded_entries):
                _check_cancelled()
                df = entry["data"]
                instrument_id = entry["instrument_id"]
                raw_symbol = entry["raw_symbol"]
                if on_instrument_progress:
                    on_instrument_progress(idx, len(loaded_entries), instrument_id)
                instrument_strategy = (per_instrument_strategies or {}).get(instrument_id) or strategy
                if use_rust_runner:
                    # 每标的独立跑一个 Rust 内核（独立资金池口径）
                    loop_result = self._run_rust_single(
                        strategy=instrument_strategy,
                        df=df,
                        instrument_id=instrument_id,
                        init_cash=init_cash,
                        force_liquidate=force_liquidate,
                        feature_dataframe=entry.get("feature_dataframe"),
                        funding_df=self._load_funding(raw_symbol, instrument_class, time_range),
                        futures=(instrument_class == "swap"),
                        settle=swap_settle,
                        contract_size=contract_size,
                        margin_specs=margin_specs,
                        interval=bar_interval,
                        engine_config=engine_config,
                        on_bar_progress=on_bar_progress,
                        equity=is_equity_market,
                        sell_extra_fee_rate=sell_extra_fee_rate,
                        buy_extra_fee_rate=buy_extra_fee_rate,
                        equity_currency=equity_currency,
                        equity_lot_size=equity_lot_size,
                        equity_t_plus_one=equity_t_plus_one,
                        future_spec=future_specs.get(instrument_id),
                        futures_account=futures_account_cfg,
                    )
                else:
                    # BacktestLoop Python 回退路径：无 bar 级进度回调
                    loop_result = loop.run(
                        strategy=instrument_strategy,
                        data=df,
                        instrument_id=instrument_id,
                        force_liquidate=force_liquidate,
                        features=entry.get("features"),
                        feature_dataframe=entry.get("feature_dataframe"),
                        data_type=entry.get("data_type", "kline"),
                        instrument_class=instrument_class,
                        funding_df=self._load_funding(raw_symbol, instrument_class, time_range),
                        settle=swap_settle,
                        contract_size=contract_size,
                    )
                result = self._convert_backtest_result(
                    loop_result,
                    currency=market_profile.currency if market_profile else None,
                    engine_to_instrument=self._engine_to_instrument_map([instrument_id]),
                )
                if market_profile is not None:
                    result["market_metadata"] = entry.get("market_metadata")
                    result["currency"] = market_profile.currency
                per_instrument_results[instrument_id] = result
                # 清洗后 K 线写入结果，供回放页 kline_data（只进结果 JSON，不入 DB）
                result["klines"] = self._build_kline_records(clean_ohlcv_df(df), engine_config, time_range)
                self._accumulate_symbol_metrics(result, aggregated_metrics)
            raw_results = aggregated_metrics

        # 4.5 构建因子分析载荷（仅当配置了 factor_names 且特征帧可用时）
        if factor_names and feature_frames:
            factors_payload = self._build_factors_payload(
                feature_frames=feature_frames,
                loaded_data=loaded_data,
                raw_results=raw_results,
                per_instrument_results=per_instrument_results,
                factor_names=factor_names,
                strategy_params=strategy_params or {},
                instrument_ids=normalized_instrument_ids,
                raw_to_instrument=raw_to_instrument,
            )
            if len(normalized_instrument_ids) == 1:
                only_instrument_id = normalized_instrument_ids[0]
                raw_results["factors"] = factors_payload.get(only_instrument_id, {})
            elif per_instrument_results:
                for instrument_id in normalized_instrument_ids:
                    if instrument_id in per_instrument_results and instrument_id in factors_payload:
                        per_instrument_results[instrument_id]["factors"] = factors_payload[instrument_id]

        # 5. 格式化结果
        if len(normalized_instrument_ids) == 1:
            # axon 引擎结果格式（final_nav/total_pnl/...）,
            # 与 event 格式（metrics/trades/...）不同,必须用 format_axon_results
            # 否则 metrics 字段全部为 0
            from backtest.result_formatter_service import ResultFormatterService

            formatted_results = ResultFormatterService.format_axon_results(
                results=raw_results,
                instrument_id=normalized_instrument_ids[0],
                timeframe=timeframes[0] if timeframes else "1h",
                strategy_name=strategy_name,
                engine_to_instrument=self._engine_to_instrument_map(normalized_instrument_ids),
            )
            # 单品种路径也带上资金使用方式：详情页/回放页据此显示口径
            formatted_results["capital_mode"] = capital_mode
            if market_profile is not None:
                # formatter 只透传通用结果；证券/IF 的来源、费用与限制需显式提升到
                # 品种条目、组合账户和顶层，详情页和导出才能看到同一份可复现元数据。
                market_meta = raw_results.get("market_metadata") or {}
                formatted_entry = formatted_results.get(f"{normalized_instrument_ids[0]}_1d", {})
                formatted_entry["market_metadata"] = market_meta
                formatted_entry["currency"] = market_profile.currency
                formatted_results["account"]["currency"] = market_profile.currency
                formatted_results["portfolio"]["currency"] = market_profile.currency
                formatted_results["market_metadata"] = market_meta
                fee_cfg = market_profile.fee_config(engine_cfg)
                if is_futures_market:
                    only_meta = market_metadata_by_id.get(normalized_instrument_ids[0], {})
                    # 乘数/最小跳动/手数逐合约不同：报告口径以目录 metadata 为准
                    for key in ("multiplier", "price_tick", "lot_size"):
                        if only_meta.get(key) is not None:
                            fee_cfg[key] = int(float(only_meta[key])) if key != "price_tick" else float(only_meta[key])
                formatted_results["fee_model"] = fee_cfg.get("assumptions", fee_cfg)
                if is_futures_market:
                    # 固定账户假设同时放入期货报告，前端不依赖顶层费用模型也能核对。
                    futures_report = formatted_entry.get("futures")
                    if isinstance(futures_report, dict):
                        futures_report["assumptions"] = formatted_results["fee_model"]
                        formatted_results["account"]["futures"] = futures_report
                        formatted_results["portfolio"]["futures"] = futures_report
        else:
            # 多品种结果汇总（多品种路径下 per_instrument_results 必为 dict）
            formatted_results = self._format_results(
                results=raw_results,
                instrument_ids=normalized_instrument_ids,
                timeframe=timeframes[0] if timeframes else "15m",
                strategy_name=strategy_name,
                per_instrument_results=per_instrument_results or {},
                capital_mode=capital_mode,
                raw_to_instrument=raw_to_instrument,
            )

        # 无数据标的剔除信息写入最终结果：service 层据此修正成功/失败口径，
        # 详情接口透传给前端提示「XX 在所选时间范围内无数据」
        if skipped_instrument_ids:
            formatted_results["skipped_instrument_ids"] = skipped_instrument_ids
        if market_profile is not None and len(normalized_instrument_ids) > 1:
            fee_cfg = market_profile.fee_config(engine_cfg)
            if is_futures_market:
                # 混合品种不能用单一顶层 multiplier 描述；逐合约值已在各
                # entry.market_metadata/futures.accounts 中，这里显式声明。
                fee_cfg["multiplier_by_instrument"] = {
                    instrument_id: int(float(meta["multiplier"]))
                    for instrument_id, meta in market_metadata_by_id.items()
                    if meta.get("multiplier") is not None
                }
            formatted_results["fee_model"] = fee_cfg.get("assumptions", fee_cfg)
            formatted_results["currency"] = market_profile.currency

        # 4. 采集 cascade 决策记录（如果策略装配了 RecordingCascadeLayer）
        #    决策录制已经在 layer.decide() 里每行 flush 落盘，这里回测结束时
        #    读 JSONL 塞进结果 JSON，前端直接展示。
        try:
            formatted_results["decisions"] = self._collect_cascade_decisions(
                strategy=strategy,
                strategies_by_instrument=locals().get("strategies_by_instrument"),
                per_instrument_strategies=locals().get("per_instrument_strategies"),
            )
        except Exception as e:
            logger.warning(f"[cascade] 决策记录采集失败: {e}")
            formatted_results["decisions"] = []

        logger.info("[EventDrivenBacktestService] 回测完成")

        return formatted_results

    def _collect_cascade_decisions(
        self,
        strategy: Any = None,
        strategies_by_instrument: dict[str, Any] | None = None,
        per_instrument_strategies: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """从所有策略实例收集 cascade 决策记录。

        数据源优先级：
        1. RecordingCascadeLayer.path（JSONL 录制文件，已每行 flush）
        2. 无 layer / 文件不存在 → 返回 []（非 cascade 策略）

        返回结构：每条决策记录含 bar_timestamp（如果能关联）、action、confidence、
        probabilities、source、fallback_reason、meta（S1/S2 模型信息）。
        """
        from pathlib import Path

        # 收集所有 strategy 实例
        all_strategies: list[Any] = []
        if strategy is not None:
            all_strategies.append(strategy)
        if strategies_by_instrument:
            all_strategies.extend(strategies_by_instrument.values())
        if per_instrument_strategies:
            all_strategies.extend(per_instrument_strategies.values())

        # 去重（同一实例可能被多处引用）
        seen_ids: set[int] = set()
        unique: list[Any] = []
        for s in all_strategies:
            sid = id(s)
            if sid not in seen_ids:
                seen_ids.add(sid)
                unique.append(s)

        all_decisions: list[dict[str, Any]] = []
        for strat in unique:
            # cascade_signal 把 RecordingCascadeLayer 存在 config.params['_cascade_layer'] 里
            try:
                layer = strat.get_param("_cascade_layer") if hasattr(strat, "get_param") else None
            except Exception:
                layer = None
            if layer is None:
                continue

            # flush + close writer，确保最后一行也落盘
            try:
                layer.close()
            except Exception:
                pass

            path = getattr(layer, "path", None)
            if not path:
                continue

            p = Path(path)
            if not p.is_file():
                continue

            all_decisions.extend(list_decisions_from_file(p))

        # 时间排序（录制文件是追加写，但不同 symbol 的写入顺序可能交错）
        all_decisions.sort(key=lambda r: r.get("_ts") or "")
        return all_decisions

    def _build_kline_records(
        self,
        kline_df: pd.DataFrame,
        engine_config: dict | None,
        time_range: str | None,
    ) -> list[dict[str, Any]]:
        """清洗后 K 线按回测区间裁剪并转 records（回放页 kline_data）。

        区间解析兼容 time_range 字符串和 start_time/end_time 两种 config 风格；
        裁剪结果为空（时区/格式异常）时回退全量。
        """
        k_start = k_end = None
        try:
            from utils.validation import parse_time_range

            if time_range:
                k_start, k_end = parse_time_range(time_range)
            else:
                s = (engine_config or {}).get("start_time")
                e = (engine_config or {}).get("end_time")
                if s and e:
                    k_start, k_end = s, e
        except Exception as e2:
            logger.warning(f"回放 K 线区间解析失败，使用全量数据: {e2}")

        if k_start and k_end:
            # df.index 是 UTC tz-aware，naive 端点需先 localize，否则比较报 TypeError
            k0, k1 = pd.Timestamp(k_start), pd.Timestamp(k_end)
            # A 股日线 bar 锚点是交易日 00:00 Asia/Shanghai；请求中的朴素日期
            # 也必须按 +8 解释，否则 UTC 比较会把首个交易日盘前 bar 裁掉。
            naive_tz = "Asia/Shanghai" if (engine_config or {}).get("asset_class") == "stock" else "UTC"
            k0 = k0.tz_localize(naive_tz) if k0.tz is None else k0.tz_convert("UTC")
            k1 = k1.tz_localize(naive_tz) if k1.tz is None else k1.tz_convert("UTC")
            if k0.tz is not None:
                k0 = k0.tz_convert("UTC")
            if k1.tz is not None:
                k1 = k1.tz_convert("UTC")
            clipped = kline_df.loc[(kline_df.index >= k0) & (kline_df.index <= k1)]
            # 比较结果为空（时区/格式异常），回退全量
            kline_df = clipped if not clipped.empty else kline_df

        return self._klines_to_records(kline_df)

    @staticmethod
    def _filter_liquidation_events(
        events,
        instrument_id: str,
        engine_to_instrument: dict[str, str] | None = None,
    ) -> list[dict]:
        """按完整 instrument_id 过滤强平事件；无法可靠归因的只留在组合视图。"""
        if not isinstance(events, list):
            return []
        mapping = engine_to_instrument or {
            EventDrivenBacktestService._engine_instrument_key(instrument_id): instrument_id
        }
        return [
            event
            for event in events
            if isinstance(event, dict)
            and EventDrivenBacktestService._instrument_id_from_engine_value(
                event.get("instrument_id") or event.get("instrument") or event.get("symbol"),
                mapping,
            )
            == instrument_id
        ]

    @staticmethod
    def _accumulate_symbol_metrics(result: dict[str, Any], aggregated: dict[str, Any]) -> None:
        """把单品种结果的标量指标累加进聚合 dict（原地修改）。

        累加类求和，起止时间分别取 min/max；trades/positions 等嵌套字段跳过。
        """
        sum_keys = {
            "total_pnl",
            "orders_accepted",
            "orders_rejected",
            "orders_cancelled",
            "fills",
            "total_orders",
            "total_fees",
            "events_processed",
            "duration_secs",
            "trade_count",
            "bar_count",
        }
        min_keys = {"data_start_ns"}
        max_keys = {"data_end_ns"}

        rejection_reasons = result.get("orders_rejected_by_reason")
        if isinstance(rejection_reasons, dict):
            aggregated_reasons = aggregated.setdefault("orders_rejected_by_reason", {})
            for reason, count in rejection_reasons.items():
                aggregated_reasons[reason] = aggregated_reasons.get(reason, 0) + count

        for k, v in result.items():
            if not isinstance(v, (int, float)):
                continue
            if k in sum_keys:
                aggregated[k] = aggregated.get(k, 0) + v
            elif k in min_keys:
                cur = aggregated.get(k)
                aggregated[k] = v if cur is None else min(cur, v)
            elif k in max_keys:
                cur = aggregated.get(k)
                aggregated[k] = v if cur is None else max(cur, v)

    def _build_factors_payload(
        self,
        feature_frames: dict[str, pd.DataFrame],
        loaded_data: dict[str, Any],
        raw_results: dict[str, Any],
        per_instrument_results: dict[str, dict[str, Any]] | None,
        factor_names: list[str],
        strategy_params: dict[str, Any],
        instrument_ids: list[str],
        raw_to_instrument: dict[str, str],
    ) -> dict[str, dict[str, Any]]:
        """从特征帧构建因子分析载荷。

        返回 ``{instrument_id: {...}}``；因子库内部仍以 raw symbol 为键，
        在本函数出口统一转换，任何失败只把对应 ID 的载荷置空。
        """
        from factor.attribution import compute_factor_attribution

        payload: dict[str, dict[str, Any]] = {}

        for entry in loaded_data.values():
            instrument_id = entry["instrument_id"]
            feat_df = entry.get("feature_dataframe")
            if feat_df is None or feat_df.empty:
                continue

            try:
                # ① 列式紧凑时序：共享 timestamps + 每因子一列值
                idx = feat_df.index
                ts_ms = (pd.to_datetime(idx, utc=True).tz_convert("UTC").asi8 // 1_000_000).tolist()
                formatted = pd.to_datetime(idx, utc=True).strftime("%Y-%m-%d %H:%M:%S").tolist()

                time_series: dict[str, Any] = {
                    "timestamps": ts_ms,
                    "formatted_times": formatted,
                }
                for col in feat_df.columns:
                    time_series[col] = [None if pd.isna(v) else float(v) for v in feat_df[col]]

                # ② 交易时点因子值：按 trade timestamp 在特征帧中 lookup
                if len(instrument_ids) == 1 or not per_instrument_results:
                    trades = raw_results.get("trades", [])
                else:
                    trades = per_instrument_results.get(instrument_id, {}).get("trades", [])
                trade_factors = self._trade_factors_lookup(feat_df, trades)

                # ③ 归因：取该标的的收盘价计算 forward returns
                closes = self._extract_closes(entry.get("data"), idx)
                attribution = compute_factor_attribution(feat_df, closes) if closes is not None else {}

                payload[instrument_id] = {
                    "names": list(feat_df.columns),
                    "thresholds": self._extract_thresholds(strategy_params),
                    "time_series": time_series,
                    "trade_factors": trade_factors,
                    "attribution": attribution,
                }
            except Exception as e:
                logger.warning(f"标的 {instrument_id} 因子载荷构建失败: {e}")
                payload[instrument_id] = {}

        return payload

    @staticmethod
    def _trade_factors_lookup(feat_df: pd.DataFrame, trades: list[dict]) -> list[dict[str, Any]]:
        """按每笔 trade 的 timestamp 在特征帧中查找最接近的 bar 的因子值。"""
        if not trades:
            return []

        # 特征帧索引转毫秒，用于快速查找
        idx_ms = pd.to_datetime(feat_df.index, utc=True).tz_convert("UTC").asi8 // 1_000_000
        result: list[dict[str, Any]] = []
        for trade in trades:
            ts = trade.get("timestamp")
            if ts is None:
                result.append({})
                continue
            # 后端 trade timestamp 可能是秒级或毫秒级，统一转毫秒
            ts_ms = int(ts) if int(ts) > 10_000_000_000 else int(ts) * 1000
            # 找 <= ts_ms 的最大索引位置
            pos = int(idx_ms.searchsorted(ts_ms, side="right")) - 1
            if pos < 0 or pos >= len(idx_ms):
                result.append({})
                continue
            row = feat_df.iloc[pos]
            entry: dict[str, Any] = {
                "timestamp": int(idx_ms[pos]),
                "formatted_time": pd.to_datetime(feat_df.index[pos], utc=True).strftime("%Y-%m-%d %H:%M:%S"),
            }
            for col in feat_df.columns:
                v = row[col]
                entry[col] = None if pd.isna(v) else float(v)
            result.append(entry)
        return result

    @staticmethod
    def _extract_closes(data: Any, idx: pd.Index) -> pd.Series | None:
        """从 loaded_data 的 data（DataFrame）中提取收盘价序列，对齐到 feat_df 索引。

        特征帧索引是 naive datetime64[ns]（factor.engine._timestamps_to_datetime），
        K 线数据索引是 UTC tz-aware DatetimeIndex，必须统一时区再求交集，
        否则 intersection 为空导致归因无法计算。
        """
        if data is None or not isinstance(data, pd.DataFrame) or "close" not in data.columns:
            return None
        try:
            closes = data["close"].copy()
            # 统一到 UTC tz-aware
            if closes.index.tz is None:
                closes.index = closes.index.tz_localize("UTC")
            else:
                closes.index = closes.index.tz_convert("UTC")
            feat_idx = pd.DatetimeIndex(idx)
            if feat_idx.tz is None:
                feat_idx = feat_idx.tz_localize("UTC")
            else:
                feat_idx = feat_idx.tz_convert("UTC")
            common = closes.index.intersection(feat_idx)
            if len(common) < 2:
                return None
            return closes.loc[common]
        except Exception:
            return None

    @staticmethod
    def _extract_thresholds(strategy_params: dict[str, Any]) -> dict[str, dict[str, float]]:
        """从策略参数提取因子阈值（buy_threshold/sell_threshold）。"""
        factor_name = strategy_params.get("factor_name")
        if not factor_name:
            return {}
        thresholds: dict[str, dict[str, float]] = {}
        entry: dict[str, float] = {}
        if "buy_threshold" in strategy_params:
            entry["buy"] = float(strategy_params["buy_threshold"])
        if "sell_threshold" in strategy_params:
            entry["sell"] = float(strategy_params["sell_threshold"])
        if entry:
            thresholds[factor_name] = entry
        return thresholds

    @staticmethod
    def _cn_a_fee_model(engine_config: dict) -> dict[str, Any]:
        """A 股固定费率假设；实现随市场能力收敛到 cn_a profile。"""
        # 函数内 import：避免引擎模块加载时拉起 market 重依赖。
        from market.cn_a.profile import cn_a_fee_model

        return cn_a_fee_model(engine_config)

    @classmethod
    def _positions_from_final(
        cls,
        final_positions: Any,
        currency: str | None = None,
        engine_to_instrument: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """终态持仓字典 → 格式化器消费的 list[dict] 契约。

        Rust/Python 的 ``final_positions`` 都是 ``{instrument_id: quantity}``；
        此前只透传字典而 formatter 只接受 list，导致详情持仓恒为空。旧 legacy
        路径的键可能是 ``('spot','BTC','USDT')`` 或其 repr，必须经本次显式
        映射还原完整 ID；无法归因的键不能默认塞进当前品种。
        """
        if not isinstance(final_positions, dict):
            return []
        mapping = engine_to_instrument or {}
        positions = []
        for raw_identity, quantity in final_positions.items():
            try:
                quantity = float(quantity)
            except (TypeError, ValueError):
                continue
            if abs(quantity) <= 1e-12:
                continue
            instrument_id = cls._instrument_id_from_engine_value(raw_identity, mapping)
            if instrument_id is None:
                # 旧 Python BacktestLoop 直接返回结构化 Instrument 对象时，尝试
                # 其 base/quote 属性；仍无法识别则保留原值供组合层排查。
                base = getattr(raw_identity, "base", None)
                quote = getattr(raw_identity, "quote", None)
                if base is not None and quote is not None:
                    instrument_id = mapping.get(f"{base}/{quote}") or mapping.get(f"{base}/{quote}:SWAP")
            row = {
                "instrument_id": instrument_id or str(raw_identity),
                "quantity": quantity,
                "side": "long" if quantity > 0 else "short",
            }
            if currency:
                row["currency"] = currency
            positions.append(row)
        return positions

    def _convert_backtest_result(
        self,
        result,
        currency: str | None = None,
        engine_to_instrument: dict[str, str] | None = None,
    ) -> dict:
        """将 BacktestResult 对象转换为字典格式（兼容原有 API）"""
        return {
            "initial_capital": result.final_nav - result.total_pnl,
            "final_nav": result.final_nav,
            "total_pnl": result.total_pnl,
            "max_drawdown": result.max_drawdown,
            "max_drawdown_pct": result.max_drawdown_pct,
            "nav_peak": result.nav_peak,
            "orders_accepted": result.orders_accepted,
            "orders_rejected": result.orders_rejected,
            "orders_rejected_by_reason": dict(getattr(result, "orders_rejected_by_reason", {}) or {}),
            "orders_cancelled": result.orders_cancelled,
            "fills": result.fills,
            "total_orders": result.total_orders,
            "events_processed": result.events_processed,
            "duration_secs": result.duration_secs,
            "win_rate": result.win_rate,
            "sharpe_ratio": result.sharpe_ratio,
            "total_fees": result.total_fees,
            "trade_count": len(result.trade_records),
            "trades": list(result.trade_records),
            # 逐笔成交明细：unclosed 对账与 RL 兜底表的数据源，丢掉则指标卡计数无明细可对
            "fills_detail": list(getattr(result, "fills_detail", []) or []),
            "positions": self._positions_from_final(
                getattr(result, "final_positions", {}), currency, engine_to_instrument
            ),
            "equity_curve": list(result.equity_curve),
            "data_start_ns": result.data_start_ns,
            "data_end_ns": result.data_end_ns,
            "bar_count": result.bar_count,
            "liquidation_events": list(result.liquidation_events),
            "insurance_fund_loss": result.insurance_fund_loss,
            "price_basis": result.price_basis,
            # 生效保证金回显：详情页据此核对「杠杆/档位是否真的生效」
            "margin_applied": result.margin_applied,
            "margin_specs_effective": list(result.margin_specs_effective),
            "liquidation_count": result.liquidation_count,
            "shortfall_count": result.shortfall_count,
            # IF 独立账本报告必须随原始结果进入 formatter；旧市场/旧结果为 None。
            "futures": getattr(result, "futures", None),
        }

    # ─── Rust 原生回测路径（axon_quant.worker.Kernel / legacy BacktestRunner） ───

    def _run_rust_single(
        self,
        strategy,
        df: pd.DataFrame,
        instrument_id: str,
        init_cash: float,
        force_liquidate: bool = False,
        feature_dataframe: pd.DataFrame | None = None,
        funding_df: pd.DataFrame | None = None,
        futures: bool = False,
        settle: str = "usd_margin",
        contract_size: float = 1.0,
        margin_specs: dict | None = None,
        interval: str | None = None,
        engine_config: dict | None = None,
        on_bar_progress: callable | None = None,
        equity: bool = False,
        sell_extra_fee_rate: float | None = None,
        buy_extra_fee_rate: float | None = None,
        equity_currency: str = "CNY",
        equity_lot_size: float = 100.0,
        equity_t_plus_one: bool = True,
        future_spec: dict | None = None,
        futures_account: dict | None = None,
    ) -> BacktestResult:
        """Rust 原生回测：内核逐 bar 编排策略，结果映射回 QuantCell 契约。

        编排器由 `_make_rust_runner` 按 `engine_config['runner']` 选择（默认内核）。
        与 BacktestLoop 路径的差异仅在编排层（循环在 Rust 侧而非 Python 逐 bar），
        两者共用同一个 axon BacktestEngine，撮合语义一致。

        - `feature_dataframe`：逐 bar 因子帧 → 转成 per-bar state（`state["features"]` +
          `cross_sectional_rank`），Rust 侧透传给 Python 策略；
        - `funding_df` + `futures`：期货资金费查找表（键为 bar 纳秒时间戳）→ Rust 逐 bar 结算；
        - `settle` + `contract_size`：永续品种的保证金结算方式与合约乘数（仅 futures 生效，
          口径由调用方给出，见 run_backtest 里的 market 推导与 ponytail 说明）；
        - `margin_specs`：每品种保证金规格（key 为 BASE/QUOTE），None/空 = 不启用保证金模拟；
        - `interval`：真实 K 线周期（内核派生收市时刻用），None = 内核默认。
        """
        from strategy.rust_adapter import RustStrategyAdapter

        # 与 BacktestLoop 一致：先做 K 线清洗归一（单调时间/无 NaN/Inf）。
        # IF 的 settle 是账务必需列，必须随排序/去重一起保留，不能清洗后再按
        # 原 df 行号取（顺序可能已变化），也不能用 close 或 0 兜底。
        df = clean_ohlcv_df(df, extra_columns=("settle",) if futures_account is not None else ())
        if futures_account is not None:
            if "settle" not in df.columns:
                raise ValueError(f"{instrument_id} 缺少官方 settle 列，禁止用 close 替代")
            missing_settle = df["settle"].isna() | (df["settle"] <= 0)
            if bool(missing_settle.any()):
                raise ValueError(f"{instrument_id} 存在缺失或非正的官方 settle，禁止启动期货结算")
        bars = self._df_to_rust_bars(df)
        bar_ts_list = [b["timestamp"] for b in bars]
        # margin_specs 与 bars/state/funding 一样使用完整 instrument_id；
        # axon 注册表负责把它转换为撮合器内部的结构化合约键。
        margin_by_instrument: dict[str, dict] = dict(margin_specs or {})
        states_by_instrument = self._build_rust_states(feature_dataframe, bar_ts_list, instrument_id)
        funding_by_instrument = self._build_rust_funding(funding_df, instrument_id, futures)

        runner = _make_rust_runner(
            initial_cash=init_cash,
            futures=futures,
            force_liquidate=force_liquidate,
            settle=settle,
            contract_size=contract_size,
            interval=interval,
            engine_config=engine_config,
            equity=equity,
            sell_extra_fee_rate=sell_extra_fee_rate,
            buy_extra_fee_rate=buy_extra_fee_rate,
            equity_currency=equity_currency,
            equity_lot_size=equity_lot_size,
            equity_t_plus_one=equity_t_plus_one,
            future_specs={instrument_id: future_spec} if future_spec else None,
        )
        # instrument_id 显式传给适配器：多品种「独立资金池」分支可能复用同一个策略实例，
        # 而本次回测品种由入参 instrument_id 指定。适配器同步 config/ctx，避免查持仓串到首品种。
        adapter = RustStrategyAdapter(
            strategy,
            initial_cash=init_cash,
            instrument_id=instrument_id,
            # 杠杆只在适配器乘一次；Rust 侧收到的已是绝对数量。
            # IF 例外：传权益比例，由 Rust 按动态权益和 300 乘数换算整数手。
            leverage=margin_by_instrument.get(instrument_id, {}).get("leverage", 1.0),
            future_target_ratio=bool(future_spec),
        )
        runner.add_strategy(adapter)
        if margin_by_instrument:
            instrument_spec = margin_by_instrument.get(instrument_id)
            runner.with_margin({instrument_id: instrument_spec} if instrument_spec else margin_by_instrument)
        # 统一入口：单品种包装成「单 symbol 网格」（无 None 缺口），与共享资金池同一路径
        # runner.run 会阻塞直到全部 bar 处理完；on_progress 回调在内核 drain_queue 里
        # 每 5% 触发一次，传 (已处理帧数, 总帧数)。legacy BacktestRunner 无 on_progress 参数，
        # 用 getattr 做软降级。
        run_kwargs = {
            "bars_by_instrument_id": {instrument_id: list(bars)},
            "states_by_instrument_id": states_by_instrument,
            "funding_by_instrument_id": funding_by_instrument,
        }
        if on_bar_progress is not None and (engine_config or {}).get("runner") not in ("legacy", "rust"):
            run_kwargs["on_progress"] = on_bar_progress
        if futures_account is not None:
            # bars 必须保留官方 settle 列；_df_to_rust_bars 默认只映射标准 OHLCV，
            # 这里仅为 IF 追加，其他市场不向 Rust 传递额外字段。
            for bar, (_, row) in zip(bars, df.iterrows(), strict=True):
                bar["settle"] = float(row["settle"])
            run_kwargs["future_account"] = futures_account
        rust_result = runner.run(**run_kwargs)
        return self._map_rust_result(rust_result, df, instrument_id)

    def _run_rust_multi(
        self,
        strategies_by_instrument: dict[str, Any],
        entries: dict[str, dict[str, Any]],
        init_cash: float,
        capital_budget: float | None,
        force_liquidate: bool = False,
        futures: bool = False,
        settle: str = "usd_margin",
        contract_size: float = 1.0,
        instrument_class: str = "spot",
        time_range: str | None = None,
        margin_specs: dict | None = None,
        interval: str | None = None,
        engine_config: dict | None = None,
        on_bar_progress: callable | None = None,
    ) -> tuple[dict[str, Any], dict[str, list[dict]], dict[str, int]]:
        """共享资金池：单内核 + N 品种共享账户编排。

        与 ``_run_rust_single`` 的差异：
        - 只跑**一次** ``run``（单 engine、一笔 ``init_cash``），而不是每品种一个内核
        - 各品种 bar 对齐到统一时间网格（``shared_capital_grid``），缺口以 ``None`` 占位
          （Rust 侧前向填充价格参与盯市，但不触发策略决策）
        - 每个品种一个策略实例（共享模式的必要条件：策略内部滚动状态必须按品种隔离）
        - 成交按 ``TradeRecord.instrument`` 拆分回各品种
        - ``margin_specs``：每品种保证金规格（全品种参与，None/空 = 不启用）
        - ``interval``：真实 K 线周期；``engine_config``：决定内核 / legacy 编排器

        Returns:
            (聚合结果 dict, {品种: round-trip 成交列表}, {品种: fills 笔数})
            fills 与 round-trip 条数不同口径（逐笔开/平均计 vs 开平配对），
            详情页「交易次数」沿用引擎 fills 口径，故单独回传
        """
        from backtest.shared_capital_grid import align_bars_to_grid, build_shared_grid
        from strategy.rust_adapter import RustStrategyAdapter

        # 传给内核的 bars/state/funding 均以完整 instrument_id 为键；
        # raw_symbol 只用于加载行情和资金费，不进入引擎身份。
        bars_by_instrument: dict[str, list[dict[str, Any]]] = {}
        engine_to_instrument: dict[str, str] = {}
        raw_by_instrument: dict[str, str] = {}
        for instrument_id, entry in entries.items():
            df = clean_ohlcv_df(entry["data"])
            bars = self._df_to_rust_bars(df)
            bars_by_instrument[instrument_id] = bars
            engine_to_instrument[self._engine_instrument_key(instrument_id)] = instrument_id
            raw_by_instrument[instrument_id] = entry["raw_symbol"]
        grid = build_shared_grid(bars_by_instrument)
        grid_len = len(grid)

        # 2) 按网格对齐 bar（缺口 None，由 Rust 前向填充价格）
        aligned_bars = {
            instrument_id: align_bars_to_grid(bars, grid) for instrument_id, bars in bars_by_instrument.items()
        }

        states_by_instrument: dict[str, list] = {}
        funding_by_instrument: dict[str, dict[int, tuple[float, float]]] = {}
        for instrument_id, entry in entries.items():
            states_by_instrument.update(self._build_rust_states(entry.get("feature_dataframe"), grid, instrument_id))
            funding_by_instrument.update(
                self._build_rust_funding(
                    self._load_funding(raw_by_instrument[instrument_id], instrument_class, time_range),
                    instrument_id,
                    futures,
                )
            )

        # 4) 单编排器注册全部品种的策略适配器（共享同一笔 init_cash）
        runner = _make_rust_runner(
            initial_cash=init_cash,
            futures=futures,
            force_liquidate=force_liquidate,
            settle=settle,
            contract_size=contract_size,
            interval=interval,
            engine_config=engine_config,
        )
        for instrument_id, strategy in strategies_by_instrument.items():
            # 每品种独立杠杆：共享账户下各品种的放大倍数可以不同
            leverage = (margin_specs or {}).get(instrument_id, {}).get("leverage", 1.0)
            runner.add_strategy(
                RustStrategyAdapter(
                    strategy,
                    initial_cash=init_cash,
                    instrument_id=instrument_id,
                    leverage=leverage,
                )
            )
        if margin_specs:
            runner.with_margin(margin_specs)

        run_kwargs = {
            "bars_by_instrument_id": aligned_bars,
            "states_by_instrument_id": states_by_instrument or None,
            "funding_by_instrument_id": funding_by_instrument or None,
            "capital_budget": capital_budget,
        }
        if on_bar_progress is not None and (engine_config or {}).get("runner") not in ("legacy", "rust"):
            run_kwargs["on_progress"] = on_bar_progress
        rust_result = runner.run(**run_kwargs)

        # 5) 结果映射：共享账户没有单一 df，数据时间范围显式取网格端点
        agg = self._convert_backtest_result(
            self._map_rust_result(
                rust_result,
                None,
                "PORTFOLIO",
                data_range=(grid[0], grid[-1]) if grid_len else (0, 0),
            ),
            engine_to_instrument=engine_to_instrument,
        )

        # 6) 成交按 instrument 拆分回完整 ID；无法识别的合约不能随便归到某个品种。
        engine_to_qc = engine_to_instrument
        per_instrument_raw: dict[str, list[dict]] = {instrument_id: [] for instrument_id in entries}
        for tr in list(rust_result.trades):
            instrument_id = self._instrument_id_from_engine_value(
                tr.get("instrument_id") or tr.get("instrument"), engine_to_qc
            )
            if instrument_id is not None:
                per_instrument_raw[instrument_id].append(tr)

        per_instrument_trades = {
            instrument_id: BacktestLoop._format_round_trip_trades(raw, instrument_id, list(rust_result.fills_detail))
            for instrument_id, raw in per_instrument_raw.items()
        }
        # 6b. 成交笔数按 fills_detail 的 instrument 拆分：`trade_records` 是开平配对后的
        #     round-trip（条数≠fill 数），而详情页「交易次数」沿用引擎 fills 口径（开+平各计一笔），
        #     只有逐笔 fill 明细能精确归属到品种，且各品种之和 == 账户总 fills。
        per_instrument_fills: dict[str, int] = dict.fromkeys(entries, 0)
        for fr in list(rust_result.fills_detail):
            instrument_id = self._instrument_id_from_engine_value(
                fr.get("instrument_id") or fr.get("instrument"), engine_to_qc
            )
            if instrument_id is not None:
                per_instrument_fills[instrument_id] += 1
        return agg, per_instrument_trades, per_instrument_fills

    @staticmethod
    def _build_rust_states(
        feature_dataframe: pd.DataFrame | None,
        bar_ts_list: list[int],
        engine_key: str,
    ) -> dict[str, list]:
        """因子帧 → 当前 axon 引擎键的 per-bar state 列表。

        口径对齐 BacktestLoop 的 feature_lookup：DatetimeIndex 按纳秒建键，
        整数索引按原值建键；无匹配 bar 的 state 置 None（不注入，保持 ctx 上次值）。
        """
        if feature_dataframe is None or feature_dataframe.empty:
            return {}

        if isinstance(feature_dataframe.index, pd.DatetimeIndex):
            lookup = {int(pd.Timestamp(i).timestamp() * 1_000_000_000): row for i, row in feature_dataframe.iterrows()}
        else:
            lookup = {int(i): row for i, row in feature_dataframe.iterrows()}

        per_bar: list[dict | None] = []
        for ts in bar_ts_list:
            row = lookup.get(ts)
            if row is None:
                per_bar.append(None)
                continue
            # cross_sectional_rank 不进 features，改由 bar 承载（对齐 BacktestLoop）
            feats = {str(k): float(v) for k, v in row.items() if k != "cross_sectional_rank" and pd.notna(v)}
            state: dict = {"features": feats}
            rank_v = row.get("cross_sectional_rank")
            if rank_v is not None and pd.notna(rank_v):
                state["cross_sectional_rank"] = int(rank_v)
            per_bar.append(state)

        return {engine_key: per_bar}

    @staticmethod
    def _build_rust_funding(
        funding_df: pd.DataFrame | None,
        engine_key: str,
        futures: bool,
    ) -> dict[str, dict[int, tuple[float, float]]]:
        """资金费率 DataFrame → 当前 axon 引擎键的查找表。

        仅期货模式构建；键为 bar 纳秒时间戳，Rust 侧命中即入队结算。
        """
        if not futures or funding_df is None or funding_df.empty:
            return {}
        sched: dict[int, tuple[float, float]] = {}
        for ts_idx, row in funding_df.iterrows():
            ts_ns = int(pd.Timestamp(ts_idx).timestamp() * 1_000_000_000)
            rate = float(row.get("funding_rate", 0.0) or 0.0)
            mark = float(row.get("mark_price", 0.0) or 0.0)
            sched[ts_ns] = (rate, mark)
        return {engine_key: sched}

    @staticmethod
    def _df_to_rust_bars(df: pd.DataFrame) -> list[dict[str, Any]]:
        """OHLCV DataFrame → Rust BacktestRunner 期望的 bar dict 列表（纳秒时间戳）。

        列名统一小写；时间列优先 "timestamp"，否则取首列。
        """
        out = df.reset_index()
        out.columns = [str(c).lower() for c in out.columns]
        time_col = "timestamp" if "timestamp" in out.columns else out.columns[0]
        # DatetimeIndex → int64 纳秒（as_unit 显式定标，避免原 dtype 单位漂移）
        ts_ns = pd.to_datetime(out[time_col], utc=True).dt.as_unit("ns").astype("int64").tolist()
        volume = out["volume"] if "volume" in out.columns else pd.Series(0.0, index=out.index)
        return [
            {
                "timestamp": int(ts_ns[i]),
                "open": float(out["open"].iloc[i]),
                "high": float(out["high"].iloc[i]),
                "low": float(out["low"].iloc[i]),
                "close": float(out["close"].iloc[i]),
                "volume": float(volume.iloc[i]),
            }
            for i in range(len(out))
        ]

    @staticmethod
    def _map_rust_result(
        rust_result,
        df: pd.DataFrame | None,
        instrument_id: str,
        data_range: tuple[int, int] | None = None,
    ) -> BacktestResult:
        """Rust BacktestResult → QuantCell BacktestResult（口径与 BacktestLoop 完全一致）。

        关键换算：max_drawdown_pct / win_rate 由引擎的小数形式 ×100 转显示口径。
        `data_range`：共享模式没有单一 df（`df=None`），由调用方显式给出数据时间范围
        （网格端点纳秒）；独立模式不传，保持既有 df 推导口径不变。
        """
        raw_max_dd_pct = float(rust_result.max_drawdown_pct)
        max_drawdown_usd = float(rust_result.nav_peak) * raw_max_dd_pct

        # 0.21.0 起引擎同时携带 balance 曲线；旧 wheel 无该属性时退化为 0（不画存款曲线）
        equity_curve = EventDrivenBacktestService.nav_curves_to_equity(
            rust_result.bar_nav_curve, getattr(rust_result, "bar_balance_curve", None)
        )
        sharpe_ratio = float(rust_result.sharpe_ratio)
        if str(instrument_id).endswith((".XSHG", ".XSHE")):
            sharpe_ratio = _annualized_sharpe_from_nav(rust_result.bar_nav_curve, 252.0)

        trade_records = BacktestLoop._format_round_trip_trades(
            list(rust_result.trades), instrument_id, list(rust_result.fills_detail)
        )

        # 数据时间范围：显式 data_range（共享模式取网格端点）优先，其次 timestamp 列，
        # 最后从 DatetimeIndex 推导（与 BacktestLoop.run 口径一致）
        if data_range is not None:
            data_start_ns, data_end_ns = int(data_range[0]), int(data_range[1])
        elif df is None or len(df) == 0:
            data_start_ns = 0
            data_end_ns = 0
        elif "timestamp" in df.columns:
            data_start_ns = int(df["timestamp"].iloc[0])
            data_end_ns = int(df["timestamp"].iloc[-1])
        else:
            data_start_ns = int(pd.Timestamp(df.index[0]).timestamp() * 1e9)
            data_end_ns = int(pd.Timestamp(df.index[-1]).timestamp() * 1e9)

        # 保证金相关字段：旧 wheel 没有这些属性，getattr 兜底保证向后兼容。
        # 单标的在这里把引擎 symbol/Instrument 收敛为完整 ID；组合聚合行保留到
        # _format_results，由本次多标的显式映射统一解析，避免错误归因。
        from backtest.result_formatter_service import ResultFormatterService

        identity_map: dict[str, str] = {}
        if instrument_id != "PORTFOLIO":
            try:
                current_engine_key = EventDrivenBacktestService._engine_instrument_key(instrument_id)
            except ValueError:
                # 私有静态方法的历史直接调用可能传 raw；仅用于解析本次引擎行。
                from vocab import expand_symbol

                current_engine_key = expand_symbol(instrument_id)
            identity_map = {current_engine_key: instrument_id}
        liquidation_events = ResultFormatterService._normalize_engine_rows(
            getattr(rust_result, "liquidation_events", []) or [],
            instrument_id,
            identity_map,
        )
        raw_specs = getattr(rust_result, "margin_specs_effective", None) or []
        margin_specs_effective = ResultFormatterService._normalize_engine_rows(
            raw_specs,
            instrument_id,
            identity_map,
        )

        return BacktestResult(
            total_pnl=float(rust_result.total_pnl),
            total_orders=int(rust_result.orders_accepted) + int(rust_result.orders_rejected),
            fills=int(rust_result.fills),
            final_nav=float(rust_result.final_nav),
            max_drawdown=max_drawdown_usd,
            orders_accepted=int(rust_result.orders_accepted),
            orders_rejected=int(rust_result.orders_rejected),
            orders_rejected_by_reason={
                str(reason): int(count)
                for reason, count in (getattr(rust_result, "orders_rejected_by_reason", None) or {}).items()
            },
            # 撤单计数：末日撤单、复核撤销、策略撤单都计入，保证守门行为可观测
            orders_cancelled=int(getattr(rust_result, "orders_cancelled", 0) or 0),
            events_processed=int(rust_result.events_processed),
            duration_secs=float(rust_result.duration_secs),
            total_fees=float(rust_result.total_fees),
            win_rate=float(rust_result.win_rate) * 100.0,
            sharpe_ratio=sharpe_ratio,
            nav_peak=float(rust_result.nav_peak),
            max_drawdown_pct=raw_max_dd_pct * 100.0,
            trade_records=trade_records,
            equity_curve=equity_curve,
            data_start_ns=data_start_ns,
            data_end_ns=data_end_ns,
            bar_count=len(df) if df is not None else 0,
            final_positions=dict(rust_result.final_positions),
            # 逐笔成交明细接回：指标卡 fills 计数的数据源就是它，缺了明细则详情页无法对账
            fills_detail=[dict(f) for f in getattr(rust_result, "fills_detail", []) or []],
            liquidation_events=liquidation_events,
            insurance_fund_loss=float(getattr(rust_result, "insurance_fund_loss", 0.0) or 0.0),
            price_basis=getattr(rust_result, "price_basis", "close") or "close",
            margin_applied=bool(getattr(rust_result, "margin_applied", False)),
            margin_specs_effective=margin_specs_effective,
            # 旧 wheel 无计数时按事件条数兜底，避免详情页出现「有强平记录但 0 次」
            liquidation_count=int(getattr(rust_result, "liquidation_count", 0) or 0),
            shortfall_count=int(getattr(rust_result, "shortfall_count", 0) or 0),
            futures=getattr(rust_result, "futures", None),
        )

    @staticmethod
    def nav_curves_to_equity(nav_curve, balance_curve=None) -> list[dict[str, Any]]:
        """逐 bar NAV 曲线 → 前端 EquityChart 的 equity_curve 记录。

        `nav_curve` / `balance_curve` 为引擎的 (ns, float) 对序列（bar_nav_curve /
        bar_balance_curve，逐帧对齐）；balance 缺帧或为 None 时置 0。供 kernel 路径
        与 RL 模型回测任务共用（RL 侧经 rl.kernel_backtest 的 pass-through dict 传入）。
        """
        raw_balance = balance_curve or []
        equity_curve = []
        for idx, (ts_ns, nav) in enumerate(nav_curve):
            dt_str = datetime.fromtimestamp(ts_ns / 1e9, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            nav_float = float(nav)
            balance_float = float(raw_balance[idx][1]) if idx < len(raw_balance) else 0.0
            equity_curve.append(
                {
                    "datetime": dt_str,
                    "equity": nav_float,
                    "balance": balance_float,
                    "formatted_time": dt_str,
                    "timestamp": int(ts_ns / 1e6),  # 毫秒级时间戳
                }
            )
        return equity_curve

    @staticmethod
    def _klines_to_records(df: pd.DataFrame) -> list[dict[str, Any]]:
        """清洗后的 K 线 DataFrame → JSON 友好的 list[dict]（回放页 kline_data）

        klinecharts 要求毫秒时间戳，同时附 formatted_time 便于排障。
        """
        import json as _json

        out = df.reset_index()
        out.columns = [str(c).lower() for c in out.columns]
        time_col = "timestamp" if "timestamp" in out.columns else out.columns[0]
        ts = pd.to_datetime(out[time_col], utc=True)
        # klinecharts 要求毫秒；先统一到 ms 精度再取整数值，
        # 避免 astype("int64") 直接取原 dtype(usize/ns/s) 单位漂移
        out[time_col] = ts.dt.as_unit("ms").astype("int64").tolist()
        out["formatted_time"] = ts.dt.strftime("%Y-%m-%d %H:%M:%S")
        # to_dict 后 ndarray 不利于 JSON 序列化，先转 records 再 round-trip 保证纯 JSON 类型
        return _json.loads(out.to_json(orient="records", date_format="iso"))

    @staticmethod
    def _parse_symbol(symbol: str) -> tuple[str, str]:
        """
        解析交易对符号，提取基础货币和计价货币

        Args:
            symbol: 交易对符号（如 "BTCUSDT", "BTC/USDT", "BTC-USDT"）

        Returns:
            tuple: (base, quote) 如 ("BTC", "USDT")
        """
        for sep in ["/", "-", "_"]:
            if sep in symbol:
                parts = symbol.split(sep)
                return parts[0].upper(), parts[1].upper()
        if len(symbol) > 3:
            return symbol[:3].upper(), symbol[3:].upper()
        # 短符号(如 "ETH")直接视为 base,quote 兜底 USDT;
        # 不能返回嵌套 tuple,否则 base, quote = ... 解包时 quote 是 tuple
        return symbol.upper(), "USDT"

    def _load_funding(self, symbol: str, instrument_class: str, time_range: str | None):
        """仅加密永续加载资金费率 DataFrame 供引擎透传结算。"""
        if instrument_class != "swap":
            return None
        start = end = None
        if time_range:
            try:
                from utils.validation import parse_time_range

                s, e = parse_time_range(time_range)
                start = s.strftime("%Y-%m-%d") if s else None
                end = e.strftime("%Y-%m-%d") if e else None
            except Exception as exc:
                logger.warning(f"解析资金费率时间范围失败: {exc}")
        try:
            funding_df = self.provider.load_funding_rate(symbol, start=start, end=end)
            if funding_df is None or funding_df.empty:
                logger.warning(f"{symbol} 无资金费率数据，将不进行资金费用结算")
                return None
            return funding_df
        except Exception as exc:
            logger.warning(f"{symbol} 资金费率加载失败，跳过: {exc}")
            return None

    def _format_results(
        self,
        results: dict,
        instrument_ids: list[str],
        timeframe: str,
        strategy_name: str,
        per_instrument_results: dict,
        capital_mode: str = "per_symbol",
        raw_to_instrument: dict[str, str] | None = None,
    ) -> dict:
        """汇总多标的回测结果；对外键一律使用完整 instrument_id。

        Args:
            results: 跨标的聚合后的指标(PnL/fills/fees 累加,data_start 取 min 等)
            per_instrument_results: 每个标的单独的原始结果
            instrument_ids: 请求中的完整标的 ID 列表
            timeframe: 时间周期
            strategy_name: 策略名称
            capital_mode: 资金使用方式。per_symbol=N 个独立资金池（现状口径）；
                shared=组合共享资金池（单账户，各品种条目是同一账户的拆分视图：
                成交派生指标按品种归因，账户级指标保持账户口径）

        Returns:
            多品种汇总 dict
        """
        from backtest.result_formatter_service import ResultFormatterService

        # 计算 portfolio-level 指标(从 per_instrument_results 重算,不能简单 sum 百分比类)
        n = len(per_instrument_results)
        total_pnl = results.get("total_pnl", 0.0)
        shares_equity = capital_mode == "shared"
        # 共享模式：成交数取各品种拆分后之和（引擎聚合值含全部 instrument，口径会偏）
        total_trades = (
            sum(len(r.get("trades", [])) for r in per_instrument_results.values())
            if shares_equity
            else results.get("trade_count", 0)
        )
        total_fills = results.get("fills", 0)

        if shares_equity:
            # 单账户：初始权益即**一笔** init_cash（引擎结果 initial_capital = final_nav - total_pnl），
            # 绝不是 per_symbol × n；initial_capital 缺失/为 0 时由 final_nav - total_pnl 反推，
            # 不 fallback 成 100000 污染组合指标
            final_equity = float(results.get("final_nav") or 0.0)
            initial_equity = float(results.get("initial_capital") or 0.0) or (final_equity - total_pnl)
        else:
            # initial_equity / final_equity:每品种独立资金池(每 run 都 initial_cash 起步)
            # 从实际参与回测的首个品种读初始资金：按请求 symbols[0] 取会在该品种
            # 无数据被剔除时拿到空 dict，fallback 成 100000 污染组合初始权益
            first_result = next(iter(per_instrument_results.values()), {})
            initial_cash_per_symbol = first_result.get("initial_capital", 100000.0)
            initial_equity = initial_cash_per_symbol * n  # N 个独立资金池
            final_equity = initial_equity + total_pnl
        # total_return:百分比
        total_return = (total_pnl / initial_equity * 100.0) if initial_equity > 0 else 0.0

        # win_rate:跨品种重新统计(从 per_symbol 各自的 wins / trades_count 算)
        # 没 trade records 数据时 fallback 到 fills 兜底(撮合成交笔数 = 交易笔数近似)
        winning_trades = 0
        losing_trades = 0
        for r in per_instrument_results.values():
            sym_trades = r.get("trades", [])
            if sym_trades:
                # 有 trade records(开平仓配对)
                for t in sym_trades:
                    pnl = t.get("pnl", 0) if isinstance(t, dict) else 0
                    if pnl > 0:
                        winning_trades += 1
                    elif pnl < 0:
                        losing_trades += 1
            else:
                # 没 trade records,fallback 到 per-symbol 的 win_rate * fills 估算
                sym_wr = r.get("win_rate", 0.0)
                sym_fills = r.get("fills", 0)
                winning_trades += int(sym_wr * sym_fills)
        win_rate = winning_trades / total_trades * 100.0 if total_trades > 0 else 0.0

        # max_drawdown:独立资金池取最大回撤品种的 pct(不该 sum)；共享模式分品种无定义，
        # 直接用引擎给出的单账户聚合值
        if shares_equity:
            max_dd_pct = float(results.get("max_drawdown_pct", 0.0))
        else:
            max_dd_pct = 0.0
            for r in per_instrument_results.values():
                sym_dd = r.get("max_drawdown_pct", 0.0)
                if sym_dd > max_dd_pct:
                    max_dd_pct = sym_dd

        # sharpe_ratio:共享模式单账户夏普由引擎聚合给出（分品种加权在此无意义）；
        # 独立模式仍按 fills 加权平均
        if shares_equity:
            sharpe_ratio = float(results.get("sharpe_ratio", 0.0))
        elif n == 1:
            sharpe_ratio = first_result.get("sharpe_ratio", 0.0)
        else:
            if total_fills > 0:
                sharpe_ratio = (
                    sum(r.get("sharpe_ratio", 0.0) * r.get("fills", 0) for r in per_instrument_results.values())
                    / total_fills
                )
            else:
                sharpe_ratio = sum(r.get("sharpe_ratio", 0.0) for r in per_instrument_results.values()) / n

        # 填充 results 的 portfolio-level 字段,让 output_results 能读到
        # (原本只有 sum/min/max 字段,initial_equity/win_rate 等需显式计算)
        results["initial_equity"] = initial_equity
        results["final_equity"] = final_equity
        results["total_return"] = total_return
        results["win_rate"] = win_rate
        results["max_drawdown"] = max_dd_pct  # 用 pct 字段(百分比,单位一致)
        results["sharpe_ratio"] = sharpe_ratio

        # P1-05：组合级 PBO（CSCV 过拟合概率）。输入 = 独立资金池下各品种权益曲线的
        # 逐 bar log 收益，按时间戳对齐为 T×N 矩阵（列为"策略"，即品种）。共享资金池
        # 下各品种条目的 equity_curve 是同一账户曲线的复制，列间无差异（没有可比对象），
        # 保持 None；单品种同理由 pbo() 内部的列数防御返回 None
        pbo_value = None
        if not shares_equity and len(per_instrument_results) >= 2:
            ret_cols = {}
            for sym, r in per_instrument_results.items():
                ts_list, ret_list, _ = robustness.curve_returns(r.get("equity_curve"))
                ret_cols[sym] = pd.Series(ret_list, index=ts_list)
            pbo_value = robustness.pbo(pd.DataFrame(ret_cols))
        results["robustness_pbo"] = pbo_value

        # portfolio 级别的 metrics 使用聚合数据格式化
        # format_axon_results 按 initial_capital/final_nav/max_drawdown_pct 取数，
        # 聚合 dict 里的对应键是 initial_equity/final_equity/max_drawdown，
        # 必须改名注入，否则 fallback 到 100000/0.0，组合指标与权益曲线互相矛盾
        # 组合（「全部」）视图也需要真实输入，否则 SQN/凯利/暴露时间/波动率/平均回撤
        # 等派生指标在组合视图恒为 0。成交取各品种拼接；曲线：共享模式即单账户曲线，
        # 独立资金池模式按时间戳并集对齐后逐点求和（复用读取侧同一函数）
        merged_trades = [t for r in per_instrument_results.values() for t in (r.get("trades") or [])]
        if shares_equity:
            merged_curve = list(results.get("equity_curve") or [])
        else:
            # 函数内 import：backtest.service 在模块级 import engine_service，避免循环导入
            from backtest.service import BacktestService

            # 只喂 dict 点：_merge_equity_curves 的契约是 list[dict]，历史/合成
            # 结果里残缺的非 dict 点（如旧写法 [(ts, equity)]）直接跳过，避免其 .get 崩
            merged_curve = BacktestService._merge_equity_curves(
                [
                    [p for p in (r.get("equity_curve") or []) if isinstance(p, dict)]
                    for r in per_instrument_results.values()
                ]
            )

        # 保证金字段：组合视图必须带全量强平事件。共享模式的聚合 dict 直接含全账户事件；
        # 独立资金池模式下聚合 dict 只有标量（_accumulate_symbol_metrics 跳过列表），
        # 需从各品种结果拼接，否则「全部」视图看不到任何强平记录。
        if shares_equity:
            portfolio_events = results.get("liquidation_events")
            portfolio_events = portfolio_events if isinstance(portfolio_events, list) else []
            portfolio_insurance_loss = float(results.get("insurance_fund_loss") or 0.0)
        else:
            portfolio_events = [
                e
                for r in per_instrument_results.values()
                for e in (r.get("liquidation_events") or [])
                if isinstance(e, dict)
            ]
            # 各品种是独立资金池，穿仓损失按品种相加即总损失
            portfolio_insurance_loss = sum(
                float(r.get("insurance_fund_loss") or 0.0) for r in per_instrument_results.values()
            )
        portfolio_price_basis = str(results.get("price_basis") or "close")
        # 生效保证金回显：共享账户直接取聚合结果；独立资金池模式下聚合 dict 只有标量，
        # 需从各品种结果合并（各品种是同一批配置，按品种拼接即可覆盖全部生效规格）
        if shares_equity:
            portfolio_margin_applied = bool(results.get("margin_applied"))
            portfolio_margin_specs = [
                dict(spec) for spec in (results.get("margin_specs_effective") or []) if isinstance(spec, dict)
            ]
            portfolio_liquidation_count = int(results.get("liquidation_count") or 0)
            portfolio_shortfall_count = int(results.get("shortfall_count") or 0)
        else:
            portfolio_margin_applied = any(bool(r.get("margin_applied")) for r in per_instrument_results.values())
            portfolio_margin_specs = [
                dict(spec)
                for r in per_instrument_results.values()
                for spec in (r.get("margin_specs_effective") or [])
                if isinstance(spec, dict)
            ]
            portfolio_liquidation_count = len(portfolio_events)
            portfolio_shortfall_count = sum(int(r.get("shortfall_count") or 0) for r in per_instrument_results.values())
        if shares_equity:
            # 共享账户的聚合结果只累计一次订单计数；不能从复制到各品种的条目求和。
            portfolio_rejection_reasons = dict(results.get("orders_rejected_by_reason") or {})
            portfolio_positions = list(results.get("positions") or [])
        else:
            portfolio_rejection_reasons = {}
            for raw in per_instrument_results.values():
                for reason, count in (raw.get("orders_rejected_by_reason") or {}).items():
                    portfolio_rejection_reasons[reason] = portfolio_rejection_reasons.get(reason, 0) + int(count or 0)
            portfolio_rejection_reasons = dict(sorted(portfolio_rejection_reasons.items()))
            # 独立资金池的聚合指标会跳过 positions 列表，组合视图需从各品种合并。
            portfolio_positions = [
                position
                for raw in per_instrument_results.values()
                for position in (raw.get("positions") or [])
                if isinstance(position, dict)
            ]
        portfolio_payload = ResultFormatterService.format_axon_results(
            results={
                **results,
                "positions": portfolio_positions,
                "initial_capital": initial_equity,
                "final_nav": final_equity,
                "max_drawdown_pct": max_dd_pct,
                "trades": merged_trades,
                "equity_curve": merged_curve,
                "liquidation_events": portfolio_events,
                "insurance_fund_loss": portfolio_insurance_loss,
                "price_basis": portfolio_price_basis,
                "margin_applied": portfolio_margin_applied,
                "margin_specs_effective": portfolio_margin_specs,
                "liquidation_count": portfolio_liquidation_count,
                "shortfall_count": portfolio_shortfall_count,
                "orders_rejected_by_reason": portfolio_rejection_reasons,
            },
            instrument_id="PORTFOLIO",
            timeframe=timeframe,
            strategy_name=strategy_name,
            engine_to_instrument=self._engine_to_instrument_map(instrument_ids),
        ).get("portfolio", {})
        # 组合条目：trades 保留各品种拼接（formatter 的盈利/亏损、盈亏比、最佳/最差交易
        # 全部从 trades 现算，置空会退化成「盈利 0 / 亏损=trade_count / 盈亏比 0」的假值）；
        # 上面传入的合并曲线只用于计算派生指标（平均回撤/年化波动率），组合条目的曲线
        # 维持既有形状——共享模式回填单账户曲线，独立模式留空（读取侧 build_portfolio_view
        # 自行按时间戳并集合并，避免结果 JSON 额外膨胀）
        portfolio_payload["equity_curve"] = list(results.get("equity_curve") or []) if shares_equity else []

        # 品种条目：共享账户下每个条目都复制了全账户事件，必须按品种拆分，
        # 否则切换品种时看到的是所有品种的强平记录（独立资金池模式的条目自带本品种事件，
        # 过滤后不变，顺手统一两条路径的口径）。
        # 只遍历实际参与回测的标的：无数据标的不在 per_instrument_results 里。
        results_by_instrument: dict[str, dict[str, Any]] = {}
        futures_by_instrument: dict[str, dict[str, Any]] = {}
        for instrument_id, raw in per_instrument_results.items():
            entry_events = self._filter_liquidation_events(
                raw.get("liquidation_events"),
                instrument_id,
                self._engine_to_instrument_map(instrument_ids),
            )
            entry_results = {
                **raw,
                "instrument_id": instrument_id,
                # 共享账户的 raw 含全部品种持仓，品种视图必须按完整 ID 过滤；
                # 独立资金池模式下过滤不改变本品种持仓。
                "positions": [
                    position
                    for position in (raw.get("positions") or [])
                    if isinstance(position, dict) and position.get("instrument_id") == instrument_id
                ],
                "liquidation_events": entry_events,
                # 计数按过滤后的本标的事件重算：共享账户的 raw 是全账户计数。
                "liquidation_count": len(entry_events),
            }
            formatted = ResultFormatterService.format_axon_results(
                results=entry_results,
                instrument_id=instrument_id,
                timeframe=timeframe,
                strategy_name=strategy_name,
                engine_to_instrument=self._engine_to_instrument_map(instrument_ids),
            )
            formatted_entry = formatted.get(f"{instrument_id}_{timeframe}", {})
            if raw.get("market_metadata"):
                formatted_entry["market_metadata"] = raw["market_metadata"]
                formatted_entry["currency"] = raw["market_metadata"]["currency"]
            if isinstance(raw.get("futures"), dict):
                # 每个 IF 合约是独立资金池；组合层只按 ID 建立索引，不合并现金、
                # 持仓或结算流水，避免制造一个不存在的共享保证金账户。
                futures_report = raw["futures"]
                formatted_entry["futures"] = futures_report
                futures_by_instrument[instrument_id] = futures_report
            results_by_instrument[instrument_id] = formatted_entry

        # 证券组合账户币种：取首个含 market_metadata 的品种（多标的同市场）。
        equity_meta = next(
            (r.get("market_metadata") for r in per_instrument_results.values() if r.get("market_metadata")),
            None,
        )
        return {
            "strategy_name": strategy_name,
            "instrument_ids": instrument_ids,
            "timeframe": timeframe,
            "is_multi_instrument": True,
            # 资金使用方式：组合视图/回放按模式切换聚合口径。
            "capital_mode": capital_mode,
            "results_by_instrument": results_by_instrument,
            "portfolio": {
                **portfolio_payload,
                **({"futures": futures_by_instrument} if futures_by_instrument else {}),
            },
            # 保留 _meta 和 account 信息
            "_meta": {
                "engine": "axon",
                "strategy": strategy_name,
                "timestamp": int(datetime.now().timestamp()),
                "formatted_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
            "account": {
                "starting_balance": initial_equity,
                "final_nav": final_equity,
                "total_pnl": total_pnl,
                **({"currency": equity_meta["currency"]} if equity_meta else {}),
                "liquidation_events": portfolio_events,
                "insurance_fund_loss": portfolio_insurance_loss,
                "price_basis": portfolio_price_basis,
                "margin_applied": portfolio_margin_applied,
                "margin_specs_effective": portfolio_margin_specs,
                "liquidation_count": portfolio_liquidation_count,
                "shortfall_count": portfolio_shortfall_count,
                **({"futures": futures_by_instrument} if futures_by_instrument else {}),
            },
        }
