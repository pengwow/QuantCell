// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import InstrumentSelect from './InstrumentSelect';
import { buildInstrumentIdForMarket, InstrumentIdError } from '@/utils/instrumentId';
import { dataApi } from '@/api/dataApi';

vi.mock('@/api/dataApi', () => ({
  dataApi: {
    getInstruments: vi.fn(),
    getCollectionSymbols: vi.fn(),
  },
}));

beforeAll(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }),
  });
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

afterEach(cleanup);
beforeEach(() => {
  vi.mocked(dataApi.getInstruments).mockReset();
  vi.mocked(dataApi.getCollectionSymbols).mockReset();
});

describe('buildInstrumentIdForMarket', () => {
  it('crypto spot/swap 分别是 CODE.VENUE / CODE-PERP.VENUE', () => {
    expect(buildInstrumentIdForMarket('BTC/USDT', 'crypto', 'binance', 'spot')).toBe('BTCUSDT.BINANCE');
    expect(buildInstrumentIdForMarket('BTCUSDT', 'crypto', 'BINANCE', 'swap')).toBe('BTCUSDT-PERP.BINANCE');
    expect(buildInstrumentIdForMarket('ETHUSDT.OKX', 'crypto', 'BINANCE', 'spot')).toBe('ETHUSDT.OKX');
  });

  it('stock 由代码段推导 venue，且与显式 venue 冲突时报错', () => {
    expect(buildInstrumentIdForMarket('600000', 'stock', undefined, 'equity')).toBe('600000.XSHG');
    expect(buildInstrumentIdForMarket('000001', 'stock', 'XSHE', 'equity')).toBe('000001.XSHE');
    expect(() => buildInstrumentIdForMarket('600000', 'stock', 'XSHE', 'equity')).toThrow(InstrumentIdError);
  });

  it('缺少 venue/class 或 futures 时不猜身份', () => {
    expect(() => buildInstrumentIdForMarket('BTCUSDT', 'crypto', undefined, 'spot')).toThrowError(
      new InstrumentIdError('VENUE_REQUIRED', 'BTCUSDT'),
    );
    expect(() => buildInstrumentIdForMarket('BTCUSDT', 'crypto', 'BINANCE', undefined)).toThrow(InstrumentIdError);
    expect(() => buildInstrumentIdForMarket('ES', 'futures', 'CME', 'futures')).toThrow(InstrumentIdError);
    expect(buildInstrumentIdForMarket('IF2512', 'futures', 'CFFEX', 'futures')).toBe('IF2512.CFFEX');
  });
});

describe('InstrumentSelect', () => {
  it('crypto 缺 venue 时禁用，不返回 raw 值', () => {
    const { container } = render(
      <InstrumentSelect assetClass="crypto" instrumentClass="spot" source={{ directSymbols: ['BTC/USDT'] }} />,
    );
    expect(container.querySelector('.ant-select-disabled')).not.toBeNull();
  });

  it('多选自选组展开成完整 ID 并去重', async () => {
    const onChange = vi.fn();
    const source = {
      dataPools: [{ id: 1, name: '主流币', color: '#667eea', symbols: ['BTC/USDT', 'ETH/USDT'] }],
      directSymbols: ['BTC/USDT', 'SOL/USDT'],
    };
    render(
      <InstrumentSelect
        mode="multiple"
        assetClass="crypto"
        venue="BINANCE"
        instrumentClass="spot"
        source={source}
        onChange={onChange}
        open
      />,
    );

    fireEvent.click(await screen.findByText('主流币'));
    await waitFor(() =>
      expect(onChange).toHaveBeenCalledWith(['BTCUSDT.BINANCE', 'ETHUSDT.BINANCE'], expect.anything()),
    );
  });

  it('stock 不需要 venue，选项直接是带交易所的完整 ID', async () => {
    const onChange = vi.fn();
    render(
      <InstrumentSelect
        assetClass="stock"
        instrumentClass="equity"
        source={{ directSymbols: ['600000', '000001'] }}
        onChange={onChange}
        open
      />,
    );

    const option = await waitFor(() => {
      const node = [...document.querySelectorAll('.ant-select-item-option-content')].find(
        (item) => item.textContent === '600000.XSHG',
      );
      if (!node) throw new Error('option not rendered');
      return node;
    });
    fireEvent.click(option);
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('600000.XSHG', expect.anything()));
  });

  it('futures 目录 source 给完整 ID 时可用，且不按 CFFEX IF 规则重造', async () => {
    const onChange = vi.fn();
    const { container } = render(
      <InstrumentSelect
        assetClass="futures"
        source={{ directSymbols: ['rb2605.SHFE'] }}
        onChange={onChange}
        open
      />,
    );

    expect(container.querySelector('.ant-select-disabled')).toBeNull();
    const option = await waitFor(() => {
      const node = [...document.querySelectorAll('.ant-select-item-option-content')].find(
        (item) => item.textContent === 'rb2605.SHFE',
      );
      if (!node) throw new Error('option not rendered');
      return node;
    });
    fireEvent.click(option);
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('rb2605.SHFE', expect.anything()));
  });

  it('CFFEX IF 从目录加载已到期合约，且不请求 crypto collection symbols', async () => {
    vi.mocked(dataApi.getInstruments).mockResolvedValue({
      total: 1,
      items: [{
        instrument_id: 'IF2512.CFFEX',
        raw_symbol: 'IF2512',
        asset_class: 'futures',
        instrument_class: 'futures',
        venue: 'CFFEX',
        status: 'delisted',
      }],
    });
    const onChange = vi.fn();
    render(
      <InstrumentSelect
        mode="multiple"
        assetClass="futures"
        venue="CFFEX"
        instrumentClass="futures"
        query={{ exchange: 'CFFEX', type: 'future' }}
        onChange={onChange}
        open
      />,
    );

    expect((await screen.findAllByText('IF2512.CFFEX')).length).toBeGreaterThan(0);
    expect(dataApi.getInstruments).toHaveBeenCalledWith(expect.objectContaining({
      asset_class: 'futures',
      venue: 'CFFEX',
    }));
    expect(dataApi.getCollectionSymbols).not.toHaveBeenCalled();
  });
});
