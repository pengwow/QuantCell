import axios, { type AxiosInstance, type AxiosRequestConfig, type AxiosResponse } from 'axios';
import { getAccessToken, updateAccessToken, removeToken } from '../utils/tokenManager';
import { desktopBypassAuth } from '../desktop/env';
import { getApiBaseUrl, initializePortConfig, type PortConfig } from '../utils/portConfig';
import type {
  LogQueryParams,
  LogQueryResponse,
  SystemMetrics,
  LogDirectoryNode,
  LogFileInfo,
  LogDiskUsage,
  LogAutoCleanupConfig,
  CleanupResult,
} from '../pages/setting/types';
import type { StrategyInfo } from '../types/worker';
import type { BacktestTask, BacktestDetailData, BacktestSummaryData, ReplayKline, ReplayTrade, PortfolioReplayData, BacktestFactors, EffectiveMarginSpec, MarketCapabilities, AssetClass } from '../types/backtest';
import type { DecisionDetailRecord } from '../types/backtest';
import type { AccountSnapshot } from '../pages/setting/exacctData';

// ============================================
// 全局401错误处理配置
// ============================================

/**
 * 保存当前页面状态到sessionStorage，用于登录后返回
 */
const saveCurrentPageState = (): void => {
  const currentPath = window.location.pathname + window.location.search;
  const currentHash = window.location.hash;
  sessionStorage.setItem('redirect_after_login', currentPath + currentHash);
};

/**
 * 清除登录相关的所有存储数据
 */
const clearAuthData = (): void => {
  removeToken();
  localStorage.removeItem('access_token');
  localStorage.removeItem('refresh_token');
  localStorage.removeItem('quantcell_jwt_token');
};

/**
 * 处理401未授权错误 - 统一跳转登录页
 * 使用防抖机制避免重复跳转
 */
let isRedirecting = false;

// 导出供非 axios 通道（如 XRequest 中间件）复用同一套 401 跳转逻辑
export const handleUnauthorized = (): void => {
  // 桌面 local 模式：sidecar 自启绑定 127.0.0.1，后端整体豁免鉴权。
  // 个别未接豁免的端点返回 401 时跳登录页，只会把免登录用户踹出主界面
  // （桌面实录：点击菜单经 notifications/inbox 401 被硬跳 /login）。
  // 此处忽略，让页面按"无通知数据"降级。
  if (desktopBypassAuth()) return;
  if (isRedirecting) return;
  isRedirecting = true;

  // 保存当前页面状态
  saveCurrentPageState();

  // 清除认证数据
  clearAuthData();

  // 延迟跳转，确保状态保存完成
  setTimeout(() => {
    window.location.href = '/login';
    // 重置标志（虽然页面会跳转，但为了代码完整性）
    setTimeout(() => {
      isRedirecting = false;
    }, 1000);
  }, 100);
};

// ============================================
// 策略生成相关类型定义
// ============================================

/**
 * 策略生成请求
 */
export interface StrategyGenerateRequest {
  requirement: string;
  model_id?: string;
  model_name?: string;
  temperature?: number;
  template_vars?: Record<string, unknown>;
  prompt_category?: 'strategy_generation' | 'indicator_generation';
}

/**
 * 策略生成响应
 */
export interface StrategyGenerateResponse {
  code: string;
  explanation: string;
  model_used: string;
  tokens_used: {
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
  };
}

/**
 * 思维链步骤状态
 */
export interface ThinkingChainStep {
  title: string;
  description: string;
  status: 'pending' | 'processing' | 'completed' | 'error';
}

/**
 * 思维链事件数据
 */
export interface ThinkingChainEventData {
  current_step: number;
  total_steps: number;
  step_title: string;
  step_description?: string;
  step_key?: string;
  status: 'pending' | 'processing' | 'completed' | 'error';
  progress: number;
  message?: string;
}

/**
 * 流式策略生成响应
 * 优化后：仅保留思维链进度和最终结果，移除content事件
 */
export interface StrategyGenerateStreamResponse {
  type: 'thinking_chain' | 'done' | 'error';
  code?: string;
  raw_content?: string;
  data?: ThinkingChainEventData;
  metadata?: {
    request_id?: string;
    model?: string;
    elapsed_time?: number;
    chunk_count?: number;
    tokens_used?: {
      prompt_tokens: number;
      completion_tokens: number;
      total_tokens: number;
    };
    generation_time?: number;
  };
  error?: string;
  error_code?: string;
}

/**
 * 代码验证请求
 */
export interface CodeValidationRequest {
  code: string;
  language?: string;
}

/**
 * 代码验证响应
 */
export interface CodeValidationResponse {
  valid: boolean;
  errors: Array<{
    type: string;
    line: number;
    column: number;
    message: string;
  }>;
  warnings: Array<{
    type: string;
    line: number;
    message: string;
  }>;
}

/**
 * 策略模板
 */
export interface StrategyTemplate {
  id: string;
  name: string;
  category: string;
  description: string;
  parameters?: Array<{
    name: string;
    type: string;
    default: unknown;
    description: string;
  }>;
  tags?: string[];
  /** 模板源码（GET /templates 列表和 detail 都会返回） */
  code_template?: string;
}

/**
 * 策略模板分类
 */
export interface StrategyTemplateCategory {
  id: string;
  name: string;
  description: string;
}

/**
 * 策略历史记录
 */
export interface StrategyHistoryItem {
  id: string;
  title: string;
  requirement: string;
  code: string;
  explanation: string;
  model_id: string;
  temperature: number;
  tokens_used: {
    prompt_tokens: number;
    completion_tokens: number;
    total_tokens: number;
  };
  generation_time: number;
  is_valid: boolean;
  tags: string[];
  created_at: string;
  updated_at: string;
}

/**
 * 性能统计
 */
export interface PerformanceStats {
  total_requests: number;
  success_rate: number;
  avg_generation_time: number;
  avg_tokens_used: number;
  by_model: Record<string, {
    requests: number;
    success_rate: number;
    avg_time: number;
  }>;
  by_date: Record<string, {
    requests: number;
    success_rate: number;
  }>;
}

/**
 * 指标质量检查提示项
 */
export interface IndicatorQualityHint {
  severity?: string;
  message?: string;
  rule?: string;
}

/**
 * 技术指标实体
 */
export interface Indicator {
  id: number;
  name: string;
  description: string;
  code: string;
  user_id: number;
  is_buy: number;
  end_time: number;
  publish_to_community: number;
  pricing_type: string;
  price: number;
  is_encrypted: number;
  /** 当前版本号（P2-08） */
  version?: number;
}

/**
 * 指标版本快照（P2-08）
 */
export interface IndicatorVersion {
  id: number;
  indicator_id: number;
  version_no: number;
  name: string;
  description: string;
  source: string;
  is_current: boolean;
  created_at: string;
  code?: string;
}

/**
 * 指标沙箱预览结果（P2-08）
 */
export interface IndicatorPreviewResult {
  success: boolean;
  error?: string;
  plots: Array<{
    name: string;
    data: Array<number | null>;
    color?: string;
    overlay?: boolean;
    type?: string;
  }>;
  signals: Array<{
    type: string;
    text?: string;
    data: Array<number | null>;
    color?: string;
  }>;
  execution_time_ms?: number;
}

/**
 * API 响应类型
 */
export interface ApiResponse<T = unknown> {
  code: number;
  message: string;
  data: T;
}

/**
 * API 错误类型
 */
export class ApiError extends Error {
  code: number;

  constructor(code: number, message: string) {
    super(message);
    this.code = code;
    this.name = 'ApiError';
  }
}

/**
 * 配置 Axios 实例
 */
const createApiClient = (): AxiosInstance => {
  const baseUrl = getApiBaseUrl();

  return axios.create({
    baseURL: `${baseUrl}/api/v1`,
    timeout: 30000,
    headers: {
      'Content-Type': 'application/json',
    },
  });
};

export const api: AxiosInstance = createApiClient();

export const updateApiClientBaseUrl = (portConfig?: PortConfig): void => {
  const newBaseUrl = getApiBaseUrl(portConfig);

  if (newBaseUrl !== api.defaults.baseURL) {
    api.defaults.baseURL = `${newBaseUrl}/api/v1`;
    console.log(`[API] Base URL 已更新为: ${api.defaults.baseURL}`);
  }
};

/**
 * 请求拦截器
 */
api.interceptors.request.use(
  (config) => {
    const token = getAccessToken();
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => {
    console.error('请求错误:', error);
    return Promise.reject(error);
  }
);

/**
 * 响应拦截器
 * 统一处理401错误，确保所有请求都能正确响应认证失败
 */
api.interceptors.response.use(
  (response: AxiosResponse<ApiResponse>) => {
    const refreshedToken = response.headers['x-refreshed-token'];
    if (refreshedToken) {
      updateAccessToken(refreshedToken);
    }

    // 如果是blob响应（如文件下载），直接返回
    if (response.config.responseType === 'blob') {
      return response.data as unknown as AxiosResponse;
    }

    // collector 的 archive/deriv 模块返回 {success, ...业务字段}，故 success 单独声明
    const body = (response.data ?? {}) as Partial<ApiResponse> & { success?: boolean };
    const { code, message, data, success } = body;
    // 兼容三种成功形态：code=0（标准业务码）、code=200（HTTP风格）、
    // 无 code 但 success=true（archive/deriv 风格，业务字段直接在 body 顶层）
    const isStandardOk = code === 0 || code === 200;
    const isSuccessStyleOk = code === undefined && success === true;
    if (isStandardOk || isSuccessStyleOk) {
      // 标准格式解包 data；success 风格没有 data 包裹，需透传整个 body 给业务层
      // 类型不符由 apiRequest 的泛型断言兜底
      return (isSuccessStyleOk ? body : data) as unknown as AxiosResponse;
    }
    const errorMsg = message || (body as { detail?: string }).detail || '未知错误';
    console.error('API 错误:', errorMsg);
    return Promise.reject(new ApiError(code ?? -1, errorMsg));
  },
  (error) => {
    // 处理HTTP 401未授权错误
    if (error.response?.status === 401) {
      handleUnauthorized();
      return Promise.reject(new ApiError(401, '登录已过期，请重新登录'));
    }

    // 处理后端返回的401业务错误码
    if (error.response?.data?.code === 401) {
      handleUnauthorized();
      return Promise.reject(new ApiError(401, error.response.data.message || '登录已过期，请重新登录'));
    }

    // 处理HTTP 422验证错误
    if (error.response?.status === 422) {
      const errorData = error.response?.data;
      const errorMessage = errorData?.message || errorData?.detail || '请求参数验证失败';
      return Promise.reject(new ApiError(422, errorMessage));
    }

    // 处理HTTP 404等错误（兼容FastAPI默认格式 {"detail": "..."}）
    if (error.response?.data?.detail && !error.response?.data?.message) {
      return Promise.reject(new ApiError(
        error.response?.status || 404,
        error.response.data.detail
      ));
    }

    // 处理后端返回的其他业务错误
    if (error.response?.data?.message) {
      return Promise.reject(new ApiError(
        error.response?.data?.code || error.response?.status || 500,
        error.response.data.message
      ));
    }

    // 其他网络错误
    console.error('网络错误:', error);
    return Promise.reject(error);
  }
);

/**
 * API 请求方法封装
 */
export const apiRequest = {
  get: <T = unknown>(url: string, params?: unknown, config?: AxiosRequestConfig): Promise<T> => {
    return api.get(url, { params, ...config }) as Promise<T>;
  },

  post: <T = unknown>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> => {
    return api.post(url, data, config) as Promise<T>;
  },

  put: <T = unknown>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> => {
    return api.put(url, data, config) as Promise<T>;
  },

  patch: <T = unknown>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> => {
    return api.patch(url, data, config) as Promise<T>;
  },

  delete: <T = unknown>(url: string, params?: unknown, config?: AxiosRequestConfig): Promise<T> => {
    return api.delete(url, { params, ...config }) as Promise<T>;
  },
};

/** /strategy/overview 的参数键值项（name/default 必有，其余为展示用元数据，后端可能缺席） */
export interface StrategyParamRecord {
  name?: string;
  type?: string;
  default?: unknown;
  description?: string;
  min?: number | null;
  max?: number | null;
  options?: unknown[] | null;
}

/**
 * /strategy/overview 单项契约（策略 × worker × 最近回测聚合；NULL 值一律由页面显示「—」）
 * 契约字段 kind/interval/symbols/state/worker_count/latest_backtest 由后端聚合，
 * 页面不得用 /strategy/list 硬拼这些语义（状态必须是 worker 聚合的投影）。
 */
export interface StrategyOverviewItem {
  name: string;
  description?: string;
  version?: string;
  tags?: string[];
  params?: StrategyParamRecord[];
  factors?: unknown[];
  created_at?: string;
  updated_at?: string;
  source?: string;
  strategy_type?: string;
  strategy_class?: string;
  kind?: 'rule' | 'rl' | 'llm';
  interval?: string | null;
  instrument_ids?: string[] | null;
  state?: 'live' | 'paper' | 'paused' | 'stopped' | 'error' | 'undeployed';
  worker_count?: number;
  latest_backtest?: { status: string; total_return: number | null; created_at: string } | null;
  /** 后端线可能追加的累计回测次数；契约未定，缺席时详情 footer 隐藏该段（不造数） */
  backtest_count?: number;
  /** 版本快照条数（strategy_versions 真实计数；0 时详情 footer 整段不渲染） */
  version_count?: number;
}

/** GET /strategy/{name}/versions 单项：只有元信息，后端不返回 code 全文 */
export interface StrategyVersionItem {
  id: number;
  version: string | null;
  code_hash: string;
  created_at: string | null;
  code_size: number;
  /** 快照内容的行数（列表直接展示，不再为算行数去拉全文） */
  code_lines: number;
  /** 磁盘当前文件内容与该快照一致（外部改过文件则可能全为 false） */
  is_current?: boolean;
}

/** GET /strategy/{name}/versions/{id}：快照全文（预览 / 对比用） */
export interface StrategyVersionDetail extends StrategyVersionItem {
  code: string;
}

/**
 * 策略相关 API
 */
export const strategyApi = {
  getStrategies: (): Promise<{ strategies: StrategyInfo[] }> => {
    return apiRequest.get('/strategy/list');
  },

  /**
   * 策略总览：/strategy/list 每项字段 + kind/interval/symbols/state/worker_count/latest_backtest 聚合。
   * 端点由后端线提供；不可用时页面展示空态，不得回退 /strategy/list 伪造聚合列。
   */
  getStrategyOverview: (): Promise<{ strategies: StrategyOverviewItem[] }> => {
    return apiRequest.get('/strategy/overview');
  },

  /** 策略版本历史时间线（倒序，只有元信息；完整 code 不在本接口契约内） */
  getStrategyVersions: (name: string): Promise<{ count: number; versions: StrategyVersionItem[] }> => {
    return apiRequest.get(`/strategy/${encodeURIComponent(name)}/versions`);
  },

  /** 单个版本快照全文（预览 / 对比；只读） */
  getStrategyVersion: (name: string, snapshotId: number): Promise<StrategyVersionDetail> => {
    return apiRequest.get(`/strategy/${encodeURIComponent(name)}/versions/${snapshotId}`);
  },

  createStrategy: <T>(data: T) => {
    return apiRequest.post('/strategy/create', data);
  },

  updateStrategy: <T>(id: string, data: T) => {
    return apiRequest.put(`/strategy/update/${id}`, data);
  },

  deleteStrategy: (id: string) => {
    return apiRequest.delete(`/strategy/${id}`);
  },

  toggleStrategyStatus: (id: string, status: 'active' | 'inactive') => {
    return apiRequest.put(`/strategy/toggle/${id}`, { status });
  },

  getExecutionStats: () => {
    return apiRequest.get('/strategy/stats');
  },

  uploadStrategyFile: <T>(data: T) => {
    return apiRequest.post('/strategy/upload', data);
  },

  getStrategyDetail: (strategy_name: string) => {
    return apiRequest.post('/strategy/detail', { strategy_name });
  },

  parseStrategy: (strategy_name: string, file_content: string) => {
    return apiRequest.post('/strategy/parse', { strategy_name, file_content });
  },

  /**
   * AI生成策略
   * @param data 生成请求数据
   */
  generateStrategy: <T>(data: T) => {
    return apiRequest.post('/strategy/generate', data);
  },

  // —— 因子独立 CRUD ——

  getFactors: (strategyName: string) => {
    return apiRequest.get(`/strategy/${strategyName}/factors`);
  },

  replaceFactors: (strategyName: string, factors: any[]) => {
    return apiRequest.put(`/strategy/${strategyName}/factors`, factors);
  },

  addFactor: (strategyName: string, factor: any) => {
    return apiRequest.post(`/strategy/${strategyName}/factors`, factor);
  },

  removeFactor: (strategyName: string, factorName: string) => {
    return apiRequest.delete(`/strategy/${strategyName}/factors/${encodeURIComponent(factorName)}`);
  },

  updateFactor: (strategyName: string, factorName: string, patch: any) => {
    return apiRequest.patch(`/strategy/${strategyName}/factors/${encodeURIComponent(factorName)}`, patch);
  },

  /** 重新 AST 解析策略源码，覆盖 DB 里的 params + factors */
  reparseStrategy: (strategyName: string) => {
    return apiRequest.post(`/strategy/${strategyName}/reparse`);
  },
};

// 注意：dataApi 不要在这里再导出。dataApi 单向依赖本模块的 apiRequest，
// 若反向 re-export 会形成 dataApi ↔ api/index 循环，Rollup 拆 chunk 后
// 在 WKWebView 下可能命中 ESM TDZ 导致入口崩溃。需要时直接 from '@/api/dataApi'。

/**
 * 配置相关 API
 */
export const configApi = {
  getConfig: (): Promise<Record<string, unknown>> => {
    return apiRequest.get('/config/');
  },

  updateConfig: <T>(data: T) => {
    return apiRequest.post('/config/batch', data);
  },

  // schema 化设置 values 写通道（GET /config/values 仅旧 schema 渲染页使用，已随页面移除）
  updateConfigValues: (values: Record<string, string | number | boolean>) => {
    return apiRequest.put('/config/values', { values });
  },

  // 写/更新单条配置（后端 POST /config/ 的 upsert 语义）；用于 chart.indicatorParams.* 动态键
  setConfigKey: (data: { key: string; value: string; name: string; description?: string }) => {
    return apiRequest.post('/config/', data);
  },

  deleteConfigKey: (key: string) => {
    return apiRequest.delete(`/config/${key}`);
  },

  updatePluginConfig: <T extends Record<string, unknown>>(pluginName: string, data: T[]) => {
    const pluginConfigData = data.map((item: T) => ({
      ...item,
      plugin: pluginName
    }));
    return apiRequest.post('/config/batch', pluginConfigData);
  },

  getPluginConfig: (pluginName: string): Promise<Record<string, unknown>> => {
    return apiRequest.get(`/config/plugin/${pluginName}`);
  }
};

/**
 * 能力开关 API（P2-02 capability flags）
 * 只读部署能力集，供菜单过滤与页面降级使用；拦截器已解包 code=0 的 data
 */
export const capabilitiesApi = {
  getCapabilities: (): Promise<Record<string, boolean>> => {
    return apiRequest.get('/capabilities');
  }
};

/** Agent Token 用量记录（P2-06） */
export interface AgentTokenInfo {
  id: number;
  name: string;
  scope: string;
  expires_at: string | null;
  last_used_at: string | null;
  use_count: number;
  revoked: boolean;
  created_at: string;
}

/**
 * Agent Token API（P2-06）
 * 签发明文仅在 issue 响应中返回一次；撤销为软删除保留审计
 */
export const agentTokensApi = {
  list: (): Promise<AgentTokenInfo[]> => apiRequest.get('/agent/tokens'),
  issue: (data: { name: string; scope?: string; expires_days?: number | null }): Promise<{
    token: string;
    id: number;
    name: string;
    scope: string;
    expires_at: string | null;
  }> => apiRequest.post('/agent/tokens', data),
  revoke: (id: number): Promise<{ id: number; revoked: boolean }> => apiRequest.delete(`/agent/tokens/${id}`),
};

/**
 * 回测相关 API
 */
export const backtestApi = {
  /** 回测列表：服务端分页/筛选/排序，返回当前页数据 + 过滤后总数 */
  getBacktestList: (params?: {
    page?: number;
    page_size?: number;
    status?: string;
    keyword?: string;
    strategy?: string;
    /** 来源过滤：'rl' 只取 rl_model:/rl_ensemble: 前缀策略的 RL 回测任务 */
    source?: string;
    /** 策略类型过滤：rule/rl/llm（后端按策略文件 AST 判定，与「类型」列同源） */
    kind?: 'rule' | 'rl' | 'llm';
    sort_by?: string;
    sort_order?: string;
    /** 创建日期过滤起/止（含端点），YYYY-MM-DD（格式非法后端 422） */
    start_time?: string;
    end_time?: string;
  }): Promise<{ backtests: BacktestTask[]; total: number }> => {
    return apiRequest.get('/backtest/list', params);
  },

  getStrategies: (): Promise<{ strategies: StrategyInfo[] }> => {
    return apiRequest.get('/strategy/list');
  },

  /** 资产类别 / Venue / 合约类别 / 禁用原因；回测表单据此渲染，不在前端硬编码。 */
  getCapabilities: (): Promise<MarketCapabilities> => apiRequest.get('/backtest/capabilities'),

  /** 数据预检：回测传完整 ID + asset_class/venue；纯行情研究场景传 raw_symbols + candle_type。 */
  precheckData: (params: {
    instrument_ids?: string[];
    raw_symbols?: string[];
    intervals: string[];
    asset_class?: AssetClass;
    venue?: string;
    /** 仅 raw_symbols 研究路径保留；回测请求不再发送。 */
    candle_type?: string;
    /** A 股按请求区间核对数据集覆盖；加密预检保持原有文件存在性语义。 */
    start_date?: string;
    end_date?: string;
  }) =>
    apiRequest.get('/backtest/precheck-data', {
      instrument_ids: params.instrument_ids?.join(','),
      raw_symbols: params.raw_symbols?.join(','),
      intervals: params.intervals.join(','),
      asset_class: params.asset_class,
      venue: params.venue,
      ...(params.candle_type ? { candle_type: params.candle_type } : {}),
      start_date: params.start_date,
      end_date: params.end_date,
    }) as Promise<{
      all_available: boolean;
      /**
       * 数据层返回 raw symbol；ID 分支另带 `instrument_id` / `venue`（每个 ID 按自己的
       * Venue 查盘），调用方优先用它，无需再按 raw 反查。
       */
      missing: Array<{
        symbol: string;
        instrument_id?: string;
        venue?: string;
        interval: string;
        expected_path: string;
      }>;
      available: Array<{ symbol: string; interval: string }>;
    }>,

  /** A 股日线独立下载入口（完整 ID + YYYY-MM-DD），不得复用加密采集任务。 */
  downloadCnADaily: (params: {
    instrument_id: string;
    start_date: string;
    end_date: string;
  }): Promise<{
    instrument_id: string;
    rows_fetched: number;
    rows_added: number;
    source: string;
    adjust: string;
    currency: string;
  }> => apiRequest.post('/market/cn-a/daily-klines/download', params),

  /** 美股日线独立下载入口（完整 ID + YYYY-MM-DD，sina qfq），不复用 A 股/加密采集通道。 */
  downloadUsDaily: (params: {
    instrument_id: string;
    start_date: string;
    end_date: string;
  }): Promise<{
    instrument_id: string;
    venue: string;
    raw_symbol: string;
    rows_fetched: number;
    rows_added: number;
    source: string;
    adjust: string;
    currency: string;
  }> => apiRequest.post('/market/us/daily-klines/download', params),

  /** CFFEX IF 官方日线同步下载（完整 ID + YYYY-MM-DD），不复用加密采集任务。 */
  downloadCffexIfDaily: (params: {
    instrument_id: string;
    start_date: string;
    end_date: string;
  }): Promise<{
    instrument_id?: string;
    rows_fetched?: number;
    rows_added?: number;
    source?: string;
    currency?: string;
    [key: string]: unknown;
  }> => apiRequest.post('/market/cffex-if/daily-klines/download', params),

  runBacktest: <T>(data: T, signal?: AbortSignal): Promise<{
    status: string;
    message?: string;
    task_id?: string;
    data?: { task_id?: string } | null;
  }> => {
    return apiRequest.post('/backtest/run', data, { timeout: 0, signal });
  },

  // 终止回测：后端会限时等待执行线程退出确认，data.status ∈ success/forced/error
  stopBacktest: (taskId: string): Promise<{
    code: number;
    message?: string;
    data?: { status: string; message?: string } | null;
  }> => {
    return apiRequest.post('/backtest/stop', { task_id: taskId });
  },

  analyzeBacktest: (backtestId: string) => {
    return apiRequest.post('/backtest/analyze', { backtest_id: backtestId });
  },

  getBacktestDetail: (backtestId: string, instrumentId?: string): Promise<BacktestDetailData> => {
    return apiRequest.get(`/backtest/${backtestId}`, instrumentId ? { instrument_id: instrumentId } : undefined);
  },

  // 行内轻摘要（列表行点击的部分详情）：任务级字段 + 组合级指标字典，无 trades/equity 大字段
  getBacktestSummary: (backtestId: string): Promise<BacktestSummaryData> => {
    return apiRequest.get(`/backtest/${backtestId}/summary`);
  },

  // 决策详情：按 (_seq, fingerprint) 定位单条录制行，返回完整录制内容（决策/快照/Prompt/模型原始输出）
  getDecisionDetail: (
    backtestId: string,
    seq: number,
    fingerprint: string
  ): Promise<DecisionDetailRecord> => {
    return apiRequest.get(`/backtest/${backtestId}/decisions/detail`, { seq, fingerprint });
  },

  // 导出报告：后端生成自包含 HTML（口径与详情页一致），blob 拦截器直接返回文件数据
  getBacktestReport: (backtestId: string, instrumentId?: string): Promise<Blob> => {
    return apiRequest.get(`/backtest/${backtestId}/report`, instrumentId ? { instrument_id: instrumentId } : undefined, {
      responseType: 'blob',
    });
  },

  deleteBacktest: (backtestId: string) => {
    return apiRequest.delete(`/backtest/delete/${backtestId}`);
  },

  uploadStrategy: <T>(data: T) => {
    return apiRequest.post('/backtest/strategy', data);
  },

  createStrategyConfig: <T>(data: T) => {
    return apiRequest.post('/backtest/strategy/config', data);
  },

  getReplayData: (backtestId: string, instrumentId?: string): Promise<{
    id?: string;
    strategy_name?: string;
    backtest_config?: { instrument_id?: string; interval?: string };
    status?: string;
    created_at?: string;
    kline_data?: ReplayKline[];
    trades?: ReplayTrade[];
    equity_curve?: Array<{ date?: string; datetime?: string; equity?: number; [key: string]: unknown }>;
    metadata?: Record<string, unknown>;
    factors?: BacktestFactors | null;
    // 生效保证金回显：仅启用保证金时回放交易表显示「保证金占用」列（与 /detail 同源）
    margin_applied?: boolean;
    margin_specs_effective?: EffectiveMarginSpec[];
  }> => {
    return apiRequest.get(`/backtest/${backtestId}/replay`, { instrument_id: instrumentId });
  },

  getBacktestInstruments: (backtestId: string): Promise<{ instrument_ids: string[]; total?: number }> => {
    return apiRequest.get(`/backtest/${backtestId}/instruments`);
  },

  // 全局视角组合回放（统一网格 + 合并账户 + 成交流重建持仓）
  getPortfolioReplay: (backtestId: string): Promise<PortfolioReplayData> => {
    return apiRequest.get(`/backtest/${backtestId}/replay/portfolio`);
  },
};

/**
 * 技术指标相关 API
 */
export const indicatorApi = {
  getIndicators: (): Promise<Indicator[]> => {
    return apiRequest.get('/indicators');
  },

  getIndicator: (id: number): Promise<Indicator> => {
    return apiRequest.get(`/indicators/${id}`);
  },

  createIndicator: (data: Partial<Indicator>): Promise<Indicator> => {
    return apiRequest.post('/indicators', data);
  },

  updateIndicator: (id: number, data: Partial<Indicator>): Promise<Indicator> => {
    return apiRequest.put(`/indicators/${id}`, data);
  },

  deleteIndicator: (id: number): Promise<void> => {
    return apiRequest.delete(`/indicators/${id}`);
  },

  verifyCode: (code: string): Promise<{
    valid: boolean;
    message?: string;
    quality?: {
      score: number;
      level: string;
      hints: IndicatorQualityHint[];
    } | null;
  }> => {
    return apiRequest.post('/indicators/verify', { code });
  },

  /** 沙箱预览：对未保存的草稿代码做一次性求值（P2-08） */
  previewIndicator: (data: {
    code: string;
    params?: Record<string, unknown>;
    klineData?: Array<Record<string, unknown>>;
  }): Promise<IndicatorPreviewResult> => {
    return apiRequest.post('/indicators/preview', data);
  },

  /** 版本快照列表（新版本在前，P2-08） */
  getIndicatorVersions: (id: number): Promise<IndicatorVersion[]> => {
    return apiRequest.get(`/indicators/${id}/versions`);
  },

  /** 对比两个版本代码（diff 渲染由前端完成，P2-08） */
  diffIndicatorVersions: (id: number, a: number, b: number): Promise<{ a: IndicatorVersion; b: IndicatorVersion }> => {
    return apiRequest.get(`/indicators/${id}/versions/diff?a=${a}&b=${b}`);
  },

  /** 回滚到指定版本（生成 rollback 新快照，不删历史，P2-08） */
  rollbackIndicatorVersion: (id: number, versionNo: number): Promise<Indicator> => {
    return apiRequest.post(`/indicators/${id}/versions/${versionNo}/rollback`, {});
  },

  aiGenerate: (prompt: string, existingCode?: string) => {
    return apiRequest.post('/indicators/ai-generate', { prompt, existing_code: existingCode });
  },

  /**
   * 流式生成指标代码（SSE），调用 /api/v1/indicators/ai-generate
   * 使用4步思维链展示生成进度
   */
  generateIndicatorStream: (
    data: { prompt: string; existingCode?: string },
    onThinkingChain?: (data: ThinkingChainEventData) => void,
    onDone?: (result: { code?: string; raw_content?: string; quality?: { score: number; level: string; hints: IndicatorQualityHint[] } }) => void,
    onError?: (error: Error) => void
  ): (() => void) => {
    const token = getAccessToken();
    const controller = new AbortController();

    const fetchPromise = fetch(`/api/v1/indicators/ai-generate`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${token}`,
      },
      body: JSON.stringify({
        prompt: data.prompt,
        existing_code: data.existingCode || '',
      }),
      signal: controller.signal,
    });

    fetchPromise
      .then(async (response) => {
        if (response.status === 401) {
          handleUnauthorized();
          throw new Error('登录已过期，请重新登录');
        }
        if (!response.ok) {
          let errorMessage = `HTTP error! status: ${response.status}`;
          try {
            const errorData = await response.json();
            if (errorData.detail) errorMessage = errorData.detail;
            else if (errorData.message) errorMessage = errorData.message;
          } catch {
            // 响应体非 JSON（如 HTML 错误页）时保留默认错误信息
          }
          throw new Error(errorMessage);
        }

        const reader = response.body?.getReader();
        if (!reader) throw new Error('No readable stream');

        const decoder = new TextDecoder();
        let buffer = '';

        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() || '';

          for (const line of lines) {
            if (line.startsWith('data: ')) {
              try {
                const jsonData = JSON.parse(line.slice(6));
                if (jsonData.type === 'thinking_chain' && jsonData.data && onThinkingChain) {
                  onThinkingChain(jsonData.data);
                }
                if (jsonData.type === 'done' && onDone) {
                  onDone({
                    code: jsonData.code,
                    raw_content: jsonData.raw_content,
                    quality: jsonData.quality,
                  });
                }
                if (jsonData.type === 'error' && onError) {
                  onError(new Error(jsonData.error || '生成失败'));
                }
              } catch {
                // 忽略解析错误
              }
            }
          }
        }
      })
      .catch((err) => {
        if (err.name !== 'AbortError' && onError) onError(err);
      });

    return () => controller.abort();
  },

  getIndicatorParams: (id: number) => {
    return apiRequest.get(`/indicators/${id}/params`);
  },

  // ===== 指标信号提醒规则（P2-07） =====
  listAlertRules: (indicatorId?: number, builtinId?: string) => {
    const params: Record<string, unknown> = {};
    if (indicatorId != null) params.indicator_id = indicatorId;
    if (builtinId) params.builtin_id = builtinId;
    return apiRequest.get('/indicators/alerts', Object.keys(params).length ? params : undefined);
  },
  // 系统内置指标的提醒定义（key/名称/描述/plot 线/默认参数）
  getAlertBuiltins: () => {
    return apiRequest.get('/indicators/alerts/builtins');
  },
  createAlertRule: (payload: Record<string, unknown>) => {
    return apiRequest.post('/indicators/alerts', payload);
  },
  updateAlertRule: (id: number, payload: Record<string, unknown>) => {
    return apiRequest.put(`/indicators/alerts/${id}`, payload);
  },
  deleteAlertRule: (id: number) => {
    return apiRequest.delete(`/indicators/alerts/${id}`);
  },
  testAlertRule: (id: number) => {
    return apiRequest.post(`/indicators/alerts/${id}/test`);
  },
  // 预演未保存的规则：send=false 仅返回消息预览；send=true 按所选渠道真实发送
  previewAlertRule: (payload: Record<string, unknown>, send: boolean) => {
    return apiRequest.post('/indicators/alerts/preview', { rule: payload, send });
  },
};

/**
 * 系统相关 API
 */
export const systemApi = {
  /**
   * 获取系统日志
   * @param params 查询参数
   */
  getLogs: (params?: LogQueryParams): Promise<LogQueryResponse> => {
    return apiRequest.get<LogQueryResponse>('/system/logs', params);
  },

  /**
   * 获取系统指标（连接状态、CPU、内存、磁盘等）
   */
  getSystemMetrics: (): Promise<SystemMetrics> => {
    return apiRequest.get<SystemMetrics>('/system/metrics');
  },

  // ============ 日志文件管理 API（新增）============

  /** 获取日志目录树结构 */
  getLogDirectory: (): Promise<LogDirectoryNode> => {
    return apiRequest.get<LogDirectoryNode>('/logs/files');
  },

  /** 获取单个文件详细信息 */
  getLogFileDetail: (filePath: string): Promise<LogFileInfo> => {
    return apiRequest.get<LogFileInfo>(`/logs/files/${encodeURIComponent(filePath)}`);
  },

  /** 删除单个日志文件 */
  deleteLogFile: (filePath: string): Promise<CleanupResult> => {
    return apiRequest.delete<CleanupResult>(`/logs/files/${encodeURIComponent(filePath)}`);
  },

  /** 批量删除日志文件 */
  deleteLogFilesBatch: (filePaths: string[]): Promise<CleanupResult> => {
    return apiRequest.post<CleanupResult>('/logs/files/batch', { filePaths });
  },

  /** 批量下载日志文件为ZIP */
  downloadLogFilesBatch: (filePaths: string[]): Promise<Blob> => {
    return apiRequest.post('/logs/files/batch-download', { filePaths }, { responseType: 'blob' });
  },

  /** 获取磁盘使用情况 */
  getLogDiskUsage: (): Promise<LogDiskUsage> => {
    return apiRequest.get<LogDiskUsage>('/logs/disk-usage');
  },

  /** 获取自动清理配置 */
  getAutoCleanupConfig: (): Promise<LogAutoCleanupConfig> => {
    return apiRequest.get<LogAutoCleanupConfig>('/logs/auto-cleanup/config');
  },

  /** 更新自动清理配置 */
  updateAutoCleanupConfig: (config: Partial<LogAutoCleanupConfig>): Promise<{ success: boolean; message: string; config: LogAutoCleanupConfig }> => {
    return apiRequest.put('/logs/auto-cleanup/config', config);
  },

  /** 手动执行一次清理 */
  executeCleanup: (): Promise<{ success: boolean; message: string; deletedCount?: number }> => {
    return apiRequest.post('/logs/cleanup/execute');
  },
};

/**
 * 通知设置相关 API
 */
export const notificationApi = {
  /**
   * 获取通知渠道配置
   */
  getChannels: (): Promise<{ channels: unknown[] }> => {
    return apiRequest.get('/notifications/channels');
  },

  /**
   * 保存通知渠道配置
   * @param channels 通知渠道配置列表
   */
  saveChannels: <T>(channels: T[]): Promise<{ channels: T[] }> => {
    return apiRequest.post('/notifications/channels', channels);
  },

  /**
   * 测试通知渠道
   * @param channelId 渠道ID
   * @param config 渠道配置
   */
  testChannel: <T>(channelId: string, config: T) => {
    return apiRequest.post('/notifications/test', { channel_id: channelId, config });
  },

  /**
   * 校验通知渠道可用性（启用/配置完整性/服务地址连通性，不发真实消息）
   */
  validateChannels: (
    channels: { id: string; enabled: boolean; config: Record<string, unknown> }[],
  ): Promise<{
    results: { id: string; valid: boolean; reason_code: string; detail: string }[];
  }> => {
    return apiRequest.post('/notifications/channels/validate', { channels });
  },

  /**
   * 站内收件箱列表（按 id 倒序游标分页，携带未读/已读数）
   */
  getInbox: (params?: {
    limit?: number;
    before_id?: number;
    unread?: boolean;
    task_type?: string;
  }): Promise<{
    items: InboxNotificationItem[];
    unread_count: number;
    read_count: number;
    has_more: boolean;
  }> => {
    return apiRequest.get('/notifications/inbox', params);
  },

  /**
   * 站内收件箱全部已读
   */
  markInboxRead: (): Promise<{ ok: boolean }> => {
    return apiRequest.post('/notifications/inbox/read-all');
  },

  /**
   * 单条已读（任务类通知首次已读同时置归档），返回更新后的条目；404 由拦截器抛出
   */
  markInboxItemRead: (id: number): Promise<InboxNotificationItem> => {
    return apiRequest.post(`/notifications/inbox/${id}/read`);
  },

  /**
   * 删除单条站内通知，返回删除后的全局未读数
   */
  deleteInboxItem: (id: number): Promise<{ ok: boolean; unread_count: number }> => {
    return apiRequest.delete(`/notifications/inbox/${id}`);
  },

  /**
   * 清空已读通知（保留未读），返回删除条数与剩余未读数
   */
  clearReadInbox: (): Promise<{ deleted: number; unread_count: number }> => {
    return apiRequest.delete('/notifications/inbox/read');
  },
};

/** 站内收件箱条目（与后端 common/notifications/inbox.py::_to_dict 对齐；
 * metadata 仅 WS 实时推送携带（NotificationMessage.metadata 透传），REST 列表不返回 */
export interface InboxNotificationItem {
  id: number;
  title: string;
  content: string;
  level: string; // NotificationLevel 枚举字符串：info/success/warning/error/critical
  source: string; // NotificationCategory 或任务域：system/task/.../rl_train/factor_job/...
  created_at: string | null;
  // 迁移 48 逐行语义：read = read_at 非空；任务类首次读置 processed（已读即归档）
  read: boolean;
  processed: boolean;
  /** 任务终态元数据：{ task_type, task_id, status, name? }（仅 WS 推送） */
  metadata?: Record<string, unknown>;
  /**
   * 语言中立渲染载荷（后端 notifications.display，任务类通知才有）：
   * 缺失/未知 key 时按 content 原文回退（存量中文行），仅 REST inbox 返回或 WS metadata.display 透传
   */
  display?: { key: string; params?: Record<string, unknown> } | null;
}

/**
 * AI模型配置相关 API
 */
export const aiModelApi = {
  /**
   * 获取AI模型配置列表
   */
  getModels: () => {
    return apiRequest.get('/ai-models/');
  },

  /**
   * 创建AI模型配置
   * @param data 模型配置数据
   */
  createModel: <T>(data: T) => {
    return apiRequest.post('/ai-models/', data);
  },

  /**
   * 更新AI模型配置
   * @param id 模型ID
   * @param data 模型配置数据
   */
  updateModel: <T>(id: string, data: T) => {
    return apiRequest.put(`/ai-models/${id}`, data);
  },

  /**
   * 删除AI模型配置
   * @param id 模型ID
   */
  deleteModel: (id: string) => {
    return apiRequest.delete(`/ai-models/${id}`);
  },

  /**
   * 检查模型可用性
   * @param data 检查请求数据
   */
  checkAvailability: (data: {
    provider: string;
    api_key?: string;
    api_host?: string;
    proxy_enabled?: boolean;
    proxy_url?: string;
    proxy_username?: string;
    proxy_password?: string;
  }): Promise<{
    available: boolean;
    message?: string;
    models?: Array<{ id: string; name?: string; [key: string]: unknown }>;
  }> => {
    return apiRequest.post('/ai-models/check', data);
  },

  /**
   * 获取支持的厂商列表
   */
  getProviders: () => {
    return apiRequest.get('/ai-models/providers');
  },

  /**
   * 获取默认提供商的模型
   * 返回默认提供商中 is_enabled 为 true 的模型列表
   */
  getDefaultProviderModels: (): Promise<{
    provider: { id: string; name: string; provider?: string };
    model: { id: string; name: string; provider?: string };
  }> => {
    return apiRequest.get('/ai-models/default-provider/models');
  },

  // ============================================
  // 策略生成相关 API
  // ============================================

  /**
   * 流式生成策略（SSE）
   * @param data 生成请求数据
   * @returns EventSource 实例
   */
  generateStrategy: (_data: StrategyGenerateRequest): EventSource => {
    const token = getAccessToken();

    // 检查token是否存在
    if (!token) {
      handleUnauthorized();
      throw new Error('登录已过期，请重新登录');
    }

    const url = `/api/v1/ai-models/strategy/generate?token=${encodeURIComponent(token)}`;

    // 使用 POST 方法创建 EventSource，需要通过 fetch 实现
    const eventSource = new EventSource(url);

    // 监听错误事件，处理401认证失败
    eventSource.onerror = (_error) => {
      // EventSource在认证失败时会触发error事件
      // 由于EventSource无法直接获取HTTP状态码，我们通过检查readyState来判断
      if (eventSource.readyState === EventSource.CLOSED) {
        // 连接被关闭，可能是认证失败
        handleUnauthorized();
      }
    };

    // 发送请求数据（需要在连接建立后发送）
    // 注意：标准 EventSource 不支持 POST，这里使用查询参数传递简单数据
    // 复杂数据建议使用 generateStrategyStream 方法
    return eventSource;
  },

  /**
   * 使用 fetch + ReadableStream 实现流式生成策略（优化版）
   * 仅保留思维链进度和最终结果，移除content事件流式传输
   * @param data 生成请求数据
   * @param onThinkingChain 思维链状态更新回调
   * @param onDone 生成完成回调
   * @param onError 错误回调
   * @returns 取消函数
   */
  generateStrategyStream: (
    data: StrategyGenerateRequest,
    onThinkingChain?: (data: ThinkingChainEventData) => void,
    onDone?: (result: { code?: string; raw_content?: string; metadata?: StrategyGenerateStreamResponse['metadata'] }) => void,
    onError?: (error: Error) => void
  ): (() => void) => {
    const token = getAccessToken();
    const controller = new AbortController();

    // 使用 Promise 包装 fetch 调用
    const fetchPromise = fetch('/api/v1/ai-models/strategy/generate', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${token}`,
      },
      body: JSON.stringify(data),
      signal: controller.signal,
    });

    // 立即开始处理 fetch
    fetchPromise
      .then(async (response) => {
        // 处理401未授权错误
        if (response.status === 401) {
          handleUnauthorized();
          throw new Error('登录已过期，请重新登录');
        }

        if (!response.ok) {
          // 尝试读取错误响应体
          let errorMessage = `HTTP error! status: ${response.status}`;
          try {
            const errorData = await response.json();
            if (errorData.message) {
              errorMessage = errorData.message;
            } else if (errorData.detail) {
              errorMessage = errorData.detail;
            }
          } catch {
            // 如果无法解析JSON，使用默认错误信息
          }
          throw new Error(errorMessage);
        }

        const reader = response.body?.getReader();
        if (!reader) {
          throw new Error('Response body is null');
        }

        const decoder = new TextDecoder();
        let buffer = '';

        while (true) {
          const { done, value } = await reader.read();
          if (done) break;

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() || '';

          for (const line of lines) {
            if (line.startsWith('data: ')) {
              try {
                const jsonData = JSON.parse(line.slice(6)) as StrategyGenerateStreamResponse;
                
                // 处理思维链事件
                if (jsonData.type === 'thinking_chain' && jsonData.data && onThinkingChain) {
                  onThinkingChain(jsonData.data);
                }
                
                // 处理完成事件
                if (jsonData.type === 'done' && onDone) {
                  onDone({
                    code: jsonData.code,
                    raw_content: jsonData.raw_content,
                    metadata: jsonData.metadata,
                  });
                }
                
                // 处理错误事件
                if (jsonData.type === 'error' && onError) {
                  onError(new Error(jsonData.error || '生成失败'));
                }
              } catch (e) {
                console.error('解析SSE数据失败:', e);
              }
            }
          }
        }
      })
      .catch((error) => {
        if (error.name !== 'AbortError') {
          onError?.(error);
        }
      });

    // 返回取消函数
    return () => controller.abort();
  },

  /**
   * 同步生成策略
   * @param data 生成请求数据
   * @returns 生成结果
   */
  generateStrategySync: (data: StrategyGenerateRequest): Promise<StrategyGenerateResponse> => {
    return apiRequest.post('/ai-models/strategy/generate-sync', data);
  },

  /**
   * 预加载思维链配置
   * 用于前端页面打开时快速获取激活的思维链配置
   * @param chainType 思维链类型
   * @returns 思维链配置
   */
  preloadThinkingChain: (chainType: 'strategy_generation' | 'indicator_generation' = 'strategy_generation'): Promise<{
    id: string;
    chain_type: string;
    name: string;
    description?: string;
    steps: Array<{ title: string; description?: string }>;
    is_active: boolean;
  } | null> => {
    return apiRequest.get(`/ai-models/strategy/thinking-chains/preload`, { chain_type: chainType });
  },

  /**
   * 验证代码
   * @param data 验证请求数据
   * @returns 验证结果
   */
  validateCode: (data: CodeValidationRequest): Promise<CodeValidationResponse> => {
    return apiRequest.post('/ai-models/strategy/validate-code', data);
  },

  /**
   * 获取策略模板列表
   * @param category 分类ID（可选）
   * @returns 模板列表
   */
  getTemplates: (category?: string): Promise<StrategyTemplate[]> => {
    return apiRequest.get('/ai-models/strategy/templates', { category });
  },

  /**
   * 获取策略模板分类
   * @returns 分类列表
   */
  getTemplateCategories: (): Promise<StrategyTemplateCategory[]> => {
    return apiRequest.get('/ai-models/strategy/templates/categories');
  },

  /**
   * 获取单个策略模板
   * @param id 模板ID
   * @returns 模板详情
   */
  getTemplateById: (id: string): Promise<StrategyTemplate> => {
    return apiRequest.get(`/ai-models/strategy/templates/${id}`);
  },

  /**
   * 基于模板生成策略
   * @param templateId 模板ID
   * @param params 模板参数
   * @returns 生成结果
   */
  generateFromTemplate: (
    templateId: string,
    params: Record<string, unknown>
  ): Promise<StrategyGenerateResponse> => {
    return apiRequest.post('/ai-models/strategy/generate-from-template', {
      template_id: templateId,
      parameters: params,
    });
  },

  /**
   * 获取策略生成历史记录
   * @param page 页码
   * @param pageSize 每页数量
   * @returns 历史记录列表
   */
  getHistory: (page?: number, pageSize?: number): Promise<{
    items: StrategyHistoryItem[];
    total: number;
    page: number;
    page_size: number;
  }> => {
    return apiRequest.get('/ai-models/strategy/history', { page, page_size: pageSize });
  },

  /**
   * 获取单个历史记录
   * @param id 历史记录ID
   * @returns 历史记录详情
   */
  getHistoryById: (id: string): Promise<StrategyHistoryItem> => {
    return apiRequest.get(`/ai-models/strategy/history/${id}`);
  },

  /**
   * 删除历史记录
   * @param id 历史记录ID
   */
  deleteHistory: (id: string): Promise<void> => {
    return apiRequest.delete(`/ai-models/strategy/history/${id}`);
  },

  /**
   * 基于历史记录重新生成
   * @param id 历史记录ID
   * @param newRequirement 新的需求描述（可选）
   * @returns 生成结果
   */
  regenerateFromHistory: (
    id: string,
    newRequirement?: string
  ): Promise<StrategyGenerateResponse> => {
    return apiRequest.post(`/ai-models/strategy/history/${id}/regenerate`, {
      new_requirement: newRequirement,
    });
  },

  /**
   * 获取性能统计
   * @returns 性能统计数据
   */
  getPerformanceStats: (): Promise<PerformanceStats> => {
    return apiRequest.get('/ai-models/strategy/stats');
  },
};

/**
 * 交易所配置相关 API
 * 使用系统配置表存储，name="exchange"，key=交易所英文名称
 */
export const exchangeConfigApi = {
  /**
   * 获取交易所配置列表
   */
  getConfigs: () => {
    return apiRequest.get('/exchange-configs/');
  },

  /**
   * 创建交易所配置
   * @param data 交易所配置数据
   */
  createConfig: <T>(data: T) => {
    return apiRequest.post('/exchange-configs/', data);
  },

  /**
   * 更新交易所配置
   * @param key 交易所英文名称（如 "binance", "okx"）
   * @param data 交易所配置数据
   */
  updateConfig: <T>(key: string, data: T) => {
    return apiRequest.put(`/exchange-configs/${key}`, data);
  },

  /**
   * 删除交易所配置
   * @param key 交易所英文名称（如 "binance", "okx"）
   */
  deleteConfig: (key: string) => {
    return apiRequest.delete(`/exchange-configs/${key}`);
  },

  /**
   * 获取支持的交易所列表
   */
  getExchanges: () => {
    return apiRequest.get('/exchange-configs/exchanges');
  },
};

/**
 * 环境变量配置相关 API
 * 使用系统配置表存储，name="env"
 */
export const envVarApi = {
  /**
   * 获取环境变量列表
   */
  getList: () => {
    return apiRequest.get('/env-vars/');
  },

  /**
   * 批量保存环境变量
   * @param items 环境变量列表
   */
  save:  <T>(items: T[]) => {
    return apiRequest.post('/env-vars/', items);
  },

  /**
   * 删除单个环境变量
   * @param key 环境变量键名
   */
  delete: (key: string) => {
    return apiRequest.delete(`/env-vars/${key}`);
  },
};

/**
 * 交易所连接测试相关 API
 */
export const exchangeApi = {
  /**
   * 测试交易所连接
   * @param data 连接测试参数
   */
  testConnection: (data: {
    exchange_name: string;
    api_key?: string;
    secret_key?: string;
    api_passphrase?: string;
    proxy_url?: string;
    trading_mode?: string;
    testnet?: boolean;
  }) => {
    return apiRequest.post<{
      success: boolean;
      status: string;
      message: string;
      response_time_ms?: number;
      details?: {
        tests?: Record<string, { success?: boolean; error?: string; skipped?: boolean; reason?: string }>;
      };
    }>('/exchanges/test-connection', data);
  },

  /**
   * 获取支持的交易所列表
   */
  getSupportedExchanges: () => {
    return apiRequest.get<{ exchanges: string[] }>('/exchanges/supported');
  },

  /**
   * 账户快照：余额/持仓/委托/成交（按已保存的交易所配置走真实端点）
   * 未配置密钥时返回 configured=false（而不是抛错）
   */
  getAccountSnapshot: (exchangeId: string, env?: string, refresh?: boolean) => {
    // 后端带 5min 定时同步的缓存：进入页面命中即秒回（旧数据 + 旧「刷新于」）；
    // refresh=true 强制拉新（手动刷新按钮，经代理可达 30s+ 故放宽超时）
    return apiRequest.get<AccountSnapshot>('/exchanges/account-snapshot', { exchange_id: exchangeId, env: env || undefined, refresh: refresh || undefined }, { timeout: 120_000 });
  },
};

export const initializeApiConfig = async (): Promise<void> => {
  try {
    const portConfig = await initializePortConfig();
    updateApiClientBaseUrl(portConfig);
    console.log('[API] 配置初始化完成');
  } catch (error) {
    console.error('[API] 配置初始化失败:', error);
  }
};

export default api;
