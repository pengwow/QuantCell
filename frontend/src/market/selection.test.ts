import { describe, expect, it } from 'vitest';
import {
  defaultSelectionFor,
  findAssetClass,
  getAssetClassChoices,
  getFeatureMarkets,
  getInstrumentClassOptions,
  getMarketReasonKey,
  getSelectionDisabledReason,
  getSoleReadyInstrumentClass,
  getSoleReadyVenue,
  getVenueOptions,
  isSelectionReady,
  MARKET_REASON_I18N_KEYS,
} from './selection';
import zhCN from '../../../i18n/zh-CN.json';
import enUS from '../../../i18n/en-US.json';
import type { AssetClass, AssetClassOption, InstrumentClass, MarketCapability, MarketCatalog, MarketFeature } from './types';

const classOption = (key: InstrumentClass) => ({
  key,
  label: key.toUpperCase(),
  currency: 'USDT',
  intervals: ['15m'],
  supports_margin: false,
});

const assetOption = (
  key: AssetClass,
  venues: string[],
  classes: InstrumentClass[],
): AssetClassOption => ({
  key,
  label: key,
  venues: venues.map((venue) => ({ key: venue, label: venue })),
  instrument_classes: classes.map(classOption),
});

const market = (
  asset: AssetClass,
  venue: string,
  klass: InstrumentClass,
  status: 'ready' | 'disabled' = 'ready',
  reason?: string,
): MarketCapability => ({
  asset_class: asset,
  venue,
  instrument_class: klass,
  status,
  disabled_reason: reason,
});

const catalog: MarketCatalog = {
  version: 1,
  asset_classes: [
    assetOption('crypto', ['BINANCE', 'OKX'], ['spot', 'swap']),
    assetOption('stock', ['XSHG', 'XSHE'], ['equity']),
    assetOption('futures', ['CME'], ['futures']),
  ],
  features: {
    backtest: {
      label: 'backtest',
      markets: [
        market('crypto', 'BINANCE', 'spot'),
        market('crypto', 'BINANCE', 'swap'),
        market('crypto', 'OKX', 'spot'),
        market('crypto', 'OKX', 'swap'),
        market('stock', 'XSHG', 'equity'),
        market('stock', 'XSHE', 'equity', 'disabled', 'stock_venue_not_ready'),
        market('futures', 'CME', 'futures', 'disabled', 'futures_backtest_not_ready'),
      ],
    },
    worker: {
      label: 'worker',
      markets: [
        market('crypto', 'BINANCE', 'spot', 'disabled', 'worker_spot_execution_not_ready'),
        market('crypto', 'BINANCE', 'swap'),
        market('crypto', 'OKX', 'spot', 'disabled', 'worker_venue_not_supported'),
        market('crypto', 'OKX', 'swap', 'disabled', 'worker_venue_not_supported'),
        market('stock', 'XSHG', 'equity', 'disabled', 'worker_asset_class_not_supported'),
        market('stock', 'XSHE', 'equity', 'disabled', 'worker_asset_class_not_supported'),
        market('futures', 'CME', 'futures', 'disabled', 'worker_asset_class_not_supported'),
      ],
    },
    research: {
      label: 'research',
      markets: [market('crypto', 'BINANCE', 'spot'), market('crypto', 'BINANCE', 'swap')],
    },
    ensemble: {
      label: 'ensemble',
      markets: [market('crypto', 'BINANCE', 'spot')],
    },
    collection: {
      label: 'collection',
      markets: [
        market('crypto', 'BINANCE', 'spot'),
        market('crypto', 'BINANCE', 'swap'),
        market('crypto', 'OKX', 'spot'),
        market('crypto', 'OKX', 'swap'),
        market('stock', 'XSHG', 'equity'),
        market('stock', 'XSHE', 'equity'),
      ],
    },
    alert: {
      label: 'alert',
      markets: [
        market('crypto', 'BINANCE', 'spot'),
        market('crypto', 'BINANCE', 'swap'),
        market('crypto', 'OKX', 'spot'),
        market('crypto', 'OKX', 'swap'),
        market('stock', 'XSHG', 'equity', 'disabled', 'alert_asset_class_not_supported'),
        market('futures', 'CME', 'futures', 'disabled', 'alert_asset_class_not_supported'),
      ],
    },
  },
};

const feature = (name: MarketFeature) => name;

describe('market selection helpers', () => {
  it('按 feature 取市场，未知 feature 为空', () => {
    expect(getFeatureMarkets(catalog, feature('worker'))).toHaveLength(7);
    expect(getFeatureMarkets(catalog, 'nope' as MarketFeature)).toEqual([]);
  });

  it('资产类别整体不可用时保留并带 reason', () => {
    const choices = getAssetClassChoices(catalog, 'worker');
    expect(choices.find((item) => item.key === 'crypto')?.disabled).toBe(false);
    expect(choices.find((item) => item.key === 'stock')).toMatchObject({
      disabled: true,
      reason: 'worker_asset_class_not_supported',
    });
    expect(choices.find((item) => item.key === 'futures')?.disabled).toBe(true);
  });

  it('Venue 只要有一个 ready 组合即可选，reason 取首个 disabled', () => {
    const venues = getVenueOptions(catalog, 'worker', 'crypto');
    expect(venues.map((item) => [item.key, item.disabled])).toEqual([
      ['BINANCE', false],
      ['OKX', true],
    ]);
    expect(venues[1].reason).toBe('worker_venue_not_supported');
  });

  it('venueFilter 在选项和自动选择前生效', () => {
    const venues = getVenueOptions(catalog, 'backtest', 'crypto', (venue) => venue !== 'OKX');
    expect(venues.map((item) => item.key)).toEqual(['BINANCE']);
  });

  it('instrument class 只按三元组判定 ready', () => {
    const classes = getInstrumentClassOptions(catalog, 'worker', 'crypto', 'BINANCE');
    expect(classes.map((item) => [item.key, item.disabled])).toEqual([
      ['spot', true],
      ['swap', false],
    ]);
    expect(classes[0].reason).toBe('worker_spot_execution_not_ready');
  });

  it('单一 ready venue/class 才自动推断', () => {
    expect(getSoleReadyVenue(catalog, 'worker', 'crypto')).toBe('BINANCE');
    expect(getSoleReadyVenue(catalog, 'backtest', 'crypto')).toBeUndefined();
    expect(getSoleReadyInstrumentClass(catalog, 'worker', 'crypto', 'BINANCE')).toBe('swap');
    expect(getSoleReadyInstrumentClass(catalog, 'backtest', 'crypto', 'BINANCE')).toBeUndefined();
    expect(getSoleReadyInstrumentClass(catalog, 'backtest', 'stock', 'XSHE')).toBeUndefined();
  });

  it('defaultSelectionFor 只在唯一 ready 组合时给默认值', () => {
    expect(defaultSelectionFor(catalog, 'worker', 'crypto')).toEqual({
      assetClass: 'crypto',
      venue: 'BINANCE',
      instrumentClass: 'swap',
    });
    expect(defaultSelectionFor(catalog, 'backtest', 'crypto')).toBeNull();
    expect(defaultSelectionFor(catalog, 'worker', 'stock')).toBeNull();
  });

  it('ready 判定与 reason 透传', () => {
    expect(isSelectionReady(catalog, 'worker', { assetClass: 'crypto', venue: 'BINANCE', instrumentClass: 'swap' })).toBe(true);
    expect(isSelectionReady(catalog, 'worker', { assetClass: 'crypto', venue: 'OKX', instrumentClass: 'swap' })).toBe(false);
    expect(
      getSelectionDisabledReason(catalog, 'worker', { assetClass: 'crypto', venue: 'OKX', instrumentClass: 'swap' }),
    ).toBe('worker_venue_not_supported');
    expect(isSelectionReady(catalog, 'worker', { assetClass: 'crypto' })).toBe(false);
  });

  it('findAssetClass 容忍空目录', () => {
    expect(findAssetClass(undefined, 'crypto')).toBeUndefined();
    expect(findAssetClass(catalog, 'stock')?.venues).toHaveLength(2);
  });

  it('禁用原因都有中英词条，未知 code 回落通用文案而不是原样上屏', () => {
    expect(getMarketReasonKey()).toBe('market_not_ready');
    expect(getMarketReasonKey('stock_backtest_not_ready')).toBe('market_reason_stock_backtest_not_ready');
    expect(getMarketReasonKey('future_reason_from_new_backend')).toBe('market_not_ready');
    expect(MARKET_REASON_I18N_KEYS.stock_collection_not_ready).toBe('market_reason_stock_collection_not_ready');
    for (const key of Object.values(MARKET_REASON_I18N_KEYS)) {
      expect(typeof (zhCN as unknown as Record<string, string>)[key], `zh ${key}`).toBe('string');
      expect(typeof (enUS as unknown as Record<string, string>)[key], `en ${key}`).toBe('string');
    }
  });
});
