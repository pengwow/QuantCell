import { describe, expect, it } from 'vitest';
import type { MarketCapabilities } from '../../types/backtest';
import { getAssetSpec, getInstrumentSpec, isPerpInstrumentId, validateSelection } from './marketCapabilities';

const caps: MarketCapabilities = {
  asset_classes: [
    {
      key: 'crypto',
      label: 'Crypto',
      status: 'ready',
      venues: ['BINANCE'],
      instrument_classes: [
        { key: 'spot', intervals: ['1h'], capital_modes: ['per_symbol'], currency: 'USDT', supports_margin: false },
        { key: 'swap', intervals: ['1h'], capital_modes: ['per_symbol'], currency: 'USDT', supports_margin: true },
      ],
    },
    {
      key: 'stock',
      label: 'Stock',
      status: 'ready',
      venues: ['XSHG'],
      instrument_classes: [
        { key: 'equity', intervals: ['1d'], capital_modes: ['per_symbol'], currency: 'CNY', supports_margin: false },
      ],
    },
    {
      key: 'futures',
      label: 'Futures',
      status: 'disabled',
      disabled_reason: 'futures_backtest_not_ready',
      venues: ['CFFEX'],
      instrument_classes: [
        { key: 'futures', intervals: ['1d'], capital_modes: ['per_symbol'], currency: 'CNY', supports_margin: true },
      ],
    },
  ],
};

describe('marketCapabilities', () => {
  it('reads specs and detects perps', () => {
    const stock = getAssetSpec(caps, 'stock');
    expect(stock?.venues).toEqual(['XSHG']);
    expect(getInstrumentSpec(stock, 'equity')?.intervals).toEqual(['1d']);
    expect(isPerpInstrumentId('BTCUSDT-PERP.BINANCE')).toBe(true);
    expect(isPerpInstrumentId('BTCUSDT.BINANCE')).toBe(false);
  });

  it('validates asset class, venue and contract class consistency', () => {
    expect(validateSelection({
      capabilities: caps, assetClass: 'crypto', venue: 'BINANCE', instrumentClass: 'swap',
      instrumentIds: ['BTCUSDT-PERP.BINANCE'],
    })).toBeNull();
    expect(validateSelection({
      capabilities: caps, assetClass: 'crypto', venue: 'BINANCE', instrumentClass: 'swap',
      instrumentIds: ['BTCUSDT.BINANCE'],
    })).toBe('backtest_instrument_class_mismatch');
    expect(validateSelection({
      capabilities: caps, assetClass: 'stock', venue: 'XSHE', instrumentClass: 'equity',
      instrumentIds: ['600000.XSHG'],
    })).toBe('backtest_venue_required');
    expect(validateSelection({
      capabilities: caps, assetClass: 'futures', venue: 'CFFEX', instrumentClass: 'futures',
      instrumentIds: ['IF2512.CFFEX'],
    })).toBe('futures_backtest_not_ready');
  });
});
