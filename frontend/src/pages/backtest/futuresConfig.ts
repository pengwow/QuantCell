/** CFFEX IF 回测的表单默认值、校验与请求 mapper。后端字段差异只在本模块收敛。 */
import { buildCffexIfInstrumentId } from '@/utils/instrumentId';

export const CFFEX_IF_VENUE = 'CFFEX';
export const CFFEX_IF_MARKET = 'cffex_if';

/** 固定假设，不是从历史规则或交易所当前参数推导的真实费率。 */
export const FUTURES_DEFAULT_ACCOUNT = {
  marginRate: 0.1,
  maintenanceMarginRate: 0.1,
  openFeeRate: 0.000023,
  closeFeeRate: 0.000023,
  closeTodayFeeRate: 0.00023,
  deliveryFeeRate: 0.000023,
} as const;

export type FuturesAccountFormValues = {
  marginRate?: number | null;
  maintenanceMarginRate?: number | null;
  openFeeRate?: number | null;
  closeFeeRate?: number | null;
  closeTodayFeeRate?: number | null;
  deliveryFeeRate?: number | null;
};

export type FuturesMarketKind = 'futures' | 'stock' | 'crypto';

/**
 * 市场切换时清理上一市场的专属字段。返回 undefined 的期货字段会从 antd Form
 * 中移除；请求 mapper 另外使用白名单，双保险避免残留进入提交体。
 */
export function marketSpecificFormReset(next: FuturesMarketKind): Record<string, unknown> {
  const clearedFutures: Record<keyof FuturesAccountFormValues, undefined> = {
    marginRate: undefined,
    maintenanceMarginRate: undefined,
    openFeeRate: undefined,
    closeFeeRate: undefined,
    closeTodayFeeRate: undefined,
    deliveryFeeRate: undefined,
  };
  const common = {
    commissionRate: null,
    stampDutyRate: 0,
    transferFeeRate: 0,
    regulatoryFeeRate: 0,
    margin_specs: {},
  };
  if (next === 'futures') {
    return { ...common, ...FUTURES_DEFAULT_ACCOUNT };
  }
  if (next === 'stock') {
    return {
      ...clearedFutures,
      ...common,
      commissionRate: 0.00025,
      stampDutyRate: 0.0005,
      transferFeeRate: 0.00001,
    };
  }
  return { ...clearedFutures, ...common };
}

export function validateFuturesForm(params: {
  instrumentIds: string[];
  venue?: string;
  interval?: string;
  capitalMode?: string;
  runner?: string;
  initialCash?: number | null;
  startTime?: string;
  endTime?: string;
  account?: FuturesAccountFormValues;
}): string | null {
  if (params.venue !== CFFEX_IF_VENUE) return 'cffex_if_venue_required';
  if (!params.startTime || !params.endTime || params.startTime > params.endTime) {
    return 'cffex_if_invalid_range';
  }
  if (params.interval !== '1d') return 'cffex_if_interval_only';
  if (params.capitalMode !== 'per_symbol') return 'cffex_if_capital_per_symbol';
  if ((params.runner ?? 'kernel') !== 'kernel') return 'cffex_if_runner_kernel';
  if (
    typeof params.initialCash !== 'number' ||
    !Number.isFinite(params.initialCash) ||
    params.initialCash <= 0
  ) {
    return 'cffex_if_initial_cash_invalid';
  }
  for (const id of params.instrumentIds) {
    try {
      buildCffexIfInstrumentId(id, CFFEX_IF_VENUE);
    } catch {
      return 'cffex_if_invalid_instrument';
    }
  }

  const account = params.account ?? {};
  const collateralRates: Array<[number | null | undefined, string]> = [
    [account.marginRate, 'cffex_if_margin_rate_invalid'],
    [account.maintenanceMarginRate, 'cffex_if_maintenance_rate_invalid'],
  ];
  for (const [value, key] of collateralRates) {
    if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0 || value > 1) return key;
  }
  const feeRates: Array<[number | null | undefined, string]> = [
    [account.openFeeRate, 'cffex_if_open_fee_invalid'],
    [account.closeFeeRate, 'cffex_if_close_fee_invalid'],
    [account.closeTodayFeeRate, 'cffex_if_close_today_fee_invalid'],
    [account.deliveryFeeRate, 'cffex_if_delivery_fee_invalid'],
  ];
  for (const [value, key] of feeRates) {
    if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 1) return key;
  }
  return null;
}

export interface FuturesBacktestConfigInput {
  instrumentIds: string[];
  startTime: string;
  endTime: string;
  initialCash: number;
  factorNames?: string[] | null;
  account: FuturesAccountFormValues;
}

/** 唯一的 IF 请求白名单：不携带股票费用、加密杠杆或旧 commission。 */
export function buildFuturesBacktestConfig(input: FuturesBacktestConfigInput) {
  return {
    asset_class: 'futures' as const,
    instrument_class: 'futures' as const,
    market: CFFEX_IF_MARKET,
    venue: CFFEX_IF_VENUE,
    instrument_ids: [...input.instrumentIds],
    start_time: input.startTime,
    end_time: input.endTime,
    interval: '1d' as const,
    initial_cash: input.initialCash,
    capital_mode: 'per_symbol' as const,
    currency: 'CNY' as const,
    runner: 'kernel' as const,
    factor_names: input.factorNames?.length ? input.factorNames : null,
    futures_account: {
      margin_rate: input.account.marginRate,
      maintenance_margin_rate: input.account.maintenanceMarginRate,
      open_fee_rate: input.account.openFeeRate,
      close_fee_rate: input.account.closeFeeRate,
      close_today_fee_rate: input.account.closeTodayFeeRate,
      delivery_fee_rate: input.account.deliveryFeeRate,
    },
  };
}

export type FuturesBacktestRequestConfig = ReturnType<typeof buildFuturesBacktestConfig>;

/**
 * 当前后端 BacktestConfig 仍 extra=forbid，且 market/currency/instrument_class
 * 由 resolve_selection 推导后入库。创建请求只在这一个边界剔除它们；待后端接受
 * 显式字段后，把此开关置 true 即可恢复已批准的完整请求契约。
 */
export const FUTURES_SEND_EXPLICIT_DERIVED_FIELDS = false;

export function buildFuturesCreateRequest(input: FuturesBacktestConfigInput) {
  const config = buildFuturesBacktestConfig(input);
  if (FUTURES_SEND_EXPLICIT_DERIVED_FIELDS) return config;
  const { market: _market, currency: _currency, instrument_class: _instrumentClass, ...accepted } = config;
  return accepted;
}
