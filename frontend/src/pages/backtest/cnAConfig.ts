/** A 股回测表单的纯函数边界：请求体与非法组合校验，便于组件外单测。 */
import { buildCnAInstrumentId, instrumentIdVenue } from '@/utils/instrumentId';

export interface CnAFeeValues {
  commissionRate?: number | null;
  stampDutyRate?: number;
  transferFeeRate?: number;
}

export function validateCnAForm(params: {
  instrumentIds: string[];
  interval?: string;
  capitalMode?: string;
  venue?: string;
}): string | null {
  if (params.interval !== '1d') return 'cn_a_interval';
  if (params.capitalMode !== 'per_symbol') return 'cn_a_capital_mode';
  const venues = new Set<string>();
  for (const value of params.instrumentIds) {
    try {
      const id = buildCnAInstrumentId(value);
      venues.add(instrumentIdVenue(id));
    } catch {
      return 'cn_a_invalid_instrument';
    }
  }
  if (venues.size > 1) return 'cn_a_single_venue';
  if (params.venue && !venues.has(params.venue)) return 'cn_a_venue_mismatch';
  return null;
}

export function cnAFormPayload(values: CnAFeeValues) {
  return {
    commission_rate: values.commissionRate ?? null,
    stamp_duty_rate: values.stampDutyRate ?? 0,
    transfer_fee_rate: values.transferFeeRate ?? 0,
  };
}

/** 切回加密时隔离 A 股费用字段，避免残留在下一次请求中。 */
export function cryptoFormPayload() {
  return {
    commission_rate: null,
    stamp_duty_rate: 0,
    transfer_fee_rate: 0,
  };
}
