import { describe, expect, it } from 'vitest';
import { buildQuickCollectRequest } from './dataConfig';

const base = {
  symbols: ['BTCUSDT'],
  exchange: 'binance',
  dataType: 'kline',
  mode: 'inc' as const,
  intervals: ['15m', '1h'],
  start: '2026-11-01',
  end: '2026-12-01',
};

describe('buildQuickCollectRequest', () => {
  it('现货 raw symbol 转为完整 ID，且只提交后端允许字段', () => {
    const request = buildQuickCollectRequest({ ...base, tradingMode: 'spot' });
    expect(request).toEqual({
      instrument_ids: ['BTCUSDT.BINANCE'],
      interval: ['15m', '1h'],
      start: '2026-11-01',
      end: '2026-12-01',
      max_workers: 4,
      mode: 'inc',
      data_type: 'kline',
    });
    // DownloadCryptoRequest extra=forbid：旧字段出现任意一个都会 422
    for (const legacy of ['symbols', 'exchange', 'market', 'candle_type', 'asset_class']) {
      expect(request).not.toHaveProperty(legacy);
    }
  });

  it('合约口径生成 -PERP，重复标的去重', () => {
    const request = buildQuickCollectRequest({
      ...base,
      tradingMode: 'future',
      symbols: ['BTCUSDT', 'BTCUSDT-PERP'],
    });
    expect(request.instrument_ids).toEqual(['BTCUSDT-PERP.BINANCE']);
  });

  it('已是完整 ID 时保留原 venue，不用系统交易所覆盖', () => {
    const request = buildQuickCollectRequest({
      ...base,
      tradingMode: 'spot',
      symbols: ['ethusdt.okx'],
    });
    expect(request.instrument_ids).toEqual(['ETHUSDT.OKX']);
  });

  it('任一标的非法时抛错，调用方据此整批中止', () => {
    expect(() =>
      buildQuickCollectRequest({ ...base, tradingMode: 'spot', symbols: ['BTCUSDT', 'bad id'] }),
    ).toThrow();
  });

  it('空标的列表直接抛错，不产出空 instrument_ids 请求', () => {
    expect(() =>
      buildQuickCollectRequest({ ...base, tradingMode: 'spot', symbols: [] }),
    ).toThrow();
  });
});
