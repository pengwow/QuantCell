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
import FuturesSymbolsPane from './panes/FuturesSymbolsPane';
import { ASSET_CLASS_BY_KEY } from './assetCatalog';

const dataMocks = vi.hoisted(() => ({
  getInstruments: vi.fn(),
  getFuturesProducts: vi.fn(),
  getFuturesQuotes: vi.fn(),
  getStockQuotes: vi.fn(),
  getDataPools: vi.fn(),
  getDataPoolAssets: vi.fn(),
  getTasks: vi.fn(),
  getTaskStatus: vi.fn(),
  downloadData: vi.fn(),
  cancelTask: vi.fn(),
  deleteTask: vi.fn(),
  checkKlineQuality: vi.fn(),
  getFuturesMainSeries: vi.fn(),
}));

const archiveMocks = vi.hoisted(() => ({
  listSymbols: vi.fn(),
  getMeta: vi.fn(),
  queryData: vi.fn(),
}));

vi.mock('@/api/dataApi', () => ({ dataApi: dataMocks }));
vi.mock('@/api/archiveApi', () => ({ archiveApi: archiveMocks }));
// 主力连续曲线是 canvas 渲染，单测只验证接待读与标记，图表本身另有组件口径
vi.mock('@/components/EChart', () => ({ default: () => <div data-testid="main-series-chart" /> }));
// 采集表单只关心「拿到完整 instrument_id / 六所过滤后的候选」，InstrumentSelect 内部目录逻辑另有单测
vi.mock('@/components/InstrumentSelect', () => ({
  default: ({ onChange, source }: {
    onChange?: (value: string[]) => void;
    source?: { directSymbols?: string[] };
  }) => (
    <div>
      <button type="button" onClick={() => onChange?.(['rb2605.SHFE'])}>
        pick-contract
      </button>
      <span data-testid="direct-symbols">{(source?.directSymbols ?? []).join(',')}</span>
    </div>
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
  dataMocks.getDataPools.mockResolvedValue([]);
  dataMocks.getDataPoolAssets.mockResolvedValue([]);
  dataMocks.getFuturesQuotes.mockResolvedValue({ items: [], as_of: null });
  dataMocks.getStockQuotes.mockResolvedValue({ items: [], as_of: null });
  dataMocks.getFuturesProducts.mockResolvedValue({
    items: [
      { venue: 'SHFE', underlying: 'rb', name: '螺纹钢', count: 2 },
      { venue: 'DCE', underlying: 'm', name: '豆粕', count: 2 },
      { venue: 'DCE', underlying: 'l_f', name: '聚乙烯月均价期货', count: 1 },
    ],
  });
  dataMocks.getInstruments.mockResolvedValue({
    items: [
      { instrument_id: 'rb2605.SHFE', asset_class: 'futures', instrument_class: 'futures', venue: 'SHFE', raw_symbol: 'rb2605', status: 'active' },
      { instrument_id: 'm2605.DCE', asset_class: 'futures', instrument_class: 'futures', venue: 'DCE', raw_symbol: 'm2605', status: 'active' },
      { instrument_id: 'SR605.CZCE', asset_class: 'futures', instrument_class: 'futures', venue: 'CZCE', raw_symbol: 'SR605', status: 'active' },
    ],
    total: 3,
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

describe('FuturesSymbolsPane', () => {
  it('品种筛选读目录 facets：下拉显示中文名，按品种代码筛选并显示中文品种名', async () => {
    dataMocks.getInstruments.mockImplementation((params?: { limit?: number; product?: string }) => {
      if (params?.limit === 1000) {
        return Promise.resolve({ items: [], total: 0 });
      }
      return Promise.resolve({
        items: [{
          instrument_id: 'rb2605.SHFE',
          asset_class: 'futures',
          instrument_class: 'futures',
          venue: 'SHFE',
          raw_symbol: 'rb2605',
          name: '螺纹钢',
          status: 'active',
          attributes: { underlying: 'rb', multiplier: 10, tick_size: 1, margin_rate: 0.1, is_main: true },
        }],
        total: 1,
      });
    });

    renderWithProviders(<FuturesSymbolsPane />);

    await waitFor(() => expect(dataMocks.getFuturesProducts).toHaveBeenCalled());
    // 不再是一排排原始代码按钮；品种列同时给出中文名与代码
    // 合约名称列与「品种」列都会出现中文品种名
    expect((await screen.findAllByText('螺纹钢')).length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: 'l_f' })).toBeNull();

    const productSelect = screen.getByRole('combobox', { name: '品种' });
    fireEvent.mouseDown(productSelect);
    expect(await screen.findByText('聚乙烯月均价期货（l_f）')).toBeTruthy();
    fireEvent.click(screen.getByText('豆粕（m）'));

    await waitFor(() => expect(dataMocks.getInstruments).toHaveBeenCalledWith(
      expect.objectContaining({ asset_class: 'futures', product: 'm' }),
    ));
  });

  it('行情列：当前页期货报价显示最新价 / 涨跌幅 / 成交量 / 持仓量 + 行情时间', async () => {
    dataMocks.getInstruments.mockImplementation((params?: { limit?: number }) => {
      if (params?.limit === 1000) return Promise.resolve({ items: [], total: 0 });
      return Promise.resolve({
        items: [{
          instrument_id: 'RB2701.SHFE',
          asset_class: 'futures',
          instrument_class: 'futures',
          venue: 'SHFE',
          raw_symbol: 'RB2701',
          name: '螺纹钢2701',
          status: 'active',
          attributes: { underlying: 'rb', multiplier: 10, tick_size: 1 },
        }],
        total: 1,
      });
    });
    dataMocks.getFuturesQuotes.mockResolvedValue({
      as_of: '2026-12-17 15:00:00',
      items: [{
        instrument_id: 'RB2701.SHFE',
        price: 3039,
        change_percent: -0.13,
        volume: 57640,
        open_interest: 272658,
      }],
    });

    renderWithProviders(<FuturesSymbolsPane />);

    expect(await screen.findAllByText('3,039.00')).toBeTruthy();
    expect(screen.getAllByText('-0.13%').length).toBeGreaterThan(0);
    expect(screen.getAllByText('5.76万').length).toBeGreaterThan(0);
    expect(screen.getAllByText('272,658').length).toBeGreaterThan(0);
    expect(await screen.findByText(/行情时间 2026-12-17 15:00:00/)).toBeTruthy();
    await waitFor(() => expect(dataMocks.getFuturesQuotes).toHaveBeenCalledWith(['RB2701.SHFE']));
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

  it('六所筛选：胶囊覆盖六所，切换后只给该所完整 ID 且保留大小写', async () => {
    renderWithProviders(<FuturesCollectionPane />);

    await waitFor(() => expect(dataMocks.getInstruments).toHaveBeenCalled());
    for (const venue of ['中金所', '上期所', '大商所', '郑商所', '上能源', '广期所']) {
      expect(screen.getByRole('button', { name: venue })).toBeTruthy();
    }
    await waitFor(() => expect(screen.getByTestId('direct-symbols').textContent).toContain('rb2605.SHFE'));

    fireEvent.click(screen.getByRole('button', { name: '上期所' }));
    expect(screen.getByTestId('direct-symbols').textContent).toBe('rb2605.SHFE');

    fireEvent.click(screen.getByRole('button', { name: '郑商所' }));
    expect(screen.getByTestId('direct-symbols').textContent).toBe('SR605.CZCE');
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

  it('六所筛选：切换交易所后质量请求用该所完整合约 ID', async () => {
    dataMocks.checkKlineQuality.mockResolvedValue({ supported: true, status: 'empty', symbol: 'SR605.CZCE', interval: '1d' });

    renderWithProviders(<FuturesQualityPane />);
    await waitFor(() => expect(dataMocks.getInstruments).toHaveBeenCalled());
    fireEvent.click(screen.getByRole('button', { name: '郑商所' }));
    fireEvent.click(screen.getByRole('button', { name: /运行检查/ }));

    await waitFor(() => expect(dataMocks.checkKlineQuality).toHaveBeenCalledWith(
      expect.objectContaining({ symbol: 'SR605.CZCE', market_type: 'futures', interval: '1d' }),
    ));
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

  it('main_series 空态：切换到主力连续时提示先采集两个合约', async () => {
    archiveMocks.listSymbols.mockResolvedValue({ symbols: ['rb2605.SHFE'], total: 1, supported: true, main_series: [] });

    renderWithProviders(<FuturesArchivePane />);
    await waitFor(() => expect(archiveMocks.listSymbols).toHaveBeenCalled());
    fireEvent.click(screen.getByText('主力连续'));

    expect(await screen.findByText('还没有可用的主力连续')).toBeTruthy();
    // 主力 ID 不在合约下拉/可选合约列表里
    expect(screen.queryByRole('button', { name: 'rb.SHFE' })).toBeNull();
  });

  it('main_series 数据态：曲线 + 明细展示当日合约与换月标记', async () => {
    archiveMocks.listSymbols.mockResolvedValue({
      symbols: ['rb2605.SHFE'],
      total: 1,
      supported: true,
      main_series: [{ venue: 'SHFE', product: 'rb', main_id: 'rb.SHFE' }],
    });
    dataMocks.getFuturesMainSeries.mockResolvedValue({
      venue: 'SHFE',
      product: 'rb',
      total: 2,
      roll_count: 1,
      rows: [
        {
          timestamp: 1767312000000,
          trading_date: '2026-01-02',
          open: 3000,
          high: 3020,
          low: 2990,
          close: 3000,
          volume: 1200,
          contract: 'RB2605.SHFE',
          roll_flag: 0,
        },
        {
          timestamp: 1767398400000,
          trading_date: '2026-01-05',
          open: 3010,
          high: 3040,
          low: 3005,
          close: 3030,
          volume: 1500,
          contract: 'RB2609.SHFE',
          roll_flag: 1,
        },
      ],
    });

    renderWithProviders(<FuturesArchivePane />);
    await waitFor(() => expect(archiveMocks.listSymbols).toHaveBeenCalled());
    // 单合约模式下 main_series 不进入可选合约列表
    expect(screen.queryByText('rb.SHFE')).toBeNull();
    fireEvent.click(screen.getByText('主力连续'));
    fireEvent.click(screen.getByRole('button', { name: /查询/ }));

    await waitFor(() => expect(dataMocks.getFuturesMainSeries).toHaveBeenCalledWith(
      expect.objectContaining({ venue: 'SHFE', product: 'rb' }),
    ));
    expect(await screen.findByText('RB2609.SHFE')).toBeTruthy();
    expect(screen.getByTestId('main-series-chart')).toBeTruthy();
    expect(screen.getByText('仅浏览/研究，不可回测')).toBeTruthy();
    // 表头 + 换月行 chip 都会出现「换月」
    expect(screen.getAllByText('换月').length).toBeGreaterThan(1);
  });

  it('六所筛选：主力连续品种按交易所过滤', async () => {
    archiveMocks.listSymbols.mockResolvedValue({
      symbols: [],
      total: 0,
      supported: true,
      main_series: [
        { venue: 'SHFE', product: 'rb', main_id: 'rb.SHFE' },
        { venue: 'DCE', product: 'm', main_id: 'm.DCE' },
      ],
    });

    renderWithProviders(<FuturesArchivePane />);
    await waitFor(() => expect(archiveMocks.listSymbols).toHaveBeenCalled());
    fireEvent.click(screen.getByText('主力连续'));
    expect(await screen.findByRole('button', { name: 'rb.SHFE' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'm.DCE' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '大商所' }));
    expect(screen.queryByRole('button', { name: 'rb.SHFE' })).toBeNull();
    expect(screen.getByRole('button', { name: 'm.DCE' })).toBeTruthy();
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
