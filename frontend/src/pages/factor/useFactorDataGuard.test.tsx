// @vitest-environment jsdom
// 守卫此前没有任何测试：raw 预检触发下载时会把 raw 当完整 ID 反解并抛 INVALID_INSTRUMENT_ID。
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useEffect } from 'react';
import { App } from 'antd';
import { I18nextProvider } from 'react-i18next';
import { MemoryRouter } from 'react-router-dom';
import i18n from '@/i18n/config';
import {
  resolveMissingInstrumentIds,
  useFactorDataGuard,
  type FactorMarket,
} from './useFactorDataGuard';

const backtestMocks = vi.hoisted(() => ({ precheckData: vi.fn() }));
const dataMocks = vi.hoisted(() => ({ downloadData: vi.fn(), getTaskStatus: vi.fn() }));
vi.mock('@/api', () => ({ backtestApi: backtestMocks }));
vi.mock('@/api/dataApi', () => ({ dataApi: dataMocks }));

type GuardApi = ReturnType<typeof useFactorDataGuard>;
const guardRef: { current: GuardApi | null } = { current: null };

function GuardHarness({ market, onGuard }: { market?: FactorMarket; onGuard: (guard: GuardApi) => void }) {
  const guard = useFactorDataGuard({ market });
  useEffect(() => { onGuard(guard); }, [guard, onGuard]);
  return <>{guard.guardModal}</>;
}

function renderGuard(market?: FactorMarket) {
  return render(
    <I18nextProvider i18n={i18n}>
      <MemoryRouter>
        <App><GuardHarness market={market} onGuard={(guard) => { guardRef.current = guard; }} /></App>
      </MemoryRouter>
    </I18nextProvider>,
  );
}

beforeAll(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: (query: string) => ({
      matches: false, media: query, onchange: null,
      addListener: () => undefined, removeListener: () => undefined,
      addEventListener: () => undefined, removeEventListener: () => undefined,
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
  guardRef.current = null;
  backtestMocks.precheckData.mockReset();
  dataMocks.downloadData.mockReset();
  dataMocks.getTaskStatus.mockReset();
});
afterEach(cleanup);

describe('resolveMissingInstrumentIds', () => {
  it('raw 请求不按完整 ID 反查，也不猜 Venue', () => {
    expect(() => resolveMissingInstrumentIds([], ['ETHBTC'], ['ETHBTC'])).not.toThrow();
    expect(resolveMissingInstrumentIds([], ['ETHBTC'], ['ETHBTC'])).toEqual([]);
    expect(resolveMissingInstrumentIds([], ['ETHBTC.BINANCE', 'BTCUSDT'], ['ETHBTC'])).toEqual([]);
  });

  it('优先后端回传 ID，其次按缺失 raw 反查本次完整 ID，并去重', () => {
    expect(resolveMissingInstrumentIds(
      ['ETHBTC.OKX', 'ETHBTC.OKX'],
      ['ETHBTC.BINANCE'],
      ['ETHBTC'],
    )).toEqual(['ETHBTC.OKX']);
    expect(resolveMissingInstrumentIds(
      [],
      ['ETHBTC.OKX', 'BTCUSDT.OKX'],
      ['ETHBTC'],
    )).toEqual(['ETHBTC.OKX']);
  });

  it('老响应完全没有 raw 匹配时仍用本次完整 ID，非法显式 ID 被丢弃', () => {
    expect(resolveMissingInstrumentIds([], ['ETHBTC.OKX'], ['ETHUSDT'])).toEqual(['ETHBTC.OKX']);
    expect(resolveMissingInstrumentIds(['ETHBTC'], ['ETHBTC.OKX'], ['ETHBTC'])).toEqual(['ETHBTC.OKX']);
  });
});

describe('useFactorDataGuard 缺数据下载', () => {
  it('完整 ID 走 instrument_ids 预检，下载保留 OKX 身份且不再抛 INVALID_INSTRUMENT_ID', async () => {
    backtestMocks.precheckData.mockResolvedValue({
      all_available: false,
      missing: [{ symbol: 'ETHBTC', interval: '1h', instrument_id: 'ETHBTC.OKX' }],
    });
    dataMocks.downloadData.mockRejectedValue(new Error('stop-after-payload'));
    renderGuard({ assetClass: 'crypto', venue: 'OKX' });

    let ok: boolean | undefined;
    await act(async () => {
      ok = await guardRef.current!.ensureData(['ETHBTC.OKX'], ['1h'], undefined, 'spot');
    });
    expect(ok).toBe(false);
    expect(backtestMocks.precheckData).toHaveBeenCalledWith({
      instrument_ids: ['ETHBTC.OKX'],
      intervals: ['1h'],
      candle_type: 'spot',
      asset_class: 'crypto',
      venue: 'OKX',
    });
    expect(screen.getByText('ETHBTC.OKX · 1h')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '立即下载并继续' }));
    await vi.waitFor(() => expect(dataMocks.downloadData).toHaveBeenCalledTimes(1));
    expect(dataMocks.downloadData).toHaveBeenCalledWith(expect.objectContaining({
      instrument_ids: ['ETHBTC.OKX'],
      interval: ['1h'],
      data_type: 'kline',
      mode: 'inc',
    }));
    expect(await screen.findByText('数据下载失败：stop-after-payload')).toBeTruthy();
  });

  it('历史 raw 预检仍可弹窗，点击下载给出可读错误而不是把 raw 当完整 ID 转换', async () => {
    backtestMocks.precheckData.mockResolvedValue({
      all_available: false,
      missing: [{ symbol: 'ETHBTC', interval: '1h' }],
    });
    renderGuard({ assetClass: 'crypto', venue: 'OKX' });

    await act(async () => {
      await guardRef.current!.ensureData(['ETHBTC'], ['1h'], undefined, 'spot');
    });
    expect(backtestMocks.precheckData).toHaveBeenCalledWith({
      raw_symbols: ['ETHBTC'],
      intervals: ['1h'],
      candle_type: 'spot',
    });
    fireEvent.click(screen.getByRole('button', { name: '立即下载并继续' }));
    expect(await screen.findByText('数据下载失败：无法确定要下载的品种，请关闭后重新选择标的')).toBeTruthy();
    expect(dataMocks.downloadData).not.toHaveBeenCalled();
  });
});