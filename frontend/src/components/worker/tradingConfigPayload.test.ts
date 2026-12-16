import { describe, expect, it } from 'vitest';
import { buildWorkerTradingConfig } from './tradingConfigPayload';

const values = {
  asset_class: 'crypto' as const,
  venue: 'OKX',
  instrument_class: 'swap' as const,
  interval: '1h',
  trading_mode: 'paper',
};

describe('buildWorkerTradingConfig', () => {
  it('字段与后端 TradingConfig 一致，不再提交旧扁平字段', () => {
    expect(buildWorkerTradingConfig(values, ['BTCUSDT-PERP.OKX', 'ETHUSDT-PERP.OKX'])).toEqual({
      asset_class: 'crypto',
      venue: 'OKX',
      instrument_class: 'swap',
      instruments_config: {
        type: 'instruments',
        instrument_ids: ['BTCUSDT-PERP.OKX', 'ETHUSDT-PERP.OKX'],
      },
      interval: '1h',
      trading_mode: 'paper',
    });
  });

  it('payload 只含后端声明的键', () => {
    const payload = buildWorkerTradingConfig(values, ['BTCUSDT-PERP.OKX']);
    expect(Object.keys(payload).sort()).toEqual([
      'asset_class',
      'instrument_class',
      'instruments_config',
      'interval',
      'trading_mode',
      'venue',
    ]);
  });
});
