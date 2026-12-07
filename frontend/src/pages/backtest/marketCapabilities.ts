/**
 * 回测市场能力（唯一真相来自后端 GET /backtest/capabilities）。
 *
 * 页面只消费描述符：资产类别可用/禁用、Venue 列表、合约类别、周期与资金方式
 * 都由后端给出；前端不再写 crypto/stock/futures 的分支默认值。
 */
import { backtestApi } from '../../api';
import type {
  AssetClass,
  AssetClassCapability,
  InstrumentClass,
  InstrumentClassCapability,
  MarketCapabilities,
} from '../../types/backtest';
import { instrumentIdVenue } from '@/utils/instrumentId';

let cache: Promise<MarketCapabilities> | null = null;

export function loadMarketCapabilities(): Promise<MarketCapabilities> {
  if (!cache) {
    cache = backtestApi.getCapabilities().catch((error) => {
      cache = null;
      throw error;
    });
  }
  return cache;
}

export function getAssetSpec(
  capabilities: MarketCapabilities | null,
  assetClass: AssetClass | undefined,
): AssetClassCapability | undefined {
  return capabilities?.asset_classes.find((item) => item.key === assetClass);
}

export function getInstrumentSpec(
  spec: AssetClassCapability | undefined,
  instrumentClass: InstrumentClass | undefined,
): InstrumentClassCapability | undefined {
  return spec?.instrument_classes.find((item) => item.key === instrumentClass);
}

export function isPerpInstrumentId(instrumentId: string): boolean {
  return instrumentId.split('.', 1)[0].toUpperCase().endsWith('-PERP');
}

/** 返回 i18n key；null = 选择合法（最终仍由后端校验）。 */
export function validateSelection(params: {
  capabilities: MarketCapabilities | null;
  assetClass?: AssetClass;
  venue?: string;
  instrumentClass?: InstrumentClass;
  instrumentIds: string[];
}): string | null {
  const spec = getAssetSpec(params.capabilities, params.assetClass);
  if (!spec) return 'backtest_asset_class_required';
  if (spec.status === 'disabled') return spec.disabled_reason || 'backtest_asset_class_disabled';
  if (!params.venue || !spec.venues.includes(params.venue)) return 'backtest_venue_required';
  const instrumentSpec = getInstrumentSpec(spec, params.instrumentClass);
  if (!instrumentSpec) return 'backtest_instrument_class_required';
  if (params.instrumentIds.length === 0) return 'backtest_instruments_required';

  for (const instrumentId of params.instrumentIds) {
    if (instrumentIdVenue(instrumentId) !== params.venue) return 'backtest_instrument_venue_mismatch';
    if (params.assetClass === 'crypto') {
      const actual = isPerpInstrumentId(instrumentId) ? 'swap' : 'spot';
      if (actual !== params.instrumentClass) return 'backtest_instrument_class_mismatch';
    }
  }
  return null;
}
