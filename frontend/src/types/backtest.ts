/**
 * 回测模块类型定义
 * 集中管理回测相关的所有类型接口
 */

// 方向词汇值域事实源：生成的 vocab.generated.ts（P2-5），不再散写 'buy' | 'sell'
import type { Side } from './vocab.generated';
import type { InstrumentId } from '@/utils/instrumentId';

// 回放数据中的 K 线原始字段（后端字段名与前端类型存在差异，按 index signature 兜底）
export interface ReplayKline {
  time?: string | number;
  timestamp?: number | string;
  open?: number;
  high?: number;
  low?: number;
  close?: number;
  volume?: number;
  [key: string]: unknown;
}

// 逐笔成交（引擎 fill_detail 关联后的展示契约）
export interface TradeFill {
  fill_id: number;
  side: Side;
  offset: 'open' | 'close';
  price: number;
  quantity: number;
  timestamp: number;
  formatted_time: string;
  status: 'filled';
}

// 交易数据接口（round-trip 成交契约，与后端 _format_round_trip_trades 输出一一对应）
// 注意：2026-07-25 起引擎只产出该格式；旧结果无成交明细，由详情页空态提示
// 2026-10-20 契约调整：side → entry_side，新增 exit_side / direction 语义（多空）/ fills
export interface Trade {
  trade_id: string;
  instrument_id: InstrumentId;
  timestamp: number;        // 开仓时间（秒级）
  formatted_time: string;   // 开仓展示时间
  entry_time: string;       // 开仓 ISO UTC
  exit_time: string | null;       // 平仓 ISO UTC（未配对行无平仓 → null）
  exit_timestamp: number | null;  // 平仓时间（秒级）
  entry_price: number;
  exit_price: number;
  quantity: number;        // 成交数量（原 size，迁移 42 契约对齐 quantity canonical）
  pnl: number;
  return_pct: number;
  direction: 'long' | 'short' | null;   // 持仓方向；null = 未配对（Worker 分组视图）
  entry_side: Side;    // 开仓方向
  exit_side: Side;     // 平仓方向
  status: 'closed' | 'unpaired';        // 回测恒为 closed
  entry_fill_ids: number[];      // 构成该持仓的开仓 fill id
  exit_fill_ids: number[];       // 平仓 fill id 列表（FLAT_TO_FLAT 下可能多条）
  fills: TradeFill[];            // 逐笔成交明细
}

// 权益数据接口（字段小写，与后端 equity_curve 点契约对齐）
export interface EquityData {
  datetime: string;
  equity: number;
}

// 回测指标接口
export interface BacktestMetric {
  name: string;
  key: string;
  value: number | string;
}

export interface MarketCorporateActionMetadata {
  status: 'none_detected' | string;
  source: string;
  coverage_start?: string | null;
  coverage_end?: string | null;
}

// 股票市场元数据（cn_a / us 共用）：venue/currency 放宽为 string，market 判别渲染分支
export interface MarketMetadata {
  instrument_id: InstrumentId;
  venue: string;                 // XSHG/XSHE/XNYS/XNAS
  raw_symbol: string;
  currency: string;              // CNY/USD
  market: 'cn_a' | 'us';
  instrument_class: 'equity';
  spec_version: string;
  multiplier: string;
  lot_size: number;
  price_tick: string;
  t_plus_one: boolean;
  source: string;
  adjust: 'raw' | 'qfq' | string;
  interval: '1d' | string;
  row_count: number;
  start_date: string;
  end_date: string;
  provider_version?: string | null;
  corporate_actions?: MarketCorporateActionMetadata;  // cn_a 有；us qfq 无
  limitations: string[];
}

export interface CffexIfMarketMetadata {
  instrument_id?: InstrumentId;
  market?: 'cffex_if' | string;
  instrument_class?: 'futures' | string;
  venue?: string;
  raw_symbol?: string;
  currency?: string;
  multiplier?: number | string | null;
  price_tick?: number | string | null;
  lot_size?: number | null;
  last_trade_date?: string | null;
  source?: string | null;
  provider_version?: string | null;
  spec_version?: string | null;
  interval?: string | null;
  row_count?: number | null;
  start_date?: string | null;
  end_date?: string | null;
  first_trade_date?: string | null;
  last_trade_date_in_data?: string | null;
  requested_start?: string | null;
  requested_end?: string | null;
  requested_start_date?: string | null;
  requested_end_date?: string | null;
  effective_start?: string | null;
  effective_end?: string | null;
  effective_start_date?: string | null;
  effective_end_date?: string | null;
  truncation_reason?: string | null;
  limitations?: string[] | null;
  [key: string]: unknown;
}

export type AnyMarketMetadata = MarketMetadata | CffexIfMarketMetadata;

/** 结算/交割/强平事件保留后端新增字段，表格只读取已知展示键，其余可展开 JSON 核对。 */
export interface FuturesEventRecord {
  timestamp?: number | string | null;
  formatted_time?: string | null;
  date?: string | null;
  trading_date?: string | null;
  instrument_id?: string | null;
  side?: string | null;
  quantity?: number | null;
  qty?: number | null;
  price?: number | null;
  settle_price?: number | null;
  delivery_price?: number | null;
  amount?: number | null;
  fee?: number | null;
  pnl?: number | null;
  settlement_pnl?: number | null;
  margin_used?: number | null;
  available_margin?: number | null;
  equity?: number | null;
  reason?: string | null;
  [key: string]: unknown;
}

export interface FuturesAccountAssumptions {
  margin_rate?: number | null;
  maintenance_margin_rate?: number | null;
  open_fee_rate?: number | null;
  close_fee_rate?: number | null;
  close_today_fee_rate?: number | null;
  delivery_fee_rate?: number | null;
  currency?: string | null;
  multiplier?: number | string | null;
  [key: string]: unknown;
}

/** 期货结果全部可选：旧结果没有 futures 或任何子字段时安全降级为空态。 */
export interface FuturesResult {
  multiplier?: number | string | null;
  last_trade_date?: string | null;
  margin_used?: number | null;
  available_margin?: number | null;
  settlement_pnl?: number | null;
  realized_trade_pnl?: number | null;
  total_fees?: number | null;
  effective_start?: string | null;
  effective_end?: string | null;
  requested_start?: string | null;
  requested_end?: string | null;
  assumptions?: FuturesAccountAssumptions | null;
  account?: FuturesAccountAssumptions | null;
  fee_model?: FuturesAccountAssumptions | null;
  settlements?: FuturesEventRecord[] | null;
  deliveries?: FuturesEventRecord[] | null;
  liquidations?: FuturesEventRecord[] | null;
  [key: string]: unknown;
}

// 股票市场费用模型：cn_a 印花税/过户费与 us 监管费按 market 各自可选
export interface MarketFeeModel {
  currency: string;
  commission_rate: number;
  commission_sides: 'buy_and_sell';
  // cn_a
  stamp_duty_rate?: number;
  stamp_duty_sides?: 'sell_only';
  transfer_fee_rate?: number;
  transfer_fee_sides?: 'buy_and_sell';
  // us
  regulatory_fee_rate?: number;
  regulatory_fee_sides?: 'sell_only';
  scope: string;
}

export type AssetClass = 'crypto' | 'stock' | 'futures';
export type InstrumentClass = 'spot' | 'swap' | 'equity' | 'futures';

export interface InstrumentClassCapability {
  key: InstrumentClass;
  market?: string;        // cn_a/us（stock 双 entry 判别）
  venues?: string[];      // 该 entry 适用 venue
  intervals: string[];
  capital_modes: Array<'per_symbol' | 'shared'>;
  currency: string;
  supports_margin: boolean;
  settle?: string;
  requires_active_spec?: boolean;
  requires_daily_settlement?: boolean;
}

export interface AssetClassCapability {
  key: AssetClass;
  label: string;
  status: 'ready' | 'disabled';
  disabled_reason?: string;
  venues: string[];
  instrument_classes: InstrumentClassCapability[];
}

export interface MarketCapabilities {
  asset_classes: AssetClassCapability[];
}

// 回测配置接口
export interface BacktestConfig {
  asset_class: AssetClass;
  venue: string;
  instrument_ids: InstrumentId[];
  start_time: string;
  end_time: string;
  interval: string;
  initial_cash: number;
  commission: number;
  commission_rate?: number | null;
  stamp_duty_rate?: number;
  transfer_fee_rate?: number;
  regulatory_fee_rate?: number;   // us 监管费（仅卖出）
  market?: 'cffex_if' | string;
  instrument_class?: InstrumentClass;
  currency?: 'CNY' | string;
  runner?: 'kernel' | 'legacy' | 'rust' | 'python' | string;
  /** CFFEX IF 固定保证金/费率假设；集中由 futuresConfig mapper 生成。 */
  futures_account?: FuturesAccountAssumptions;
  capital_mode?: 'per_symbol' | 'shared';   // 资金使用方式：各品种独立资金池 / 组合共享资金池
  // 后端按 asset_class/venue/instrument_ids 推导后回写的只读字段（旧请求不接受）
  base_currency?: string;
  settle?: string;
}

// 策略参数接口
export interface StrategyParam {
  name: string;
  type: string;
  default: unknown;
  description: string;
  required: boolean;
  options?: string[]; // 下拉选项（type=select 时使用）
}

// 策略因子接口
export interface StrategyFactor {
  name: string;
  type?: string;
  description?: string;
  default?: unknown;
}

// 策略接口
export interface Strategy {
  name: string;
  file_name: string;
  file_path: string;
  description: string;
  version: string;
  tags?: string[];
  params: StrategyParam[];
  factors?: StrategyFactor[];
  created_at: string;
  updated_at: string;
}

// 回测任务接口
export interface BacktestTask {
  id: string;
  strategy_name: string;
  created_at: string;
  status: string;
  total_return?: number;
  max_drawdown?: number;
  /** /backtest/list 行附带的统一标的身份 */
  instrument_ids?: InstrumentId[];
  intervals?: string[];
  engine_type?: string;
  updated_at?: string;
  /** 回测区间起止（任务行 config 透传；老任务缺 config 时无此字段，UI 显示「—」） */
  start_time?: string;
  end_time?: string;
  /** 订单数（metrics_summary.metrics.total_trades；v1 旧摘要无此键 → undefined，UI 显示「—」） */
  total_trades?: number;
  /** 策略类型（rule/rl/llm，后端按策略文件 AST 判定；rl_model:/rl_ensemble: 前缀归 rl；
   *  策略已删且无记录 → null，UI 显示「—」，不按名字猜） */
  strategy_kind?: 'rule' | 'rl' | 'llm' | null;
  /** 自选组来源（任务 config.pool_id 原样入库）；非自选组/老任务 → null */
  pool_id?: number | null;
  /** 自选组名（后端按 pool_id 页内批量查 data_pools；池已删 → null） */
  pool_name?: string | null;
  /** 真实执行耗时（秒）：DB started_at/completed_at 齐全才算，否则 null（UI 显示「—」） */
  elapsed_seconds?: number | null;
}

// 回测行内轻摘要接口（GET /backtest/{id}/summary）：任务级字段 + 组合级指标字典，
// 不含 trades/equity 大字段（结果 JSON 可达几百 MB，行点击交互不允许整包传输）
export interface BacktestSummaryData {
  id: string;
  strategy_name: string;
  status: string;
  instrument_ids?: InstrumentId[];
  intervals?: string[];
  engine_type?: string;
  created_at?: string;
  updated_at?: string;
  /** 组合级指标 key→value（与详情页组合视图 metrics 同源；failed/running 常为空） */
  metrics: Record<string, number | string>;
  /** 回测配置（任务文件常缺，从 DB 任务行补全；缺哪些键就省略哪些段） */
  backtest_config?: {
    instrument_ids?: InstrumentId[];
    interval?: string;
    start_time?: string;
    end_time?: string;
    initial_cash?: number;
    commission?: number;
    capital_mode?: string;
    [key: string]: unknown;
  };
  /** 耗时（秒）：仅 completed 且后端起止时间齐全时存在 */
  elapsed_seconds?: number;
  /**
   * 权益曲线采样点 [[ts_ms, equity], ...]：仅 completed 返回（可能为空数组 =
   * 后端查过但任务无曲线）；服务端均匀降采样 ≤200 点并保首尾，只够画趋势，
   * 全分辨率曲线仍走详情页
   */
  equity?: [number, number][];
}

// 回测详情数据接口
export interface BacktestDetailData {
  id: string;
  strategy_name: string;
  backtest_config: BacktestConfig;
  strategy_config?: {
    params?: Record<string, unknown>;
    strategy_params_by_instrument?: Record<InstrumentId, Record<string, unknown>>;
  };
  metrics: BacktestMetric[];
  equity_curve: EquityData[];
  trades: Trade[];
  /** 逐笔成交明细（fill 粒度）：round-trip 稀疏时（如 RL 目标仓位策略）详情页兜底展示 */
  fills_detail?: BacktestFill[];
  /** 悬空成交（开仓未平仓 fill）：指标卡交易笔数 = Σ回合内 fill + Σ悬空 fill，用于完整对账 */
  unclosed_fills?: BacktestFill[];
  status: string;
  created_at: string;
  /** 单品种为对象，组合视图为 {instrument_id: AnyMarketMetadata}；旧结果缺省 */
  market_metadata?: AnyMarketMetadata | Record<string, AnyMarketMetadata> | null;
  fee_model?: MarketFeeModel | FuturesAccountAssumptions | null;
  futures?: FuturesResult | Record<string, FuturesResult> | null;
  /** 当前品种或组合视图的订单守门计数；旧结果缺省。 */
  orders_accepted?: number;
  orders_rejected?: number;
  orders_cancelled?: number;
  /** 当前品种或组合视图的拒单原因码计数；旧结果缺省。 */
  orders_rejected_by_reason?: Record<string, number>;
  currency?: 'CNY' | string | null;
}

/** 逐笔成交展示行（后端 rl_service fill_rows 契约） */
export interface BacktestFill {
  fill_id: number;
  /** 秒级 Unix 时间戳 */
  timestamp: number;
  formatted_time: string;
  /** Taker 方向：buy / sell */
  side: Side;
  price: number;
  quantity: number;
}

/** cascade 决策轻列表行（回测 / Worker 决策报告共用；后端 decisions 字段契约） */
export interface CascadeDecisionRecord {
  _seq?: number;          // 录制 JSONL 原始行号，详情弹窗定位键；旧任务无此字段不显示详情按钮
  fingerprint?: string;
  action: string;         // buy / sell / hold
  confidence: number;     // 0.0 ~ 1.0
  probabilities?: Record<string, number>;
  source: string;         // sdm_direct / fallback
  fallback_reason?: string;
  sdm_usage?: unknown;
  sub_signals?: Record<string, unknown>;
  _ts?: string;           // ISO 8601 录制时间
  _s1_model?: string;
  _s2_model?: string;
  _decider?: string;      // 录制侧标注的实际决策者（S1:xxx / S2:xxx / 规则 / 回放）
}

/** 决策录制行完整结构（与 backend/strategy/decision_recording.py 的 JSONL 契约对应） */
export interface DecisionDetailRecord {
  fingerprint: string;
  decision: Record<string, unknown>;
  state: Record<string, unknown>;
  questions: Record<string, unknown>;
  ts: string;
  _decider?: string;
  meta?: Record<string, unknown>;
  s1_raw?: string;
  s2_raw?: string;
  s2_thinking?: string;
}

// 回放交易数据：契约同 Trade，保留 index signature 兜底后端附加字段
export type ReplayTrade = Trade & { [key: string]: unknown };

// ---- 回测因子（与后端结果 JSON 的 factors 字段对应）----
// 列式时序：timestamps（毫秒 epoch）/ formatted_times 为公共轴，每个因子名对应一列值。
// attribution 回放页用不到，保持 unknown（详情页有自己的完整定义）。
export interface FactorTimeSeries {
  timestamps: number[];
  formatted_times: string[];
  // 每因子一列值（后端 NaN 序列化为 null，故数值列元素允许 null）
  [factorName: string]: Array<number | null> | Array<string | null> | null;
}

export interface BacktestFactors {
  names: string[];
  thresholds: Record<string, { buy?: number; sell?: number }>;
  time_series: FactorTimeSeries;
  trade_factors: Array<Record<string, number | string | null>>;
  attribution: Record<string, unknown>;
}

// 因子快照面板单行
export interface FactorSnapshotRow {
  name: string;
  value: number | null;   // null 表示该 bar 无值（NaN）
  buy?: number;
  sell?: number;
  signal: 'long' | 'short' | 'neutral' | 'none';  // none: 无阈值或无值，只显示数值
}

// 生效保证金规格：引擎回显实际生效值（含档位来源）；旧任务回退配置时没有 bracket_source。
// 详情页与回放页（单品种/组合）共用，交易表「保证金占用」列的杠杆来源
export interface EffectiveMarginSpec {
  instrument_id: InstrumentId;
  leverage: number;
  margin_mode?: 'isolated' | 'cross';
  bracket_source?: 'db' | 'snapshot' | 'default';
}

// 详情/回放三处共用的「保证金占用」列杠杆表构造：
// 仅启用保证金（margin_applied=true）时返回 instrument_id -> leverage 映射，否则 undefined
export const buildLeverageMap = (
  marginApplied: boolean | undefined,
  specs: EffectiveMarginSpec[] | undefined
): Record<InstrumentId, number> | undefined =>
  marginApplied && specs?.length
    ? Object.fromEntries(specs.map((item) => [item.instrument_id, item.leverage]))
    : undefined;

// 回放数据类型（字段与后端 /replay 接口返回保持宽松兼容）
export interface ReplayData {
  klines: ReplayKline[];
  trades: ReplayTrade[];
  equity_curve: Array<{
    date?: string;
    datetime?: string;
    equity?: number;
    [key: string]: unknown;
  }>;
  strategy_name: string;
  backtest_config: Partial<BacktestConfig> & {
    instrument_id?: InstrumentId;
    interval?: string;
  };
  instrument_id: InstrumentId;
  interval: string;
  factors?: BacktestFactors | null;
  // 生效保证金回显：与 /detail 同源；仅启用保证金时回放交易表显示「保证金占用」列
  margin_applied?: boolean;
  margin_specs_effective?: EffectiveMarginSpec[];
}

// 回测标的信息（统一身份，不是采集 raw symbol）
export interface InstrumentInfo {
  instrument_id: InstrumentId;
  status: string;
  message: string;
}

// ---- 全局视角（组合）回放 ----
// 账户稀疏点：[t(ms), equity, balance, margin_used, cum_pnl, drawdown, day_pnl]
export type PortfolioAccountPoint = [number, number, number, number, number, number, number];

// 成交流重建的单笔持仓事件（成交后净持仓状态）
export interface PortfolioPositionEvent {
  t: number;          // 归属网格点（ms）
  ts: number;         // 成交时间（秒）
  instrument_id: InstrumentId;
  side: string;       // buy / sell（canonical 小写）
  quantity: number;        // 成交后净持仓（正多 / 负空 / 0 平仓；原 qty）
  traded_quantity: number; // 本次成交数量（带方向；原 traded_qty）
  avg_cost: number;   // 成交后持仓均价
  price: number;      // 成交价
  pnl: number;        // 平仓/减仓实现盈亏
}

export interface PortfolioReplayData {
  instrument_ids: InstrumentId[];
  interval: string;
  init_cash: number;
  start_ms: number;       // 统一网格起点（ms）
  end_ms: number;         // 统一网格终点（ms）
  grid_count: number;     // 网格点数（等距，不回传全量）
  grid_step_ms: number;   // 网格步长（ms）
  account: PortfolioAccountPoint[];
  position_events: PortfolioPositionEvent[];
  // 持仓期收盘价点（仅净持仓非零网格）：{ instrument_id: [[t(ms), close], ...] }
  position_prices: Record<InstrumentId, Array<[number, number]>>;
  trades: ReplayTrade[];
  capital_mode?: 'per_symbol' | 'shared';   // 本次回测的资金使用方式，供口径说明按模式渲染
  // 生效保证金回显：与单品种 /replay 口径一致；仅启用保证金时显示「保证金占用」列
  margin_applied?: boolean;
  margin_specs_effective?: EffectiveMarginSpec[];
}

// 回测标的列表：{ instrument_ids: ["ETHUSDT.BINANCE"], total: 1 }
export interface BacktestInstruments {
  instrument_ids: InstrumentId[];
  total: number;
}

// 进度状态类型
export type StepStatus = 'wait' | 'process' | 'finish' | 'error';

// 阶段状态类型（stopped = 用户终止后的终态，与后端 StageStatus.STOPPED 对齐）
export type StageStatus = 'pending' | 'running' | 'completed' | 'failed' | 'stopped';

// 当前阶段类型
export type CurrentStage = 'data_prep' | 'execution' | 'analysis' | 'completed';

// 数据准备步骤类型
export type DataPrepStep = 'checking' | 'downloading' | 'loading';

// 下载进度信息
export interface DownloadProgressInfo {
  instrument_id?: InstrumentId;
  /** 采集下载任务的原生交易代码，保留 raw 语义 */
  symbol?: string;
  progress: number;
}

// 数据准备阶段进度
export interface DataPrepProgress {
  status: StageStatus;
  progress: number;
  current_step: DataPrepStep;
  checked_instruments: number;
  total_instruments: number;
  downloading?: DownloadProgressInfo;
  message?: string;
}

// 执行阶段进度
export interface ExecutionProgress {
  status: StageStatus;
  progress: number;
  current_instrument_id: InstrumentId | '';
  completed_instruments: number;
  total_instruments: number;
  message?: string;
}

// 结果统计阶段进度
export interface AnalysisProgress {
  status: StageStatus;
  progress: number;
  message?: string;
}

// 错误信息
export interface ErrorInfo {
  stage: string;
  message: string;
}

// 后端返回的进度数据接口
export interface BacktestProgressData {
  task_id: string;
  status: StageStatus;
  current_stage: CurrentStage;
  overall_progress: number;
  data_prep: DataPrepProgress;
  execution: ExecutionProgress;
  analysis: AnalysisProgress;
  error?: ErrorInfo;
  created_at: string;
  updated_at: string;
}

// 进度数据接口（兼容旧版本）
export interface ProgressData {
  overall: number;
  dataPrep?: {
    percent: number;
    downloading?: boolean;
    downloadProgress?: number;
  };
  execution?: {
    percent: number;
    current: number;
    total: number;
    currentInstrument?: InstrumentId | '';
  };
}

// 步骤状态接口
export interface StepStatusState {
  dataPrep: StepStatus;
  execution: StepStatus;
  analysis: StepStatus;
}
