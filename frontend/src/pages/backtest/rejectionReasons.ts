/** 拒单原因码的展示无关逻辑：过滤非正数、排序、映射 i18n；未知码原样保留。 */
import type { TFunction } from 'i18next';

export const REASON_MESSAGE_KEYS: Record<string, string> = {
  invalid_quantity: 'cffex_if_reason_invalid_quantity',
  invalid_price_tick: 'cffex_if_reason_invalid_price_tick',
  expired: 'cffex_if_reason_expired',
  last_trade_open: 'cffex_if_reason_last_trade_open',
  ruined: 'cffex_if_reason_ruined',
  insufficient_margin: 'cffex_if_reason_insufficient_margin',
  insufficient_depth: 'cffex_if_reason_insufficient_depth',
  unknown_instrument: 'cffex_if_reason_unknown_instrument',
  other: 'cffex_if_reason_other',
};

export function rejectionReasonEntries(
  reasons: Record<string, number> | null | undefined,
): Array<[string, number]> {
  if (!reasons || typeof reasons !== 'object') return [];
  return Object.entries(reasons)
    .filter(([, count]) => Number.isFinite(count) && count > 0)
    .sort(([left], [right]) => left.localeCompare(right));
}

export function rejectionReasonLabel(reason: string, t: TFunction): string {
  const key = REASON_MESSAGE_KEYS[reason];
  return key ? t(key) : reason;
}
