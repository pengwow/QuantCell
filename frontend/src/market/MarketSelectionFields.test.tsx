// @vitest-environment jsdom
import { afterEach, beforeEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { Form } from 'antd';
import type { FormInstance } from 'antd';
import '@/i18n/config';
import MarketSelectionFields from './MarketSelectionFields';
import { fetchMarketCatalog } from './catalog';
import type { AssetClass, AssetClassOption, InstrumentClass, MarketCapability, MarketCatalog, MarketSelection } from './types';

vi.mock('./catalog', () => ({
  fetchMarketCatalog: vi.fn(),
  clearMarketCatalogCache: vi.fn(),
}));

const classOption = (key: InstrumentClass) => ({
  key,
  label: key.toUpperCase(),
  currency: 'USDT',
  intervals: ['15m'],
  supports_margin: false,
});

const assetOption = (key: AssetClass, venues: string[], classes: InstrumentClass[]): AssetClassOption => ({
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
    research: { label: 'research', markets: [market('crypto', 'BINANCE', 'spot')] },
    ensemble: { label: 'ensemble', markets: [market('crypto', 'BINANCE', 'spot')] },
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

type HarnessProps = {
  feature: 'backtest' | 'worker';
  initialValues?: Record<string, unknown>;
  variant?: 'select' | 'cards';
  onSelectionChange?: (selection: Partial<MarketSelection>, reason: 'user' | 'catalog') => void;
};

function renderFields({ feature, initialValues, variant, onSelectionChange }: HarnessProps) {
  // 用 renderHook 拿到稳定的 FormInstance，交给 Form 复用；避免渲染期写外部变量。
  const { result } = renderHook(() => Form.useForm());
  const [form] = result.current as [FormInstance];
  render(
    <Form form={form} initialValues={initialValues}>
      <MarketSelectionFields
        feature={feature}
        assetClassVariant={variant}
        onSelectionChange={onSelectionChange}
      />
    </Form>,
  );
  return { form: () => form };
}

afterEach(() => {
  cleanup();
});

beforeEach(() => {
  vi.mocked(fetchMarketCatalog).mockReset();
  vi.mocked(fetchMarketCatalog).mockResolvedValue(catalog);
});

describe('MarketSelectionFields', () => {
  it('挂载后补默认值：单一 ready venue/class 自动填充，回调标 catalog', async () => {
    const changes: Array<[Partial<MarketSelection>, string]> = [];
    const { form } = renderFields({
      feature: 'worker',
      onSelectionChange: (selection, reason) => changes.push([selection, reason]),
    });

    await waitFor(() => expect(form().getFieldValue('asset_class')).toBe('crypto'));
    expect(form().getFieldValue('venue')).toBe('BINANCE');
    expect(form().getFieldValue('instrument_class')).toBe('swap');
    await waitFor(() =>
      expect(changes.some(([selection, reason]) => reason === 'catalog' && selection.instrumentClass === 'swap')).toBe(
        true,
      ),
    );
  });

  it('切换资产类别先清空再按单选项回填，回调标 user', async () => {
    const changes: Array<[Partial<MarketSelection>, string]> = [];
    const { form } = renderFields({
      feature: 'backtest',
      variant: 'cards',
      initialValues: { asset_class: 'crypto', venue: 'BINANCE', instrument_class: 'spot' },
      onSelectionChange: (selection, reason) => changes.push([selection, reason]),
    });

    const stock = await screen.findByRole('radio', { name: /股票/ });
    stock.click();

    await waitFor(() => expect(form().getFieldValue('asset_class')).toBe('stock'));
    expect(form().getFieldValue('venue')).toBe('XSHG');
    expect(form().getFieldValue('instrument_class')).toBe('equity');
    expect(changes.at(-1)?.[1]).toBe('user');
    expect(changes.at(-1)?.[0]).toEqual({ assetClass: 'stock', venue: 'XSHG', instrumentClass: 'equity' });
  });

  it('唯一 ready class 时隐藏 instrument class 字段', async () => {
    const { form } = renderFields({
      feature: 'backtest',
      variant: 'cards',
      initialValues: { asset_class: 'stock' },
    });

    await waitFor(() => expect(form().getFieldValue('instrument_class')).toBe('equity'));
    // 断言 DOM 时也要 waitFor：表单 store 是同步写入，React 重渲染是异步的，
    // 直接读 store 再断言 DOM 会偶发看到上一帧的字段
    await waitFor(() => expect(screen.queryByText('交易品种')).toBeNull());
  });

  it('目录中 disabled 的当前值保留并报错，不静默改写', async () => {
    const { form } = renderFields({
      feature: 'worker',
      initialValues: { asset_class: 'crypto', venue: 'OKX', instrument_class: 'swap' },
    });

    await screen.findByText('该交易所暂不支持实盘');
    expect(form().getFieldValue('venue')).toBe('OKX');
    expect(form().getFieldValue('instrument_class')).toBe('swap');
  });

  it('能力矩阵放行 OKX 后编辑回显 OKX，不误报不可用', async () => {
    const okxReady: MarketCatalog = {
      ...catalog,
      features: {
        ...catalog.features,
        worker: {
          label: 'worker',
          markets: catalog.features.worker.markets.map((item) =>
            item.venue === 'OKX' && item.instrument_class === 'swap'
              ? { ...item, status: 'ready' as const, disabled_reason: undefined }
              : item,
          ),
        },
      },
    };
    vi.mocked(fetchMarketCatalog).mockResolvedValue(okxReady);

    const { form } = renderFields({
      feature: 'worker',
      initialValues: { asset_class: 'crypto', venue: 'OKX', instrument_class: 'swap' },
    });

    await waitFor(() => expect(form().getFieldValue('venue')).toBe('OKX'));
    expect(form().getFieldValue('instrument_class')).toBe('swap');
    expect(screen.queryByText('该交易所暂不支持实盘')).toBeNull();
  });

  it('disabled 交易所仍列在下拉里，置灰并显示 reason 文案', async () => {
    renderFields({ feature: 'worker' });

    await waitFor(() => expect(screen.getAllByRole('combobox').length).toBeGreaterThan(1));
    fireEvent.mouseDown(screen.getAllByRole('combobox')[1]);

    await waitFor(() => {
      const option = [...document.querySelectorAll('.ant-select-item-option')].find((node) =>
        node.textContent?.includes('OKX'),
      );
      expect(option).toBeTruthy();
      expect(option?.className).toContain('ant-select-item-option-disabled');
      expect(option?.textContent).toContain('该交易所暂不支持实盘');
    });
  });

  it('目录失败禁用字段并给出重试', async () => {
    vi.mocked(fetchMarketCatalog).mockRejectedValue(new Error('boom'));
    const { form } = renderFields({ feature: 'worker' });

    await screen.findByText('市场目录加载失败');
    expect(form().getFieldValue('asset_class')).toBeUndefined();

    vi.mocked(fetchMarketCatalog).mockResolvedValue(catalog);
    screen.getByRole('button', { name: /重\s*试/ }).click();

    await waitFor(() => expect(form().getFieldValue('venue')).toBe('BINANCE'));
  });
});
