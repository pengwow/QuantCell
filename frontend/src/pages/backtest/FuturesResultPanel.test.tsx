// @vitest-environment jsdom
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { I18nextProvider } from 'react-i18next';
import i18n from '@/i18n/config';
import FuturesResultPanel from './FuturesResultPanel';
import { buildFuturesResultViews, effectiveRange, requestedRange } from './futuresResult';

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

function renderPanel(element: React.ReactElement) {
  return render(<I18nextProvider i18n={i18n}>{element}</I18nextProvider>);
}

describe('futures result normalization', () => {
  it('旧结果完全没有 metadata/futures 时生成安全空视图，不伪造事件', () => {
    const views = buildFuturesResultViews({
      forceFutures: true,
      instrumentIds: ['IF2512.CFFEX'],
    });
    expect(views).toHaveLength(1);
    expect(views[0].result).toEqual({});
    expect(effectiveRange(undefined, {})).toEqual({ start: undefined, end: undefined });
    expect(requestedRange(undefined, {}, '2025-11-01', '2025-12-31')).toEqual({
      start: '2025-11-01',
      end: '2025-12-31',
    });
  });

  it('拆分 Rust accounts 信封并按完整 ID 归属结算、交割和强平事件', () => {
    const views = buildFuturesResultViews({
      metadata: {
        'IF2512.CFFEX': { instrument_id: 'IF2512.CFFEX', market: 'cffex_if' },
        'IF2601.CFFEX': { instrument_id: 'IF2601.CFFEX', market: 'cffex_if' },
      },
      futures: {
        config: { margin_rate: 0.1, close_today_fee_rate: 0.00023 },
        accounts: [
          {
            instrument_id: 'IF2512.CFFEX', currency: 'CNY', multiplier: 300,
            margin_occupied: 120000, available_margin: 880000, settlement_pnl: 6000,
          },
          {
            instrument_id: 'IF2601.CFFEX', currency: 'CNY', multiplier: 300,
            margin_occupied: 240000, available_margin: 760000, settlement_pnl: -1000,
          },
        ],
        settlements: [
          { instrument_id: 'IF2512.CFFEX', trade_date: '2025-12-18', cash_delta: 3000 },
          { instrument_id: 'IF2601.CFFEX', trade_date: '2025-12-18', cash_delta: -500 },
        ],
        risk_events: [
          { instrument_id: 'IF2512.CFFEX', event_type: 'delivery', trade_date: '2025-12-19', price: 4572.2, quantity: 1 },
          { instrument_id: 'IF2601.CFFEX', event_type: 'liquidation', trade_date: '2025-12-18', reason: 'maintenance', quantity: 1 },
        ],
      },
    });

    expect(views).toHaveLength(2);
    const first = views.find((view) => view.instrumentId === 'IF2512.CFFEX');
    const second = views.find((view) => view.instrumentId === 'IF2601.CFFEX');
    expect(first?.result.margin_occupied).toBe(120000);
    expect(first?.result.settlements).toHaveLength(1);
    expect(first?.result.deliveries).toHaveLength(1);
    expect(first?.result.liquidations).toHaveLength(0);
    expect(first?.result.assumptions?.close_today_fee_rate).toBe(0.00023);
    expect(second?.result.settlements).toHaveLength(1);
    expect(second?.result.deliveries).toHaveLength(0);
    expect(second?.result.liquidations).toHaveLength(1);
  });

  it('兼容单对象和按合约索引的 futures/metadata，并读取 requested/effective 多套命名', () => {
    const views = buildFuturesResultViews({
      metadata: {
        'IF2512.CFFEX': {
          instrument_id: 'IF2512.CFFEX',
          market: 'cffex_if',
          effective_start_date: '2025-11-03',
          effective_end_date: '2025-12-19',
        },
      },
      futures: {
        'IF2512.CFFEX': {
          margin_occupied: 120000,
          available_margin: 880000,
          settlements: [],
        },
      },
    });
    expect(views[0].metadata?.market).toBe('cffex_if');
    expect(views[0].result.margin_occupied).toBe(120000);
    expect(effectiveRange(views[0].metadata, views[0].result)).toEqual({
      start: '2025-11-03',
      end: '2025-12-19',
    });
    expect(effectiveRange({ start_date: '2025-01-02', end_date: '2025-12-19' }, {})).toEqual({
      start: undefined,
      end: undefined,
    });
  });
});

describe('FuturesResultPanel', () => {
  it('旧结果缺字段仍渲染警告与空事件，不崩溃', () => {
    renderPanel(
      <FuturesResultPanel
        forceFutures
        instrumentIds={['IF2512.CFFEX']}
        requestedStart="2025-11-01"
        requestedEnd="2025-12-31"
      />,
    );
    expect(screen.getByText(/historical result lacks IF|历史结果缺少 IF/)).toBeTruthy();
    expect(screen.getAllByText(/No records|无记录/).length).toBeGreaterThanOrEqual(3);
    expect(screen.getByText('IF2512.CFFEX')).toBeTruthy();
  });

  it('展示非零拒单原因计数，未知原因保留稳定代码', () => {
    renderPanel(
      <FuturesResultPanel
        forceFutures
        instrumentIds={['IF2512.CFFEX']}
        rejectionReasons={{ insufficient_margin: 2, invalid_quantity: 1, other: 0 }}
      />,
    );

    expect(screen.getByText(/保证金不足 × 2|Insufficient margin × 2/)).toBeTruthy();
    expect(screen.getByText(/非法数量或手数 × 1|Invalid quantity or lot size × 1/)).toBeTruthy();
    expect(screen.queryByText(/other/)).toBeNull();
  });

  it('多合约全部视图只渲染一次组合级拒单原因，不随合约重复', () => {
    renderPanel(
      <FuturesResultPanel
        metadata={{
          'IF2512.CFFEX': { instrument_id: 'IF2512.CFFEX', market: 'cffex_if' },
          'IF2601.CFFEX': { instrument_id: 'IF2601.CFFEX', market: 'cffex_if' },
        }}
        futures={{
          'IF2512.CFFEX': { settlements: [] },
          'IF2601.CFFEX': { settlements: [] },
        }}
        instrumentIds={['IF2512.CFFEX', 'IF2601.CFFEX']}
        rejectionReasons={{ other: 1 }}
      />,
    );

    expect(screen.getAllByText(/其他拒单 × 1|Other rejection × 1/)).toHaveLength(1);
  });

  it('展示乘数、最后交易日、账户、有效区间和结算/交割/强平事件', async () => {
    renderPanel(
      <FuturesResultPanel
        metadata={{
          instrument_id: 'IF2512.CFFEX',
          market: 'cffex_if',
          multiplier: 300,
          last_trade_date: '2025-12-19',
          effective_start: '2025-11-03',
          effective_end: '2025-12-19',
          limitations: ['fixed fees are not historical rules'],
        }}
        futures={{
          margin_occupied: 120000,
          available_margin: 880000,
          settlement_pnl: 6000,
          realized_trade_pnl: 5800,
          total_fees: 12.34,
          settlements: [{ trading_date: '2025-12-18', settlement_pnl: 1000, fee: 1 }],
          deliveries: [{ date: '2025-12-19', delivery_price: 4572.2, quantity: 1, fee: 2 }],
          liquidations: [{ date: '2025-12-19', reason: 'maintenance', quantity: 1 }],
        }}
      />,
    );

    expect(screen.getAllByText('2025-12-19').length).toBeGreaterThan(0);
    expect(screen.getByText('fixed fees are not historical rules')).toBeTruthy();
    expect(screen.getByText(/6,000\.00/)).toBeTruthy();
    expect(screen.getByText(/120,000\.00/)).toBeTruthy();
    expect(screen.getByText('2025-12-18')).toBeTruthy();
    expect(screen.getByText('4,572.200')).toBeTruthy();
  });
});
