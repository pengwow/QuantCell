// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from 'antd';
import { I18nextProvider } from 'react-i18next';
import type { ReactNode } from 'react';
import i18n from '@/i18n/config';
import StockSymbolsPane from './panes/StockSymbolsPane';

const dataMocks = vi.hoisted(() => ({
  getInstruments: vi.fn(),
  getStockCoverage: vi.fn(),
  getStockQuotes: vi.fn(),
  getDataPools: vi.fn(),
  getDataPoolAssets: vi.fn(),
  syncInstruments: vi.fn(),
  downloadData: vi.fn(),
  getTaskStatus: vi.fn(),
  addDataPoolAssets: vi.fn(),
}));

vi.mock('@/api/dataApi', () => ({ dataApi: dataMocks }));

function renderWithProviders(ui: ReactNode) {
  return render(
    <I18nextProvider i18n={i18n}>
      <App>{ui}</App>
    </I18nextProvider>,
  );
}

const moutai = {
  instrument_id: '600519.XSHG',
  asset_class: 'stock',
  instrument_class: 'stock',
  venue: 'XSHG',
  raw_symbol: '600519',
  name: '贵州茅台',
  status: 'active',
  attributes: { board: 'main', lot_size: 100 },
};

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
  };
});

beforeEach(() => {
  vi.clearAllMocks();
  dataMocks.getDataPools.mockResolvedValue([]);
  dataMocks.getDataPoolAssets.mockResolvedValue([]);
  dataMocks.getStockCoverage.mockResolvedValue({ items: [] });
  dataMocks.getStockQuotes.mockResolvedValue({
    market: 'cn_a',
    as_of: '15:00:00',
    items: [{
      instrument_id: '600519.XSHG',
      price: 1512,
      change: -2.01,
      change_percent: -0.13,
      volume: 2390963,
      amount: 3616596255,
      open_interest: null,
    }],
  });
  dataMocks.getInstruments.mockImplementation((params?: { limit?: number }) => {
    if (params?.limit === 1000) return Promise.resolve({ items: [moutai], total: 1 });
    return Promise.resolve({ items: [moutai], total: 1 });
  });
});

afterEach(() => {
  cleanup();
});

describe('StockSymbolsPane A 股行情列', () => {
  it('A 股展示最新价 / 涨跌幅 / 成交额与行情时间，报价只按当前页 ID 查', async () => {
    renderWithProviders(<StockSymbolsPane />);

    expect(await screen.findAllByText('1,512.00')).toBeTruthy();
    expect(screen.getAllByText('-0.13%').length).toBeGreaterThan(0);
    expect(screen.getAllByText('36.17亿').length).toBeGreaterThan(0);
    expect(screen.getAllByText('最新价').length).toBeGreaterThan(0);
    expect(screen.getAllByText('涨跌幅').length).toBeGreaterThan(0);
    expect(screen.getAllByText('成交额').length).toBeGreaterThan(0);
    expect(await screen.findByText(/行情时间 15:00:00/)).toBeTruthy();
    await waitFor(() => expect(dataMocks.getStockQuotes).toHaveBeenCalledWith('cn_a', ['600519.XSHG']));
  });

  it('切到美股：不展示 A 股行情列，也不再请求股票报价', async () => {
    renderWithProviders(<StockSymbolsPane />);
    await screen.findAllByText('1,512.00');

    fireEvent.click(screen.getByText('美股'));

    await waitFor(() => expect(dataMocks.getInstruments).toHaveBeenCalledWith(
      expect.objectContaining({ asset_class: 'stock', market: 'us' }),
    ));
    expect(screen.queryByText('最新价')).toBeNull();
    expect(screen.queryByText('成交额')).toBeNull();
    expect(dataMocks.getStockQuotes).toHaveBeenCalledTimes(1);
  });

  it('报价缺失时列显示 —，不把 0 当价格', async () => {
    dataMocks.getStockQuotes.mockResolvedValue({ market: 'cn_a', as_of: null, items: [] });
    renderWithProviders(<StockSymbolsPane />);

    expect(await screen.findAllByText('贵州茅台')).toBeTruthy();
    await waitFor(() => expect(dataMocks.getStockQuotes).toHaveBeenCalled());
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
    expect(screen.queryByText('0.00')).toBeNull();
    expect(screen.queryByText(/行情时间/)).toBeNull();
  });
});
