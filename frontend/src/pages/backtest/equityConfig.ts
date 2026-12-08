/** 股票回测表单的纯函数边界：请求体与非法组合校验（cn_a / us 按 venue 分派），便于组件外单测。 */
import { buildCnAInstrumentId, buildUsInstrumentId, instrumentIdVenue } from '@/utils/instrumentId';

export interface EquityFeeValues {
  commissionRate?: number | null;
  stampDutyRate?: number;
  transferFeeRate?: number;
  regulatoryFeeRate?: number;
}

const US_VENUES = ['XNYS', 'XNAS'];

/** venue → market 判别：美股 venue 必须显式，ticker 无法推导交易所。 */
export function isUsVenue(venue?: string | null): boolean {
  return US_VENUES.includes(String(venue ?? '').trim().toUpperCase());
}

export function validateEquityForm(params: {
  instrumentIds: string[];
  interval?: string;
  capitalMode?: string;
  venue?: string;
}): string | null {
  const us = isUsVenue(params.venue);
  const prefix = us ? 'us' : 'cn_a';
  if (params.interval !== '1d') return `${prefix}_interval`;
  if (params.capitalMode !== 'per_symbol') return `${prefix}_capital_mode`;
  const venues = new Set<string>();
  for (const value of params.instrumentIds) {
    try {
      let id: string;
      if (us) {
        // 完整 ID 按自身 venue 校验（跨 venue 走 single_venue 而非 invalid）；
        // 裸 ticker（含份额类 BRK.B）用表单显式 venue 构造，不推导。
        const suffix = value.includes('.') ? value.slice(value.lastIndexOf('.') + 1).toUpperCase() : '';
        id = buildUsInstrumentId(value, US_VENUES.includes(suffix) ? suffix : params.venue);
      } else {
        id = buildCnAInstrumentId(value);
      }
      venues.add(instrumentIdVenue(id));
    } catch {
      return `${prefix}_invalid_instrument`;
    }
  }
  if (venues.size > 1) return `${prefix}_single_venue`;
  if (params.venue && !venues.has(params.venue)) return `${prefix}_venue_mismatch`;
  return null;
}

/** 费用字段按 market 生成：cn_a 印花税/过户费，us 监管费；commission_rate 共用。 */
export function equityFormPayload(values: EquityFeeValues, venue?: string | null) {
  if (isUsVenue(venue)) {
    return {
      commission_rate: values.commissionRate ?? null,
      regulatory_fee_rate: values.regulatoryFeeRate ?? 0,
    };
  }
  return {
    commission_rate: values.commissionRate ?? null,
    stamp_duty_rate: values.stampDutyRate ?? 0,
    transfer_fee_rate: values.transferFeeRate ?? 0,
  };
}

/** 切回加密时隔离股票费用字段，避免残留在下一次请求中。 */
export function cryptoFormPayload() {
  return {
    commission_rate: null,
    stamp_duty_rate: 0,
    transfer_fee_rate: 0,
    regulatory_fee_rate: 0,
  };
}
