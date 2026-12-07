/**
 * 价格计划（Price Plan）契约类型 —— 与 backend/strategy/price_plan.py 的
 * PricePlan/PricePlanLevel/PricePlanSummary 逐字段对齐（spec §3.1）。
 */

// level 语义：buy=建/加仓（正 target）、sell=减仓（负 target）、tp=篮子止盈、mid=网格中枢
export type PlanAction = 'buy' | 'sell' | 'tp' | 'mid';

export interface PricePlanLevel {
  index: number;
  price: number;
  action: PlanAction;
  target_position: number;
  label: string;
  note?: string | null;
}

export interface PricePlanSummary {
  price_min: number;
  price_max: number;
  entry_price: number;
  extra: Record<string, number | string | null>;
}

export interface PricePlan {
  levels: PricePlanLevel[];
  summary: PricePlanSummary;
  warnings: string[];
}

// POST /strategies/preview 响应：plan + 解析后的参数
export interface PricePlanPreviewResponse extends PricePlan {
  params_resolved: Record<string, unknown>;
}

// 列表展开 chip 数据（worker list plan_summary）
export interface PlanNextTrigger {
  price: number;
  label?: string | null;
  distance_pct: number;
}

export interface WorkerPlanSummary {
  layer_total: number;
  triggered_count: number;
  triggered_indexes?: number[];
  next_trigger: PlanNextTrigger | null;
}

// 详情页 chips：worker 已固化的完整 instrument_id 及状态。
export interface PlanInstrumentState {
  instrument_id: string;
  state: 'fixed' | 'pending';
}

// GET /workers/{id}/plan 响应：pending 或 fixed+运行态
export interface WorkerPlanResponse {
  state: 'fixed' | 'pending';
  instrument_id?: string;
  instrument_ids?: PlanInstrumentState[];
  ref_price?: number | null;
  plan?: PricePlan | null;
  triggered_count?: number;
  triggered_indexes?: number[];
  next_trigger?: PlanNextTrigger | null;
  /** worker runtime 最新价（后端 paper/live 泵循环每次 tick 更新；停机/未启动时为 null） */
  last_price?: number | null;
}
