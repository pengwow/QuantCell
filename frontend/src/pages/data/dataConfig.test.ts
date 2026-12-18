import { describe, expect, it, vi } from 'vitest';
import { buildQuickCollectRequest, fetchAllInstruments } from './dataConfig';

const dataApiMock = vi.hoisted(() => ({ getInstruments: vi.fn() }));
vi.mock('@/api/dataApi', () => ({ dataApi: dataApiMock }));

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

describe('fetchAllInstruments', () => {
  it('按页拉全目录并保留接口 total（股票 5000+ 不再被 limit=1000 截断）', async () => {
    const first = Array.from({ length: 1000 }, (_, i) => ({ instrument_id: `S${i}` }));
    dataApiMock.getInstruments
      .mockResolvedValueOnce({ items: first, total: 1500 })
      .mockResolvedValueOnce({ items: [{ instrument_id: 'S1000' }], total: 1500 });

    const result = await fetchAllInstruments({ asset_class: 'stock', market: 'cn_a' });

    expect(result.items).toHaveLength(1001);
    expect(result.total).toBe(1500);
    expect(dataApiMock.getInstruments).toHaveBeenNthCalledWith(1, {
      asset_class: 'stock', market: 'cn_a', limit: 1000, offset: 0,
    });
    expect(dataApiMock.getInstruments).toHaveBeenNthCalledWith(2, {
      asset_class: 'stock', market: 'cn_a', limit: 1000, offset: 1000,
    });
  });
});
