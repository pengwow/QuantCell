import { beforeEach, describe, expect, it, vi } from 'vitest';

const { getInstruments, getCollectionSymbols } = vi.hoisted(() => ({
  getInstruments: vi.fn(),
  getCollectionSymbols: vi.fn(),
}));

vi.mock('@/api/dataApi', () => ({
  dataApi: {
    getInstruments,
    getCollectionSymbols,
  },
}));

import { loadCffexIfInstruments } from './cffexIfInstruments';
import { loadSymbolSource } from './useSymbolSource';

function item(instrument_id: string, status = 'delisted') {
  return {
    instrument_id,
    raw_symbol: instrument_id.split('.')[0],
    asset_class: 'futures' as const,
    instrument_class: 'futures',
    venue: 'CFFEX',
    status,
  };
}

describe('CFFEX IF catalog', () => {
  beforeEach(() => {
    getInstruments.mockReset();
    getCollectionSymbols.mockReset();
  });

  it('分页读取期货目录、保留 delisted 与 IH、过滤国债/连续/其他 venue 并去重排序', async () => {
    getInstruments
      .mockResolvedValueOnce({
        total: 6,
        items: [item('IF2601.CFFEX', 'active'), item('IH2512.CFFEX'), item('IF888.CFFEX')],
      })
      .mockResolvedValueOnce({
        total: 6,
        items: [item('IF2512.CFFEX'), item('IF2601.CFFEX', 'active'), item('IF2512.SHFE')],
      });

    const result = await loadCffexIfInstruments();

    expect(getInstruments).toHaveBeenNthCalledWith(1, {
      asset_class: 'futures',
      venue: 'CFFEX',
      limit: 1000,
      offset: 0,
    });
    expect(getInstruments).toHaveBeenNthCalledWith(2, {
      asset_class: 'futures',
      venue: 'CFFEX',
      limit: 1000,
      offset: 3,
    });
    expect(result.items.map((entry) => entry.instrument_id)).toEqual([
      'IF2512.CFFEX',
      'IF2601.CFFEX',
      'IH2512.CFFEX',
    ]);
    expect(result.items[0].status).toBe('delisted');
    expect(result.directSymbols).toEqual(['IF2512', 'IF2601', 'IH2512']);
  });

  it('IF 选择链路不调用 crypto /collection/symbols（由组件 enabled=false 保证）', async () => {
    getCollectionSymbols.mockResolvedValue({ direct_symbols: ['BTCUSDT'] });
    const source = await loadSymbolSource({ exchange: 'BINANCE', type: 'spot' });
    expect(source.directSymbols).toEqual(['BTCUSDT']);
    expect(getCollectionSymbols).toHaveBeenCalledWith({ exchange: 'BINANCE', type: 'spot' });
    // 本测试只证明通用 source 函数仍走 collection；IF 组件测试另外断言未调用它。
    expect(getInstruments).not.toHaveBeenCalled();
  });
});
