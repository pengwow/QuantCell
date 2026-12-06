/**
 * 回测配置页「杠杆与保证金」的纯函数。
 *
 * 表单以完整 instrument_id 为键，提交时按当前 instrument_ids 顺序转成后端数组；
 * 不使用下标，避免增删品种后杠杆串行。
 */
import type { InstrumentId } from '@/utils/instrumentId';

export type MarginMode = 'isolated' | 'cross';

export interface MarginSpecRow {
  leverage?: number;
  margin_mode?: MarginMode;
}

export interface MarginSpecPayload {
  instrument_id: InstrumentId;
  leverage: number;
  margin_mode: MarginMode;
}

/** 兼容选择器历史值中的 pool_* 组占位；正常新流程会在选择时立即展开。 */
export const pickDirectSymbols = (selected?: InstrumentId[]): InstrumentId[] =>
  (selected ?? []).filter((value) => !value.startsWith('pool_'));

/** 表单对象 → 后端数组；缺失值按 1x 全仓兜底，列表外残留键自动丢弃。 */
export function buildMarginSpecsPayload(
  specs: Record<InstrumentId, MarginSpecRow> | undefined,
  instrumentIds: InstrumentId[],
): MarginSpecPayload[] {
  const raw = specs ?? {};
  return pickDirectSymbols(instrumentIds).map((instrumentId) => ({
    instrument_id: instrumentId,
    leverage: raw[instrumentId]?.leverage ?? 1,
    margin_mode: raw[instrumentId]?.margin_mode ?? 'cross',
  }));
}
