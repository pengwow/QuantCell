// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { App } from 'antd';
import { I18nextProvider } from 'react-i18next';
import type { ReactNode } from 'react';
import i18n from '@/i18n/config';
import FuturesCollectionPane from './panes/FuturesCollectionPane';
import FuturesQualityPane from './panes/FuturesQualityPane';
import FuturesArchivePane from './panes/FuturesArchivePane';
import { ASSET_CLASS_BY_KEY } from './assetCatalog';

const dataMocks = vi.hoisted(() => ({
  getInstruments: vi.fn(),
  getTasks: vi.fn(),
  getTaskStatus: vi.fn(),
  downloadData: vi.fn(),
  cancelTask: vi.fn(),
  deleteTask: vi.fn(),
  checkKlineQuality: vi.fn(),
}));

const archiveMocks = vi.hoisted(() => ({
  listSymbols: vi.fn(),
  getMeta: vi.fn(),
  queryData: vi.fn(),
}));

vi.mock('@/api/dataApi', () => ({ dataApi: dataMocks }));
vi.mock('@/api/archiveApi', () => ({ archiveApi: archiveMocks }));
// 采集表单只关心「拿到完整 instrument_id」，InstrumentSelect 内部目录逻辑另有单测
vi.mock('@/components/InstrumentSelect', () => ({
  default: ({ onChange }: { onChange?: (value: string[]) => void }) => (
    <button type="button" onClick={() => onChange?.(['rb2605.SHFE'])}>
      pick-contract
    </button>
  ),
}));

function renderWithProviders(ui: ReactNode) {
  return render(
    <I18nextProvider i18n={i18n}>
      <App>{ui}</App>
    </I18nextProvider>,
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
  };
});

beforeEach(() => {
  vi.clearAllMocks();
  dataMocks.getTasks.mockResolvedValue({ tasks: [], pagination: { page: 1, page_size: 10, total: 0, pages: 0 } });
  dataMocks.getInstruments.mockResolvedValue({
    items: [{ instrument_id: 'rb2605.SHFE', asset_class: 'futures', instrument_class: 'futures', venue: 'SHFE', raw_symbol: 'rb2605', status: 'active' }],
    total: 1,
  });
});

afterEach(() => {
  cleanup();
});

describe('futures asset descriptor', () => {
  it('期货类别与日线 kind 都标为 ready（不再显示接入中）', () => {
    const futures = ASSET_CLASS_BY_KEY.futures;
    expect(futures.status).toBe('ready');
    expect(futures.statusKey).toBe('dm_asset_ready');
    expect(futures.kinds.find((kind) => kind.id === 'futuresKline')?.status).toBe('ready');
  });
});

describe('FuturesCollectionPane', () => {
  it('ready：目录拉到合约 + 空任务表给明确空态', async () => {
    renderWithProviders(<FuturesCollectionPane />);

    await waitFor(() => expect(dataMocks.getInstruments).toHaveBeenCalled());
    await waitFor(() => expect((screen.getByRole('button', { name: /开始采集/ }) as HTMLButtonElement).disabled).toBe(false));
    expect(await screen.findByText('还没有期货采集任务：上面选合约 + 区间即可提交。')).toBeTruthy();
  });

  it('disabled：目录为空时开始采集置灰，不提交假任务', async () => {
    dataMocks.getInstruments.mockResolvedValue({ items: [], total: 0 });
    renderWithProviders(<FuturesCollectionPane />);

    await waitFor(() => expect(dataMocks.getInstruments).toHaveBeenCalled());
    expect((screen.getByRole('button', { name: /开始采集/ }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: /开始采集/ }));
    expect(dataMocks.downloadData).not.toHaveBeenCalled();
  });

  it('任务轮询：提交后轮询到 completed 并刷新任务表', async () => {
    dataMocks.downloadData.mockResolvedValue({ task_id: 'fut-task-1' });
    dataMocks.getTaskStatus.mockResolvedValueOnce({
      task_id: 'fut-task-1',
      task_type: 'download_futures',
      status: 'running',
      params: {},
      progress: { total: 1, completed: 0, failed: 0, percentage: 0 },
      created_at: '2026-12-16T00:00:00',
    }).mockResolvedValue({
      task_id: 'fut-task-1',
      task_type: 'download_futures',
      status: 'completed',
      params: {},
      progress: { total: 1, completed: 1, failed: 0, percentage: 100 },
      created_at: '2026-12-16T00:00:00',
    });

    renderWithProviders(<FuturesCollectionPane />);
    await screen.findByText('pick-contract');
    fireEvent.click(screen.getByText('pick-contract'));
    fireEvent.click(screen.getByRole('button', { name: /开始采集/ }));

    await waitFor(() => expect(dataMocks.downloadData).toHaveBeenCalledWith(expect.objectContaining({
      instrument_ids: ['rb2605.SHFE'],
      data_type: 'kline',
      interval: ['1d'],
    })));
    expect(await screen.findByText('运行中')).toBeTruthy();
    // 2s 轮询间隔：第二次 tick 拿到 completed → 收口并重拉任务表
    await waitFor(() => expect(dataMocks.getTaskStatus).toHaveBeenCalledTimes(2), { timeout: 4000 });
    await waitFor(() => expect(dataMocks.getTasks).toHaveBeenCalledTimes(2));
  }, 8000);
});

describe('FuturesQualityPane', () => {
  it('维度卡：完整性 / 连续性 / 有效性 / 唯一性 + 结算价一致性明细', async () => {
    dataMocks.checkKlineQuality.mockResolvedValue({
      supported: true,
      status: 'ok',
      symbol: 'rb2605.SHFE',
      interval: '1d',
      total_records: 10,
      time_range: { start: '2026-01-02', end: '2026-01-15' },
      summary: { score: 92, checks_passed: 4, checks_total: 5 },
      details: {
        integrity: { status: 'pass', total_records: 10, missing_columns: [], missing_values: {} },
        continuity: { status: 'pass', expected_records: 10, actual_records: 10, missing_records: 0, calendar: 'futures_sessions' },
        validity: { status: 'pass', issues: {} },
        uniqueness: { status: 'pass', duplicate_count: 0 },
        consistency: { status: 'warning', settle_mismatch_count: 2, settle_missing_dates: ['2026-01-06'] },
      },
    });

    renderWithProviders(<FuturesQualityPane />);
    await waitFor(() => expect(dataMocks.getInstruments).toHaveBeenCalled());
    fireEvent.click(screen.getByRole('button', { name: /运行检查/ }));

    expect(await screen.findByText('完整性')).toBeTruthy();
    expect(screen.getByText('连续性')).toBeTruthy();
    expect(screen.getByText('有效性')).toBeTruthy();
    expect(screen.getByText('唯一性')).toBeTruthy();
    expect(screen.getByText('结算价一致性')).toBeTruthy();
    expect(screen.getByText('settle_mismatch_count')).toBeTruthy();
    expect(screen.getAllByText('2').length).toBeGreaterThan(0);
    expect(screen.getByText('2026-01-06')).toBeTruthy();
  });

  it('disabled：能力未放行时显示 supported=false 提示，不渲染分数', async () => {
    dataMocks.checkKlineQuality.mockResolvedValue({
      supported: false,
      status: 'unsupported',
      symbol: 'rb2605.SHFE',
      interval: '1d',
    });

    renderWithProviders(<FuturesQualityPane />);
    await waitFor(() => expect(dataMocks.getInstruments).toHaveBeenCalled());
    fireEvent.click(screen.getByRole('button', { name: /运行检查/ }));

    expect(await screen.findByText('期货质量检查尚未放行')).toBeTruthy();
    expect(screen.queryByText('质量评分')).toBeNull();
  });
});

describe('FuturesArchivePane', () => {
  it('empty：没有已采集合约时三卡都给引导空态', async () => {
    archiveMocks.listSymbols.mockResolvedValue({ symbols: [], total: 0, supported: true });
    renderWithProviders(<FuturesArchivePane />);

    await waitFor(() => expect(archiveMocks.listSymbols).toHaveBeenCalledWith('kline', 'futures', '1d', 'futures'));
    expect(screen.getAllByText('请选择标的查看归档').length).toBeGreaterThan(0);
  });

  it('empty：选中合约但区间无数据时摘要/明细都为空态', async () => {
    archiveMocks.listSymbols.mockResolvedValue({ symbols: ['rb2605.SHFE'], total: 1, supported: true });
    archiveMocks.getMeta.mockResolvedValue({ supported: true, meta: null });
    archiveMocks.queryData.mockResolvedValue({ supported: true, total: 0, rows: [], truncated: false });

    renderWithProviders(<FuturesArchivePane />);
    await waitFor(() => expect(archiveMocks.listSymbols).toHaveBeenCalled());
    fireEvent.click(screen.getByRole('button', { name: /查询/ }));

    expect(await screen.findByText('暂无归档元数据')).toBeTruthy();
    expect(screen.getByText('该合约在所选区间没有日线。')).toBeTruthy();
  });

  it('明细列含 settle / pre_settle / open_interest / turnover', async () => {
    archiveMocks.listSymbols.mockResolvedValue({ symbols: ['rb2605.SHFE'], total: 1, supported: true });
    archiveMocks.getMeta.mockResolvedValue({
      supported: true,
      meta: {
        symbol: 'rb2605.SHFE',
        kind: 'kline',
        market: 'futures',
        earliest_date: '2026-01-02',
        latest_date: '2026-01-15',
        total_rows: 10,
        file_count: 1,
        corrupt_dates: [],
        updated_at: '2026-01-15T00:00:00',
      },
    });
    archiveMocks.queryData.mockResolvedValue({
      supported: true,
      total: 1,
      truncated: false,
      rows: [{
        timestamp: 1767312000000,
        open: 3000,
        high: 3020,
        low: 2990,
        close: 3010,
        volume: 1200,
        settle: 3005,
        pre_settle: 2998,
        open_interest: 45000,
        turnover: 3600000,
      }],
    });

    renderWithProviders(<FuturesArchivePane />);
    await waitFor(() => expect(archiveMocks.listSymbols).toHaveBeenCalled());
    fireEvent.click(screen.getByRole('button', { name: /查询/ }));

    await screen.findAllByText('settle');
    for (const column of ['settle', 'pre_settle', 'open_interest']) {
      expect(screen.getAllByText(column).length).toBeGreaterThan(0);
    }
    // archive/data 的 turnover 是万元，列头必须带单位（/data/klines 才是 CNY）
    expect(screen.getAllByText('turnover（万元）').length).toBeGreaterThan(0);
  });

  it('disabled：supported=false 时提示归档未放行，不把空集当没数据', async () => {
    archiveMocks.listSymbols.mockResolvedValue({ symbols: [], total: 0, supported: false });
    archiveMocks.getMeta.mockResolvedValue({ supported: false, meta: null });
    archiveMocks.queryData.mockResolvedValue({ supported: false, total: 0, rows: [], truncated: false });

    renderWithProviders(<FuturesArchivePane />);
    await waitFor(() => expect(archiveMocks.listSymbols).toHaveBeenCalled());
    expect((await screen.findAllByText('期货归档尚未放行')).length).toBeGreaterThan(0);
  });
});
