// @vitest-environment jsdom
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App, Form } from 'antd';
import { I18nextProvider } from 'react-i18next';
import { MemoryRouter } from 'react-router-dom';
import i18n from '@/i18n/config';
import BacktestConfig from './BacktestConfig';

vi.mock('../../api', () => ({
  backtestApi: { getStrategies: vi.fn().mockResolvedValue({ strategies: [] }) },
  configApi: { getConfig: vi.fn().mockResolvedValue({}) },
}));
vi.mock('../../api/dataApi', () => ({
  dataApi: {
    getDataPools: vi.fn().mockResolvedValue([]),
    getInstruments: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  },
}));
vi.mock('../../api/factor', () => ({
  factorApi: { listDetail: vi.fn().mockResolvedValue({ factors: [] }) },
}));
vi.mock('@/hooks/usePageBack', () => ({ usePageBack: () => undefined }));
vi.mock('@/components/BacktestProgressModal', () => ({ default: () => null }));
vi.mock('@/components/strategyParams/InstrumentParamOverrides', () => ({ default: () => null }));
vi.mock('@/components/InstrumentSelect', () => ({ default: () => <div data-testid="instrument-select" /> }));
vi.mock('./CffexIfDownloadModal', () => ({ default: () => null }));
vi.mock('@/market/useMarketCatalog', () => ({
  useMarketCatalog: () => ({
    catalog: {
      asset_classes: [
        { key: 'crypto', instrument_classes: [{ key: 'spot', supports_margin: false }, { key: 'swap', supports_margin: true }] },
        { key: 'stock', instrument_classes: [{ key: 'equity', supports_margin: false }] },
        { key: 'futures', instrument_classes: [{ key: 'futures', supports_margin: false }] },
      ],
      features: {
        backtest: {
          markets: [
            { asset_class: 'crypto', venue: 'BINANCE', instrument_class: 'spot', status: 'ready', intervals: ['1m', '1d'], capital_modes: ['per_symbol', 'shared'] },
            { asset_class: 'futures', venue: 'CFFEX', instrument_class: 'futures', status: 'ready', intervals: ['1d'], capital_modes: ['per_symbol'] },
            { asset_class: 'stock', venue: 'XSHG', instrument_class: 'equity', status: 'ready', intervals: ['1d'], capital_modes: ['per_symbol'] },
          ],
        },
      },
    },
  }),
}));
vi.mock('@/market/MarketSelectionFields', () => ({
  default: MockMarketSelectionFields,
}));

// 命名大写组件，避免 eslint rules-of-hooks 把 mock 函数体当成普通函数
function MockMarketSelectionFields({
  onSelectionChange,
}: {
  onSelectionChange: (next: Record<string, string>, reason: 'user') => void;
}) {
  const form = Form.useFormInstance();
  const choose = (next: Record<string, string>) => {
    form.setFieldsValue(next);
    onSelectionChange(next, 'user');
  };
  return (
    <div>
      {['assetClass', 'venue', 'instrumentClass'].map((name) => (
        <Form.Item key={name} name={name} hidden><input value="" readOnly /></Form.Item>
      ))}
      <button
        type="button"
        onClick={() => choose({ assetClass: 'futures', venue: 'CFFEX', instrumentClass: 'futures' })}
      >
        choose-if
      </button>
      <button
        type="button"
        onClick={() => choose({ assetClass: 'stock', venue: 'XSHG', instrumentClass: 'equity' })}
      >
        choose-stock
      </button>
    </div>
  );
}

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

afterEach(() => {
  cleanup();
  localStorage.clear();
});

function renderConfig() {
  return render(
    <MemoryRouter>
      <I18nextProvider i18n={i18n}>
        <App>
          <BacktestConfig />
        </App>
      </I18nextProvider>
    </MemoryRouter>,
  );
}

describe('BacktestConfig CFFEX IF conditional controls', () => {
  it('IF 隐藏股票/加密费用与杠杆，展示六项期货假设；切回股票后期货字段卸载', async () => {
    const { container } = renderConfig();

    await waitFor(() => expect(container.querySelector('#commission')).not.toBeNull());
    fireEvent.click(screen.getByRole('button', { name: 'choose-if' }));

    expect(await screen.findByText('固定保证金与费率假设')).toBeTruthy();
    expect(screen.getByText('下载股指期货日线')).toBeTruthy();
    expect(screen.getByText(/每个合约独立 CNY 资金池/)).toBeTruthy();
    for (const id of [
      'marginRate',
      'maintenanceMarginRate',
      'openFeeRate',
      'closeFeeRate',
      'closeTodayFeeRate',
      'deliveryFeeRate',
    ]) {
      expect(container.querySelector(`#${id}`), id).not.toBeNull();
    }
    expect(container.querySelector('#commission')).toBeNull();
    expect(container.querySelector('#commissionRate')).toBeNull();
    expect(container.querySelector('#stampDutyRate')).toBeNull();
    expect(container.querySelector('#transferFeeRate')).toBeNull();
    expect(container.querySelector('#regulatoryFeeRate')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'choose-stock' }));
    await waitFor(() => expect(container.querySelector('#commissionRate')).not.toBeNull());
    expect(container.querySelector('#marginRate')).toBeNull();
    expect(container.querySelector('#closeTodayFeeRate')).toBeNull();
    expect(screen.queryByText('固定保证金与费率假设')).toBeNull();
  });
});
