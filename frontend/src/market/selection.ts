import type {
  AssetClass,
  AssetClassOption,
  InstrumentClass,
  MarketCapability,
  MarketCatalog,
  MarketFeature,
  MarketOption,
  MarketSelection,
} from './types';

/** 后端 disabled_reason 是机器码；必须映射到静态词条，不能把 code/key 直接上屏。 */
export const MARKET_REASON_I18N_KEYS: Record<string, string> = {
  market_not_ready: 'market_not_ready',
  stock_backtest_not_ready: 'market_reason_stock_backtest_not_ready',
  crypto_backtest_not_ready: 'market_reason_crypto_backtest_not_ready',
  futures_backtest_not_ready: 'market_reason_futures_backtest_not_ready',
  worker_spot_execution_not_ready: 'market_reason_worker_spot_execution_not_ready',
  worker_venue_not_supported: 'market_reason_worker_venue_not_supported',
  worker_asset_class_not_supported: 'market_reason_worker_asset_class_not_supported',
  research_asset_class_not_ready: 'market_reason_research_asset_class_not_ready',
  ensemble_asset_class_not_ready: 'market_reason_ensemble_asset_class_not_ready',
  alert_asset_class_not_supported: 'market_reason_alert_asset_class_not_supported',
  alert_market_not_ready: 'market_reason_alert_market_not_ready',
  stock_collection_not_ready: 'market_reason_stock_collection_not_ready',
  crypto_collection_not_ready: 'market_reason_crypto_collection_not_ready',
  futures_collection_not_ready: 'market_reason_futures_collection_not_ready',
};

export function getMarketReasonKey(code?: string): string {
  return code && Object.prototype.hasOwnProperty.call(MARKET_REASON_I18N_KEYS, code)
    ? MARKET_REASON_I18N_KEYS[code]
    : 'market_not_ready';
}

export interface AssetClassChoice extends AssetClassOption {
  disabled: boolean;
  reason?: string;
}

export function getFeatureMarkets(catalog: MarketCatalog, feature: MarketFeature): MarketCapability[] {
  return catalog.features[feature]?.markets ?? [];
}

export function findAssetClass(
  catalog: MarketCatalog | undefined,
  assetClass: AssetClass | undefined,
): AssetClassOption | undefined {
  if (!catalog) return undefined;
  return catalog.asset_classes.find((item) => item.key === assetClass);
}

export function getMarketEntry(
  catalog: MarketCatalog | undefined,
  feature: MarketFeature,
  selection: Partial<MarketSelection>,
): MarketCapability | undefined {
  if (!catalog || !selection.assetClass || !selection.venue || !selection.instrumentClass) return undefined;
  return getFeatureMarkets(catalog, feature).find(
    (item) =>
      item.asset_class === selection.assetClass &&
      item.venue === selection.venue &&
      item.instrument_class === selection.instrumentClass,
  );
}

export function isSelectionReady(
  catalog: MarketCatalog,
  feature: MarketFeature,
  selection: Partial<MarketSelection>,
): boolean {
  return getMarketEntry(catalog, feature, selection)?.status === 'ready';
}

export function getSelectionDisabledReason(
  catalog: MarketCatalog,
  feature: MarketFeature,
  selection: Partial<MarketSelection>,
): string | undefined {
  return getMarketEntry(catalog, feature, selection)?.disabled_reason;
}

export function getAssetClassChoices(
  catalog: MarketCatalog,
  feature: MarketFeature,
): AssetClassChoice[] {
  const markets = getFeatureMarkets(catalog, feature);
  return catalog.asset_classes.map((asset) => {
    const entries = markets.filter((item) => item.asset_class === asset.key);
    const ready = entries.find((item) => item.status === 'ready');
    return {
      ...asset,
      disabled: !ready,
      reason: ready ? undefined : entries.find((item) => item.disabled_reason)?.disabled_reason,
    };
  });
}

export function getVenueOptions(
  catalog: MarketCatalog,
  feature: MarketFeature,
  assetClass: AssetClass | undefined,
  venueFilter?: (venue: string) => boolean,
): MarketOption[] {
  const asset = findAssetClass(catalog, assetClass);
  if (!asset) return [];
  const markets = getFeatureMarkets(catalog, feature);
  return asset.venues
    .filter((venue) => !venueFilter || venueFilter(venue.key))
    .map((venue) => {
      const entries = markets.filter(
        (item) => item.asset_class === asset.key && item.venue === venue.key,
      );
      const ready = entries.some((item) => item.status === 'ready');
      return {
        key: venue.key,
        label: venue.label,
        disabled: !ready,
        reason: ready ? undefined : entries.find((item) => item.disabled_reason)?.disabled_reason,
      };
    });
}

export function getInstrumentClassOptions(
  catalog: MarketCatalog,
  feature: MarketFeature,
  assetClass: AssetClass | undefined,
  venue: string | undefined,
): MarketOption[] {
  const asset = findAssetClass(catalog, assetClass);
  if (!asset || !venue || !asset.venues.some((item) => item.key === venue)) return [];
  const markets = getFeatureMarkets(catalog, feature);
  return asset.instrument_classes.map((item) => {
    const entry = markets.find(
      (market) =>
        market.asset_class === asset.key &&
        market.venue === venue &&
        market.instrument_class === item.key,
    );
    return {
      key: item.key,
      label: item.label,
      disabled: entry?.status !== 'ready',
      reason: entry?.disabled_reason,
    };
  });
}

export function getSoleReadyVenue(
  catalog: MarketCatalog,
  feature: MarketFeature,
  assetClass: AssetClass | undefined,
  venueFilter?: (venue: string) => boolean,
): string | undefined {
  const venues = getVenueOptions(catalog, feature, assetClass, venueFilter).filter((item) => !item.disabled);
  return venues.length === 1 ? venues[0].key : undefined;
}

export function getSoleReadyInstrumentClass(
  catalog: MarketCatalog,
  feature: MarketFeature,
  assetClass: AssetClass | undefined,
  venue: string | undefined,
): InstrumentClass | undefined {
  const classes = getInstrumentClassOptions(catalog, feature, assetClass, venue).filter((item) => !item.disabled);
  return classes.length === 1 ? (classes[0].key as InstrumentClass) : undefined;
}

export function defaultSelectionFor(
  catalog: MarketCatalog,
  feature: MarketFeature,
  assetClass: AssetClass,
): MarketSelection | null {
  const ready = getFeatureMarkets(catalog, feature).filter(
    (item) => item.asset_class === assetClass && item.status === 'ready',
  );
  if (!ready.length) return null;
  const venues = new Set(ready.map((item) => item.venue));
  const classes = new Set(ready.map((item) => item.instrument_class));
  if (venues.size !== 1 || classes.size !== 1) return null;
  return {
    assetClass,
    venue: [...venues][0],
    instrumentClass: [...classes][0],
  };
}

/** 完整 ID 的市场类别：canonical 的 -PERP 后缀即加密永续，其余按现货。 */
export function instrumentClassForInstrumentId(instrumentId: string): 'spot' | 'swap' {
  const code = String(instrumentId ?? '').split('.', 1)[0].toUpperCase();
  return code.endsWith('-PERP') ? 'swap' : 'spot';
}
