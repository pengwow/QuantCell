/**
 * 数据管理相关 API
 * 从旧版本迁移过来
 */
import { apiRequest } from './index';
import type { Task, KlineData } from '../types/data';

// 数据池（自选组）记录
export interface DataPoolRecord {
  id: string | number;
  name: string;
  description?: string;
  color?: string;
  is_default?: boolean;
  symbols?: string[];
  created_at?: string;
  updated_at?: string;
}

// 货币对条目
export interface CryptoSymbol {
  id?: string | number;
  symbol: string;
  base?: string;
  quote?: string;
}

// 标的目录条目（GET /data/instruments，三张 *_instruments 的公共列 + 类型专属 attributes）
export interface InstrumentAttributes {
  board?: string | null;
  lot_size?: number | null;
  currency?: string | null;
  base?: string | null;
  quote?: string | null;
  precision?: Record<string, unknown> | null;
  limits?: Record<string, unknown> | null;
  underlying?: string | null;
  multiplier?: number | null;
  tick_size?: number | null;
  margin_rate?: number | null;
  expiry?: string | null;
  is_main?: boolean | null;
}

export interface InstrumentItem {
  instrument_id: string;
  asset_class: 'crypto' | 'stock' | 'futures';
  instrument_class: string;
  venue: string;
  raw_symbol: string;
  name?: string | null;
  status: 'active' | 'suspended' | 'delisted';
  listed_at?: string | null;
  delisted_at?: string | null;
  attributes?: InstrumentAttributes | null;
}

export interface InstrumentListData {
  items: InstrumentItem[];
  total: number;
}

/** 期货品种筛选选项（GET /data/instruments/products）：按交易所 + 品种代码聚合在挂合约 */
export interface FuturesProductOption {
  venue: string;
  underlying: string;
  /** 目录里的品种中文名（如 螺纹钢 / 聚乙烯月均价期货），不再只有原始代码 */
  name: string;
  /** 该品种当前在挂合约数 */
  count: number;
}

/** 行情标的页的报价补充（GET /data/stock/quotes | /data/futures/quotes） */
export interface InstrumentQuote {
  instrument_id: string;
  price: number | null;
  change?: number | null;
  /** 百分比数值（如 -0.13 表示 -0.13%；期货按较上日结算价计算） */
  change_percent?: number | null;
  volume?: number | null;
  amount?: number | null;
  open_interest?: number | null;
}

export interface InstrumentQuoteListData {
  market?: string;
  /** 行情时间（A 股为快照时间戳 HH:MM:SS；期货为快照更新时间） */
  as_of?: string | null;
  items: InstrumentQuote[];
}

export interface InstrumentQuery {
  asset_class?: 'crypto' | 'stock' | 'futures';
  venue?: string;
  status?: InstrumentItem['status'];
  q?: string;
  instrument_class?: string;
  board?: string;
  product?: string;
  quote?: string;
  /** 逗号分隔的 instrument_id 白名单（自选组过滤） */
  instrument_ids?: string;
  /** 股票市场：cn_a（沪/深/北）/ us（纽交所 + 纳斯达克）；仅 asset_class=stock */
  market?: 'cn_a' | 'us';
  limit?: number;
  offset?: number;
}

// 任务子任务详情条目（任务详情列表元素）
export interface TaskDetailItem {
  task_key?: string;
  symbol?: string;
  interval?: string;
  percentage?: number;
  [key: string]: unknown;
}

// 归档水位（GET /data/archive/watermark 的 watermarks[] 元素）
export interface ArchiveWatermarkItem {
  kind: string;
  symbol_count: number;
  total_rows: number;
  earliest_date: string | null;
  latest_date: string | null;
  updated_at: string | null;
  /** 股票水位同样来自 parquet 文件（与加密同口径） */
  storage_type?: 'sqlite';
}

// 归档存储占用（storage[] 元素，bytes 为 parquet 文件大小之和）
export interface ArchiveStorageItem {
  kind: string;
  bytes: number;
}

// 单标的归档覆盖（GET /data/archive/symbol-coverage，标的简况面板用）
export interface SymbolCoverageItem {
  kind: string;
  market: string;
  intervals: string[];
  total_rows: number;
  earliest_date: string | null;
  latest_date: string | null;
}

export interface SymbolCoverageResponse {
  success?: boolean;
  symbol: string;
  market: string;
  items: SymbolCoverageItem[];
  total_rows: number;
  // 只累加 K 线类 kind 的行数（成交/快照的行不是 bar）
  bar_rows: number;
  intervals: string[];
  latest_date: string | null;
}

// 股票日线覆盖率（GET /data/stock/coverage 的 items[] 元素）
export interface StockCoverageItem {
  instrument_id: string;
  has_data: boolean;
  first_date: string | null;
  last_date: string | null;
  rows: number;
  bytes: number;
  updated_at: string | null;
}

// 股票全市场覆盖率汇总（GET /data/stock/coverage/summary）
export interface StockCoverageSummary {
  market: 'cn_a' | 'us';
  total: number;
  collected: number;
  missing: number;
  rows: number;
  bytes: number;
  first_date: string | null;
  last_date: string | null;
}

// 商品期货主力连续（GET /data/futures/main）
// 品种级 ID 形如 rb.SHFE，只是浏览/研究序列，不是可回测合约
export interface FuturesMainSeriesItem {
  venue: string;
  product: string;
  main_id: string;
}

export interface FuturesMainSeriesRow {
  /** 毫秒时间戳（接口已由纳秒折算） */
  timestamp: number;
  trading_date?: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  amount?: number | null;
  open_interest?: number | null;
  settle?: number | null;
  pre_settle?: number | null;
  turnover?: number | null;
  source?: string;
  /** 当日实际选中的合约（如 RB2609.SHFE） */
  contract?: string;
  /** 1 = 换月日 */
  roll_flag?: number;
  [key: string]: unknown;
}

export interface FuturesMainSeriesData {
  venue: string;
  product: string;
  rows: FuturesMainSeriesRow[];
  total: number;
  roll_count: number;
}

export interface ArchiveWatermarkResponse {
  success?: boolean;
  /** false = 该类别的归档根还没接（股票 / 期货），空集不代表「没数据」 */
  supported?: boolean;
  asset_class?: 'crypto' | 'stock' | 'futures';
  /** 股票水位按市场拆（cn_a / us），A 股与美股不混算 */
  market?: 'cn_a' | 'us';
  watermarks: ArchiveWatermarkItem[];
  storage: ArchiveStorageItem[];
  total_bytes: number;
  /** false = 该类别没有按 kind 可统计的字节数（当前仅未接入的 futures） */
  storage_supported?: boolean;
}

// K线质量检查结果（对应后端 /data/quality/kline 的返回结构）
export interface KlineQualityReport {
  supported?: boolean;
  status?: string;
  message?: string;
  asset_class?: string;
  symbol?: string;
  interval?: string;
  time_range?: { start?: string | null; end?: string | null };
  total_records?: number;
  summary?: {
    status?: string;
    score?: number;
    grade?: string;
    checks_passed?: number;
    checks_total?: number;
    skipped?: string[];
  };
  details?: {
    integrity?: {
      status?: string;
      total_records?: number;
      missing_columns?: string[];
      missing_values?: Record<string, number>;
    };
    continuity?: {
      status?: string;
      expected_records?: number;
      actual_records?: number;
      missing_records?: number;
      coverage_ratio?: number;
      missing_time_ranges?: Array<{ start?: string; end?: string; count?: number }>;
      // A 股：工作日近似口径 + 缺失交易日明细
      calendar?: string;
      holidays_excluded?: boolean;
      missing_dates?: string[];
    };
    uniqueness?: {
      status?: string;
      duplicate_records?: number;
      duplicate_count?: number;
      duplicate_timestamps?: Array<string | number>;
      duplicate_periods?: string[];
      duplicate_details?: Array<{
        key?: string;
        count?: number;
        records?: Array<{ row_number?: number; open?: number; high?: number; low?: number; close?: number; volume?: number }>;
      }>;
    };
    validity?: {
      status?: string;
      total_invalid_records?: number;
      // A 股：后端只给计数，明细不上页（避免把逐行数据搬进前端）
      issues?: Record<string, number>;
      negative_prices?: unknown[];
      negative_volumes?: unknown[];
      invalid_high_low?: unknown[];
      invalid_price_logic?: unknown[];
      abnormal_price_changes?: Array<{ timestamp?: number; change_pct?: number }>;
      abnormal_volumes?: Array<{ timestamp?: number; volume?: number; avg_30d_volume?: number }>;
      price_gaps?: Array<{ timestamp?: number; gap_pct?: number }>;
    };
    consistency?: {
      status?: string;
      reason?: string;
      time_format_issues?: string[];
      duplicate_codes?: string[];
      code_name_mismatches?: string[];
      inconsistent_adj_factors?: string[];
    };
    logic?: {
      status?: string;
      trading_time_issues?: string[];
      suspension_issues?: string[];
      price_limit_issues?: string[];
    };
    coverage?: {
      status?: string;
      data_start_date?: string;
      data_end_date?: string;
      expected_start_date?: string;
      expected_end_date?: string;
      missing_historical_data?: boolean;
      historical_gap_days?: number;
      missing_future_data?: boolean;
      future_gap_days?: number;
    };
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export const dataApi = {
  /**
   * 获取加密货币数据
   * @returns 加密货币数据
   */
  getCryptoData: () => {
    return apiRequest.get('/data/crypto');
  },

  /**
   * 获取股票数据
   * @returns 股票数据
   */
  getStockData: () => {
    return apiRequest.get('/data/stock');
  },

  /**
   * 开始导入数据
   * @param data 导入数据
   * @returns 导入结果
   */
  startImport: (data: Record<string, unknown>) => {
    return apiRequest.post('/data/import', data);
  },

  /**
   * 开始数据质量检查
   * @param data 检查数据
   * @returns 检查结果
   */
  startQualityCheck: (data: Record<string, unknown>) => {
    return apiRequest.post('/data/quality/check', data);
  },

  /**
   * 生成数据可视化图表
   * @param data 图表数据
   * @returns 图表 URL
   */
  generateVisualization: (data: Record<string, unknown>) => {
    return apiRequest.post('/data/visualization/generate', data);
  },

  /**
   * 获取数据采集任务列表
   * 后端返回 {tasks, pagination: {page, page_size, total, pages}}
   */
  getTasks: (params: Record<string, unknown>): Promise<{
    tasks: Task[];
    pagination: { page: number; page_size: number; total: number; pages: number };
  }> => {
    return apiRequest.get('/data/tasks', params);
  },

  /**
   * 删除采集任务记录（仅删执行历史，不删已采集的数据）
   */
  deleteTask: (taskId: string): Promise<{ task_id: string }> => {
    return apiRequest.delete(`/data/tasks/${taskId}`);
  },

  /**
   * 请求停止运行中的采集任务（协作式取消：当前标的完成后停止，已采数据保留）
   */
  cancelTask: (taskId: string): Promise<{ task_id: string }> => {
    return apiRequest.post(`/data/tasks/${taskId}/cancel`);
  },

  /**
   * 按页批量查询股票日线覆盖率（目录 join parquet footer；缺失返回 has_data=false）
   * 一次最多 200 个 ID，前端按页调用
   */
  getStockCoverage: (market: 'cn_a' | 'us', instrumentIds: string[]): Promise<{
    market: string;
    items: StockCoverageItem[];
  }> => {
    return apiRequest.get('/data/stock/coverage', { market, instrument_ids: instrumentIds.join(',') });
  },

  /**
   * 全市场覆盖率汇总（目录数 / 已采集数 / 行数 / 日期区间，后端 60s 缓存）
   */
  getStockCoverageSummary: (market: 'cn_a' | 'us'): Promise<StockCoverageSummary> => {
    return apiRequest.get('/data/stock/coverage/summary', { market });
  },

  /**
   * 读取一个品种的主力连续（GET /data/futures/main?venue=&product=）
   * 品种级 ID（rb.SHFE）不可作为回测标的；行内 contract / roll_flag 标明当日合约与换月
   */
  getFuturesMainSeries: (params: {
    venue: string;
    product: string;
    start?: string;
    end?: string;
    refresh?: boolean;
  }): Promise<FuturesMainSeriesData> => {
    return apiRequest.get('/data/futures/main', params);
  },

  /**
   * 获取任务状态
   * @param taskId 任务 ID
   * @returns 任务状态
   */
  getTaskStatus: (taskId: string) => {
    return apiRequest.get(`/data/task/${taskId}`);
  },

  /**
   * 下载加密货币数据
   * @param data 下载参数
   * @returns 下载结果
   */
  // 统一采集入口：asset_class 决定路由；股票 / 期货适配器未接时后端回 501 adapter_not_ready
  /**
   * 统一采集入口。只收 `instrument_ids`：Venue/市场/raw 由后端按标的目录反解，
   * 传 symbols / exchange / market / candle_type 会 422。
   */
  downloadData: (data: Record<string, unknown>): Promise<{
    task_id?: string;
    status?: string;
    message?: string;
  }> => {
    return apiRequest.post('/data/download', data);
  },

  /**
   * 获取数据服务状态
   * @returns 服务状态
   */
  getServiceStatus: () => {
    return apiRequest.get('/data/status');
  },

  /**
   * 获取K线数据
   * @param params 查询参数，包括symbol、interval、limit等
   * @returns K线数据
   */
  getKlines: (params: Record<string, unknown>): Promise<
    KlineData[] | {
      data?: KlineData[];
      klines?: KlineData[];
      total?: number;
      symbol?: string;
      interval?: string;
    }
  > => {
    return apiRequest.get('/data/klines', params);
  },

  /**
   * 获取加密货币符号列表
   * @param params 查询参数，包括type、exchange、filter、limit、offset等
   * @returns 加密货币符号列表
   */
  getCryptoSymbols: (params?: Record<string, unknown>): Promise<{
    symbols?: CryptoSymbol[];
    data?: { symbols?: CryptoSymbol[]; items?: CryptoSymbol[] };
    total?: number;
    offset?: number;
    limit?: number;
    exchange?: string;
  }> => {
    return apiRequest.get('/data/crypto/symbols', params);
  },

  /**
   * 获取标的目录（加密 / 股票 / 期货通用）
   * @param params 资产类别、交易所、板块、状态、搜索词、分页等
   * @returns 标的列表 + 总数（服务端分页）
   */
  getInstruments: (params?: InstrumentQuery): Promise<InstrumentListData> => {
    return apiRequest.get('/data/instruments', params);
  },

  /**
   * 期货品种筛选选项（后端按目录聚合，带中文名；不拉整页合约去重，不受目录分页上限影响）
   */
  getFuturesProducts: (): Promise<{ items: FuturesProductOption[] }> => {
    return apiRequest.get('/data/instruments/products');
  },

  /** A 股当前页报价（最新价 / 涨跌幅 / 成交额）；仅 cn_a 有数据，美股返回空 items */
  getStockQuotes: (market: string, instrumentIds: string[]): Promise<InstrumentQuoteListData> => {
    return apiRequest.get('/data/stock/quotes', { market, instrument_ids: instrumentIds.join(',') });
  },

  /** 期货当前页报价（最新价 / 较上日结算价涨跌幅 / 成交量 / 持仓量） */
  getFuturesQuotes: (instrumentIds: string[]): Promise<InstrumentQuoteListData> => {
    return apiRequest.get('/data/futures/quotes', { instrument_ids: instrumentIds.join(',') });
  },

  /**
   * 获取数据采集页面的品种选项数据
   * @param params 查询参数，包括type和exchange
   * @returns 包含资产池和直接货币对数据的响应
   */
  getCollectionSymbols: (params?: Record<string, unknown>): Promise<{
    data_pools?: DataPoolRecord[];
    direct_symbols?: string[];
  }> => {
    return apiRequest.get('/data-pools/collection/symbols', params);
  },

  /**
   * 获取商品列表
   * @param params 查询参数，包括market_type、crypto_type、exchange、filter、limit、offset等
   * @returns 商品列表数据
   */
  getProducts: (params?: Record<string, unknown>): Promise<{ products: CryptoSymbol[] }> => {
    return apiRequest.get('/data/products', params);
  },

  /**
   * 检查K线数据质量
   * @param params 查询参数，包括symbol、interval、start、end等
   * @returns K线数据质量报告
   */
  checkKlineQuality: (params: Record<string, unknown>): Promise<KlineQualityReport> => {
    return apiRequest.get('/data/quality/kline', params);
  },

  /**
   * 获取K线重复记录详情
   * @param params 查询参数，包括symbol、interval、start、end等
   * @returns K线重复记录详情
   */
  getKlineDuplicates: (params: Record<string, unknown>) => {
    return apiRequest.get('/data/quality/kline/duplicates', params);
  },

  /**
   * 处理K线重复记录
   * @param params 查询参数，包括symbol、interval、strategy、group_key等
   * @returns 重复记录处理结果
   */
  resolveKlineDuplicates: (params: Record<string, unknown>) => {
    return apiRequest.post('/data/quality/kline/duplicates/resolve', undefined, { params });
  },

  /**
   * 获取数据质量检查的下拉选项数据
   * @param params 查询参数，包括symbol、market_type、crypto_type等
   * @returns 包含货币对和时间周期列表的数据
   */
  getQualityOptions: (params: Record<string, unknown>) => {
    return apiRequest.get('/data/quality/options', params);
  },

  /**
   * 归档水位 + 存储用量聚合（按 kind 求和 `_meta.json` 与 parquet 体积）
   * 只返回真实存在的 kind：缺失的 kind 不在数组里，调用方按「无数据」处理
   */
  getArchiveWatermark: (params?: {
    asset_class?: 'crypto' | 'stock' | 'futures';
    market?: 'cn_a' | 'us';
  }): Promise<ArchiveWatermarkResponse> => {
    return apiRequest.get('/data/archive/watermark', params);
  },

  /**
   * 单个标的在某市场下已采集的覆盖（各 kind 行数 / 周期 / 日期）
   * 与 getArchiveWatermark 的区别：那是按 kind 的全市场聚合，这是「这一个标的」的明细
   */
  getSymbolCoverage: (symbol: string, market = 'spot'): Promise<SymbolCoverageResponse> => {
    return apiRequest.get('/data/archive/symbol-coverage', { symbol, market });
  },

  // ==================== 数据池（自选组）API ====================

  /**
   * 获取所有数据池（自选组）
   * @param params 查询参数，包括type类型过滤
   * @returns 数据池列表
   */
  getDataPools: (params?: { type?: string }): Promise<
    DataPoolRecord[] | { data?: DataPoolRecord[]; pools?: DataPoolRecord[]; items?: DataPoolRecord[] }
  > => {
    return apiRequest.get('/data-pools/', params);
  },

  /**
   * 创建数据池（自选组）
   * @param data 数据池信息，包括name、type、description、color、tags
   * @returns 创建结果
   */
  createDataPool: (data: {
    name: string;
    type: string;
    description?: string;
    color?: string;
    tags?: string[];
  }): Promise<{ pool_id?: string | number }> => {
    return apiRequest.post('/data-pools/', data);
  },

  /**
   * 更新数据池（自选组）
   * @param poolId 数据池ID
   * @param data 更新信息
   * @returns 更新结果
   */
  updateDataPool: (
    poolId: number,
    data: {
      name?: string;
      type?: string;
      description?: string;
      color?: string;
      tags?: string[];
    }
  ): Promise<{ code?: number; message?: string }> => {
    return apiRequest.put(`/data-pools/${poolId}`, data);
  },

  /**
   * 删除数据池（自选组）
   * @param poolId 数据池ID
   * @returns 删除结果
   */
  deleteDataPool: (poolId: number) => {
    return apiRequest.delete(`/data-pools/${poolId}`);
  },

  /**
   * 获取数据池资产列表
   * @param poolId 数据池ID
   * @returns 资产列表
   */
  getDataPoolAssets: (poolId: number): Promise<string[] | { assets?: string[] }> => {
    return apiRequest.get(`/data-pools/${poolId}/assets`);
  },

  /**
   * 批量添加资产到数据池
   * @param poolId 数据池ID
   * @param data 资产列表和类型
   * @returns 添加结果
   */
  addDataPoolAssets: (
    poolId: number,
    data: {
      assets: string[];
      asset_type: string;
    }
  ) => {
    return apiRequest.post(`/data-pools/${poolId}/assets`, data);
  },

  // ==================== 市场数据 API ====================

  /**
   * 获取市场数据（24小时行情）
   * @param data 请求体，包含symbols数组、exchange、force_refresh
   * @param signal 可选的 AbortSignal，用于取消过期请求
   * @returns 市场数据列表
   */
  getMarketData: (
    data: {
      symbols: string[];
      exchange?: string;
      force_refresh?: boolean;
    },
    signal?: AbortSignal
  ): Promise<Array<Record<string, unknown>> | { data?: Array<Record<string, unknown>> }> => {
    return apiRequest.post('/data/crypto/market-data', data, { signal });
  },

  /**
   * 同步标的目录（加密 / 股票 / 期货 统一入口）
   * @param assetClass 资产类别：crypto / stock / futures
   * @returns 同步结果（服务端同步完成后返回）
   */
  syncInstruments: (assetClass: 'crypto' | 'stock' | 'futures', market?: 'cn_a' | 'us') => {
    return apiRequest.post('/system/sync-symbols', null, {
      params: { asset_class: assetClass, ...(market ? { market } : {}) },
    });
  },

  /**
   * 获取任务的子任务详情列表
   * @param taskId 任务ID
   * @returns 子任务详情列表
   */
  getTaskDetails: (taskId: string): Promise<{ details?: TaskDetailItem[] }> => {
    return apiRequest.get(`/data/tasks/${taskId}/details`);
  },
};
