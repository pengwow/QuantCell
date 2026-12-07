/**
 * Worker API Client
 *
 * 提供与后端 Worker API 的完整集成
 * 包括 CRUD 操作、生命周期控制、监控数据、WebSocket 日志等
 */

import { apiRequest } from './index';
import type {
  Worker,
  WorkerListResponse,
  CreateWorkerRequest,
  UpdateWorkerRequest,
  UpdateWorkerConfigRequest,
  CloneWorkerRequest,
  BatchOperationRequest,
  BatchOperationResponse,
  WorkerStatusResponse,
  HealthCheckResponse,
  WorkerMetrics,
  WorkerLog,
  WorkerTrade,
  StrategyParameter,
  UpdateStrategyParametersRequest,
  PositionInfo,
  OrderInfo,
  WorkerFilterParams,
  LogQueryParams,
  TradeQueryParams,
  MetricsHistoryParams,
  TradingSummary,
  PositionSummary,
  PnLDistribution,
  TradeHistoryChart,
  OverviewMetrics,
  OverviewWindow,
  ApiResponse,
  ShareTokenResponse,
  ShareTokenListItem,
  RiskControlUpsert,
  RiskControlOut,
  ReconcileSummaryItem,
} from '../types/worker';
import type { CascadeDecisionRecord, DecisionDetailRecord } from '../types/backtest';

// ============================================
// Worker CRUD API
// ============================================

/**
 * 获取 Worker 列表
 * @param params 筛选和分页参数
 */
export const getWorkers = (params?: WorkerFilterParams): Promise<WorkerListResponse> => {
  return apiRequest.get('/workers', params);
};

/**
 * 获取单个 Worker 详情
 * @param workerId Worker ID
 */
export const getWorker = (workerId: number): Promise<Worker> => {
  return apiRequest.get(`/workers/${workerId}`);
};

/**
 * 创建 Worker
 * @param data 创建请求数据
 */
export const createWorker = (data: CreateWorkerRequest): Promise<Worker> => {
  return apiRequest.post('/workers', data);
};

/**
 * 更新 Worker
 * @param workerId Worker ID
 * @param data 更新请求数据
 */
export const updateWorker = (workerId: number, data: UpdateWorkerRequest): Promise<Worker> => {
  return apiRequest.put(`/workers/${workerId}`, data);
};

/**
 * 部分更新 Worker 配置
 * @param workerId Worker ID
 * @param data 配置更新数据
 */
export const updateWorkerConfig = (workerId: number, data: UpdateWorkerConfigRequest): Promise<Worker> => {
  return apiRequest.patch(`/workers/${workerId}/config`, data);
};

/**
 * 删除 Worker
 * @param workerId Worker ID
 */
export const deleteWorker = (workerId: number): Promise<void> => {
  return apiRequest.delete(`/workers/${workerId}`);
};

/**
 * 克隆 Worker
 * @param workerId Worker ID
 * @param data 克隆请求数据
 */
export const cloneWorker = (workerId: number, data: CloneWorkerRequest): Promise<Worker> => {
  return apiRequest.post(`/workers/${workerId}/clone`, data);
};

/**
 * 批量操作 Worker
 * @param data 批量操作请求数据
 */
export const batchOperation = (data: BatchOperationRequest): Promise<BatchOperationResponse> => {
  return apiRequest.post('/workers/batch', data);
};

// ============================================
// Worker Lifecycle API
// ============================================

/**
 * 启动 Worker
 * @param workerId Worker ID
 * @param refPrice 参考价：数字=单标的锚点；对象=多标的 { instrument_id: refPrice }（发 ref_prices）。
 */
export const startWorker = (
  workerId: number,
  refPrice?: number | Record<string, number | null>,
): Promise<{ task_id: string; status: string }> => {
  // ref_price 缺省时不带 body：无价格计划策略 / 未升级链路行为不变
  const body =
    refPrice == null
      ? undefined
      : typeof refPrice === 'object'
        ? { ref_prices: refPrice }
        : { ref_price: refPrice };
  return apiRequest.post(`/workers/${workerId}/lifecycle/start`, body);
};

/**
 * 停止 Worker
 * @param workerId Worker ID
 */
export const stopWorker = (workerId: number): Promise<void> => {
  return apiRequest.post(`/workers/${workerId}/lifecycle/stop`);
};

/**
 * 重启 Worker
 * @param workerId Worker ID
 */
export const restartWorker = (workerId: number): Promise<{ task_id: string; status: string }> => {
  return apiRequest.post(`/workers/${workerId}/lifecycle/restart`);
};

/** 归档返回结构：archived 为每条被移动文件的 from/to 路径对 */
export interface ArchiveJournalResult {
  worker_id: number;
  archived: { from: string; to: string }[];
  hint: string;
}

/**
 * 归档 Worker journal（移动到 archive/ 子目录，下次启动 fresh start 重锚）
 * 仅 stopped / error 状态可归档；running 等状态后端返回 409
 */
export const archiveWorkerJournal = (workerId: number): Promise<ArchiveJournalResult> => {
  return apiRequest.post(`/workers/${workerId}/lifecycle/archive`);
};

/**
 * 获取 Worker 实时状态
 * @param workerId Worker ID
 */
export const getWorkerStatus = (workerId: number): Promise<WorkerStatusResponse> => {
  return apiRequest.get(`/workers/${workerId}/lifecycle/status`);
};

/**
 * Worker 健康检查
 * @param workerId Worker ID
 */
export const healthCheck = (workerId: number): Promise<HealthCheckResponse> => {
  return apiRequest.get(`/workers/${workerId}/lifecycle/health`);
};

/**
 * 手动触发一次策略优化
 * @param workerId Worker ID
 */
export const triggerOptimize = (workerId: number): Promise<ApiResponse> => {
  return apiRequest.post(`/workers/${workerId}/lifecycle/optimize`);
};

// ============================================
// Worker Monitoring API
// ============================================

/**
 * 获取 Worker 实时性能指标
 * @param workerId Worker ID
 */
export const getWorkerMetrics = (workerId: number): Promise<WorkerMetrics> => {
  return apiRequest.get(`/workers/${workerId}/monitoring/metrics`);
};

/**
 * 获取 Worker 历史性能指标
 * @param workerId Worker ID
 * @param params 查询参数
 */
export const getMetricsHistory = (
  workerId: number,
  params?: MetricsHistoryParams
): Promise<WorkerMetrics[]> => {
  return apiRequest.get(`/workers/${workerId}/monitoring/metrics/history`, params);
};

/**
 * 获取 Worker 日志
 * @param workerId Worker ID
 * @param params 查询参数
 */
export const getWorkerLogs = (workerId: number, params?: LogQueryParams): Promise<WorkerLog[]> => {
  return apiRequest.get(`/workers/${workerId}/monitoring/logs`, params);
};

/**
 * 获取最近对账摘要（resume / 周期对账报告，新→旧）
 * @param workerId Worker ID
 * @param limit 返回条数
 */
export const getReconcileSummary = (workerId: number, limit = 5): Promise<ReconcileSummaryItem[]> => {
  return apiRequest.get(`/workers/${workerId}/reconciliation/summary`, { limit });
};

/**
 * 清理 Worker 日志文件
 * @param workerId Worker ID
 */
export const clearWorkerLogs = (workerId: number): Promise<unknown> => {
  return apiRequest.delete(`/workers/${workerId}/monitoring/logs`, { confirm: true });
};

/**
 * Rust 引擎日志级别（进程级全局，live/paper 排障用）
 */
export type RustLogLevel = 'error' | 'warn' | 'info' | 'debug';

/**
 * 读取 Rust 引擎日志级别
 */
export const getRustLogLevel = (): Promise<{ level: RustLogLevel }> => {
  return apiRequest.get('/workers/rust-log-level');
};

/**
 * 切换 Rust 引擎日志级别（前端多选集合，后端聚合为单门限；
 * 进程级全局生效，影响所有 live/paper worker，后端重启回退 warn）
 * @param levels 选中级别集合（至少一个）
 */
export const setRustLogLevel = (levels: RustLogLevel[]): Promise<{ level: RustLogLevel }> => {
  return apiRequest.post('/workers/rust-log-level', { levels });
};

/**
 * 获取 Worker 交易记录
 * @param workerId Worker ID
 * @param params 查询参数
 */
export const getWorkerTrades = (
  workerId: number,
  params?: TradeQueryParams
): Promise<{ items: WorkerTrade[]; total: number; page: number; page_size: number }> => {
  return apiRequest.get(`/workers/${workerId}/monitoring/trades`, params);
};

// ============================================
// Worker 决策（paper/testnet 运行录制）
// ============================================

/**
 * 获取 Worker 决策轻列表（按时间倒序，最近 limit 条）。
 * 注意：apiRequest 拦截器已解包 ApiResponse.data，返回值即内部数据对象（与 getWorkerTrades 同惯例）。
 */
export const getWorkerDecisions = (
  workerId: number,
  limit = 500
): Promise<{ worker_id: number; total: number; decisions: CascadeDecisionRecord[] }> => {
  return apiRequest.get(`/workers/${workerId}/decisions`, { limit });
};

/** 获取单条决策详情（按录制行号 + 指纹定位） */
export const getWorkerDecisionDetail = (
  workerId: number,
  seq: number,
  fingerprint: string
): Promise<DecisionDetailRecord> => {
  return apiRequest.get(`/workers/${workerId}/decisions/detail`, { seq, fingerprint });
};

// ============================================
// SSE Log Streaming (推荐方案)
// ============================================

/**
 * SSE 日志流连接 (Server-Sent Events)
 *
 * 相比 WebSocket，SSE 具有以下优势：
 * 1. 浏览器原生支持自动重连
 * 2. 无需手动实现重连逻辑
 * 3. 更低的资源占用（~5% vs ~8%）
 * 4. 更简单的代码维护
 */
export class WorkerLogStreamSSE {
  private eventSource: EventSource | null = null;
  /** 连接的 worker，store 靠它判断能否复用已有连接 */
  readonly workerId: number;
  private onMessageCallback: ((log: WorkerLog) => void) | null = null;
  private onErrorCallback: ((error: Event) => void) | null = null;
  private onCloseCallback: (() => void) | null = null;
  private onOpenCallback: (() => void) | null = null;
  private _manuallyClosed = false;
  private _reconnectCount = 0;
  private readonly _maxReconnects = 5;

  constructor(workerId: number) {
    this.workerId = workerId;
  }

  onOpen(callback: () => void): void {
    this.onOpenCallback = callback;
  }

  connect(): void {
    if (this.eventSource) {
      console.log(`⚠️  [SSE] Worker ${this.workerId} 已有活跃连接，跳过`);
      return;
    }

    this._manuallyClosed = false;
    this._reconnectCount = 0;

    const apiBaseUrl = import.meta.env.VITE_API_BASE_URL || '';
    const httpProtocol = window.location.protocol === 'https:' ? 'https:' : 'http:';
    let host: string;

    if (apiBaseUrl) {
      host = apiBaseUrl.replace(/^https?:/, '');
    } else {
      // 开发环境：直连后端服务，避免 Vite 代理问题
      const isDev = import.meta.env.DEV;
      host = isDev ? '//localhost:8000' : `//${window.location.host}`;
    }

    const url = `${httpProtocol}${host}/api/v1/workers/${this.workerId}/monitoring/logs/stream`;

    // 获取 JWT token 并作为 query 参数传递（EventSource 无法发送自定义请求头）
    const authToken = localStorage.getItem('access_token') || localStorage.getItem('quantcell_jwt_token');
    const urlWithToken = authToken ? `${url}?token=${encodeURIComponent(authToken)}` : url;

    console.log(`[SSE] 准备连接 Worker ${this.workerId}...`);
    console.log(`[SSE] 连接 URL: ${urlWithToken}`);
    console.log(`[SSE] 协议: ${httpProtocol}, 主机: ${host}`);
    console.log(`[SSE] 环境变量 VITE_API_BASE_URL:`, apiBaseUrl || '(未设置)');
    console.log(`[SSE] 当前页面 host:`, window.location.host);
    console.log(`[SSE] 开发模式:`, import.meta.env.DEV);
    console.log(`[SSE] 是否附带 Token:`, !!authToken);

    // 创建 EventSource（浏览器原生支持自动重连）
    this.eventSource = new EventSource(urlWithToken);

    this.eventSource.onopen = () => {
      console.log(`✅ [SSE] Worker ${this.workerId} 日志流连接成功！`);
      // 浏览器自动重连成功：重置计数，否则累计到上限后连接会被永久关闭
      this._reconnectCount = 0;
      this.onOpenCallback?.();
    };

    // 监听历史日志事件
    this.eventSource.addEventListener('history', (e) => {
      try {
        const log = JSON.parse(e.data);
        this.onMessageCallback?.(log);
      } catch (error) {
        console.error('❌ [SSE] 解析历史日志失败:', error, '\n原始数据:', e.data);
      }
    });

    // 监听实时日志事件
    this.eventSource.addEventListener('log', (e) => {
      try {
        const log = JSON.parse(e.data);
        this.onMessageCallback?.(log);
      } catch (error) {
        console.error('❌ [SSE] 解析实时日志失败:', error, '\n原始数据:', e.data);
      }
    });

    // 监听错误事件
    this.eventSource.onerror = (error) => {
      if (this._manuallyClosed) return;

      const state = this.eventSource?.readyState;
      if (state === EventSource.CLOSED) {
        console.log(`🔌 [SSE] Worker ${this.workerId} 连接已关闭`);
        this.onCloseCallback?.();
      } else if (state === EventSource.CONNECTING) {
        this._reconnectCount++;
        console.warn(`⚠️ [SSE] Worker ${this.workerId} 连接中断，重连中... (${this._reconnectCount}/${this._maxReconnects})`);
        this.onErrorCallback?.(error);
        if (this._reconnectCount >= this._maxReconnects) {
          console.error(`❌ [SSE] Worker ${this.workerId} 达到最大重连次数 (${this._maxReconnects})，停止重连`);
          this.disconnect();
          return;
        }
      } else {
        console.error('❌ [SSE] Worker', this.workerId, '日志流异常:', error);
        this.onErrorCallback?.(error);
        this.onCloseCallback?.();
      }
    };
  }

  disconnect(): void {
    if (this.eventSource) {
      this._manuallyClosed = true;
      console.log(`🔌 [SSE] 断开 Worker ${this.workerId} 的 SSE 连接`);
      this.eventSource.close();
      this.eventSource = null;
    }
  }

  /**
   * 获取 EventSource 就绪状态的描述
   */
  private _getReadyStateDescription(): string {
    if (!this.eventSource) return 'undefined (EventSource 未创建)';
    const states: Record<number, string> = {
      0: 'CONNECTING - 连接中',
      1: 'OPEN - 已连接',
      2: 'CLOSED - 已关闭',
    };
    return `${states[this.eventSource.readyState] || '未知状态'} (${this.eventSource.readyState})`;
  }

  /**
   * 检查连接状态
   */
  isConnected(): boolean {
    return this.eventSource?.readyState === EventSource.OPEN;
  }

  onMessage(callback: (log: WorkerLog) => void): void {
    this.onMessageCallback = callback;
  }

  onError(callback: (error: Event) => void): void {
    this.onErrorCallback = callback;
  }

  onClose(callback: () => void): void {
    this.onCloseCallback = callback;
  }
}

// ============================================
// WebSocket Log Streaming (降级方案)
// ============================================

/**
 * WebSocket 日志流连接
 *
 * 仅用于不支持 SSE 的旧浏览器或特殊场景。
 * 新代码推荐使用 WorkerLogStreamSSE 类。
 */
export class WorkerLogStream {
  private websocket: WebSocket | null = null;
  /** 连接的 worker，store 靠它判断能否复用已有连接 */
  readonly workerId: number;
  private onMessageCallback: ((log: WorkerLog) => void) | null = null;
  private onErrorCallback: ((error: Event) => void) | null = null;
  private onCloseCallback: (() => void) | null = null;
  private onOpenCallback: (() => void) | null = null;
  private reconnectAttempts = 0;
  private maxReconnectAttempts = 5;
  private reconnectDelay = 3000;

  constructor(workerId: number) {
    this.workerId = workerId;
  }

  onOpen(callback: () => void): void {
    this.onOpenCallback = callback;
  }

  /**
   * 连接 WebSocket
   */
  connect(): void {
    if (this.websocket && (this.websocket.readyState === WebSocket.CONNECTING || this.websocket.readyState === WebSocket.OPEN)) {
      console.log(`⚠️  [WebSocket] Worker ${this.workerId} 已有活跃连接，跳过`);
      return;
    }

    const apiBaseUrl = import.meta.env.VITE_API_BASE_URL || '';
    const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';

    let wsHost: string;
    if (apiBaseUrl) {
      wsHost = apiBaseUrl.replace(/^https?:/, '');
    } else {
      // 开发环境：直连后端服务，避免 Vite WebSocket 代理问题
      const isDev = import.meta.env.DEV;
      wsHost = isDev ? '//localhost:8000' : `//${window.location.host}`;
    }

    const wsUrl = `${wsProtocol}${wsHost}/api/v1/workers/${this.workerId}/monitoring/logs/stream`;

    console.log(`[WebSocket] 准备连接 Worker ${this.workerId}...`);
    console.log(`[WebSocket] 连接 URL: ${wsUrl}`);
    console.log(`[WebSocket] 协议: ${wsProtocol}, 主机: ${wsHost}`);
    console.log(`[WebSocket] 环境变量 VITE_API_BASE_URL:`, apiBaseUrl || '(未设置)');
    console.log(`[WebSocket] 当前页面 host:`, window.location.host);
    console.log(`[WebSocket] 开发模式:`, import.meta.env.DEV);

    const ws = new WebSocket(wsUrl);
    this.websocket = ws;

    console.log(`[WebSocket] WebSocket 对象已创建, readyState: ${ws.readyState} (CONNECTING=0)`);

    ws.onopen = () => {
      console.log(`✅ [WebSocket] Worker ${this.workerId} 日志流连接成功！`);
      console.log(`✅ [WebSocket] 就绪状态: ${ws.readyState} (OPEN=1)`);
      this.reconnectAttempts = 0;
      this.onOpenCallback?.();
    };

    ws.onmessage = (event) => {
      try {
        const message = JSON.parse(event.data);

        // 后端返回的日志消息格式：{ type: "history"|"log"|"heartbeat", data: {...} }
        // 需要提取 data 字段作为实际的日志对象
        if (message && message.type && message.data) {
          const log: WorkerLog = message.data;
          this.onMessageCallback?.(log);
        } else if (message && message.timestamp) {
          // 兼容旧格式：直接返回的日志对象
          const log: WorkerLog = message;
          this.onMessageCallback?.(log);
        }
        // 忽略其他类型的消息（如 heartbeat）
      } catch (error) {
        console.error('❌ [WebSocket] 解析日志消息失败:', error, '\n原始数据:', event.data);
      }
    };

    ws.onerror = (error) => {
      console.error('❌ [WebSocket] Worker', this.workerId, '日志流连接错误:');
      console.error('  - 错误对象:', error);
      console.error('  - WebSocket 状态:', ws?.readyState, `(使用局部变量)`);
      console.error('  - this.websocket 状态:', this.websocket?.readyState, `(使用实例属性)`);
      console.error('  - 状态说明:', this._getReadyStateDescription(ws?.readyState));
      console.error('  - 连接 URL:', wsUrl);
      console.error('  - 可能原因:');
      console.error('    1. Vite 开发服务器未重启 (vite.config.ts 中 ws: true 未生效)');
      console.error('    2. 后端服务未运行 (端口 8000)');
      console.error('    3. 防火墙或网络问题');
      console.error('');
      console.error('💡 解决方案:');
      console.error('   请在终端执行: cd frontend && ./restart-dev-server.sh');
      this.onErrorCallback?.(error);
    };

    ws.onclose = (event) => {
      console.log(`⚠️  [WebSocket] Worker ${this.workerId} 日志流连接关闭:`);
      console.log(`  - 关闭代码: ${event.code}`);
      console.log(`  - 关闭原因: ${event.reason || '(无)'}`);
      console.log(`  - 是否干净关闭: ${event.wasClean}`);
      this.onCloseCallback?.();

      // 自动重连
      if (this.reconnectAttempts < this.maxReconnectAttempts) {
        this.reconnectAttempts++;
        setTimeout(() => {
          console.log(`🔄 [WebSocket] 尝试重新连接... (${this.reconnectAttempts}/${this.maxReconnectAttempts})`);
          this.connect();
        }, this.reconnectDelay);
      } else {
        console.error(`❌ [WebSocket] 达到最大重连次数 (${this.maxReconnectAttempts}), 停止重连`);
      }
    };
  }

  /**
   * 断开 WebSocket 连接
   */
  disconnect(): void {
    if (this.websocket) {
      this.websocket.close();
      this.websocket = null;
    }
  }

  /**
   * 获取 WebSocket 就绪状态的描述
   */
  private _getReadyStateDescription(state: number | undefined): string {
    if (state === undefined) return 'undefined (WebSocket 未创建)';
    const states: Record<number, string> = {
      0: 'CONNECTING - 连接中',
      1: 'OPEN - 已连接',
      2: 'CLOSING - 关闭中',
      3: 'CLOSED - 已关闭',
    };
    return `${states[state] || '未知状态'} (${state})`;
  }

  /**
   * 设置消息接收回调
   */
  onMessage(callback: (log: WorkerLog) => void): void {
    this.onMessageCallback = callback;
  }

  /**
   * 设置错误回调
   */
  onError(callback: (error: Event) => void): void {
    this.onErrorCallback = callback;
  }

  /**
   * 设置连接关闭回调
   */
  onClose(callback: () => void): void {
    this.onCloseCallback = callback;
  }

  /**
   * 检查连接状态
   */
  isConnected(): boolean {
    return this.websocket?.readyState === WebSocket.OPEN;
  }
}

// ============================================
// Strategy Management API
// ============================================

/**
 * 获取策略参数
 * @param workerId Worker ID
 */
export const getStrategyParameters = (workerId: number): Promise<StrategyParameter[]> => {
  return apiRequest.get(`/workers/${workerId}/strategy/parameters`);
};

/**
 * 更新策略参数
 * @param workerId Worker ID
 * @param data 参数更新数据
 */
export const updateStrategyParameters = (
  workerId: number,
  data: UpdateStrategyParametersRequest
): Promise<void> => {
  return apiRequest.put(`/workers/${workerId}/strategy/parameters`, data);
};

/**
 * 获取按完整 instrument_id 的策略参数覆盖（config.strategy_params_by_instrument）。
 */
export const getWorkerParamOverrides = (workerId: number): Promise<Record<string, Record<string, unknown>>> => {
  return apiRequest.get(`/workers/${workerId}/strategy/param-overrides`);
};

/**
 * 更新按标的策略参数覆盖（整体替换）
 */
export const updateWorkerParamOverrides = (
  workerId: number,
  overrides: Record<string, Record<string, unknown>>,
): Promise<void> => {
  return apiRequest.put(`/workers/${workerId}/strategy/param-overrides`, { overrides });
};

/**
 * 获取 Worker 人工风控配置（未配置时后端返回 null）
 * @param workerId Worker ID
 */
export const getRiskControl = (workerId: number): Promise<RiskControlOut | null> => {
  return apiRequest.get(`/workers/${workerId}/risk-control`);
};

/**
 * 保存 Worker 人工风控配置（未填字段必须显式传 null）；worker 运行中会即时热更
 * @param workerId Worker ID
 * @param data 风控配置
 */
export const upsertRiskControl = (
  workerId: number,
  data: RiskControlUpsert
): Promise<RiskControlOut> => {
  return apiRequest.put(`/workers/${workerId}/risk-control`, data);
};

/**
 * 删除 Worker 人工风控配置（恢复继承策略参数）
 * @param workerId Worker ID
 */
export const deleteRiskControl = (workerId: number): Promise<RiskControlOut | null> => {
  return apiRequest.delete(`/workers/${workerId}/risk-control`);
};

/** 风控状态快照（GET /workers/{id}/risk-status，spec 2026-11-16） */
export interface RiskStatusOut {
  configured: boolean;
  source: 'manual' | 'params' | 'none';
  enabled: boolean;
  /** 展示限额（manual=归一化金额键；params=策略参数原样键；未配置=null） */
  config: Record<string, number> | null;
  daily_pnl: number | null;
  daily_loss_limit: number | null;
  /** 当日亏损/额度，可 >1；字段缺失时 null */
  loss_usage: number | null;
  circuit_breaker_tripped: boolean;
  tripped_source: 'derived' | 'engine';
}

/**
 * 查询 Worker 风控运行时状态快照
 * @param workerId Worker ID
 */
export const getRiskStatus = (workerId: number): Promise<RiskStatusOut> => {
  return apiRequest.get(`/workers/${workerId}/risk-status`);
};

/**
 * 获取持仓信息
 * @param workerId Worker ID
 * @param params 筛选参数：status/symbol/side
 */
export const getPositions = (
  workerId: number,
  params?: { status?: string; instrument_id?: string; side?: string }
): Promise<PositionInfo[]> => {
  return apiRequest.get(`/workers/${workerId}/strategy/positions`, params);
};

/**
 * 获取订单信息
 * @param workerId Worker ID
 * @param params 筛选参数：status/instrument_id/side/order_type/start_time/end_time + 分页。
 * @returns 分页对象（后端契约为 {items,total,page,page_size}，非数组）
 */
export const getOrders = (
  workerId: number,
  params?: {
    status?: string;
    instrument_id?: string;
    side?: string;
    order_type?: string;
    start_time?: string;
    end_time?: string;
    page?: number;
    page_size?: number;
    exclude_open?: boolean;
  }
): Promise<{ items: OrderInfo[]; total: number; page: number; page_size: number }> => {
  return apiRequest.get(`/workers/${workerId}/strategy/orders`, params);
};

// ============================================
// Log Statistics API (内存日志)
// ============================================

/**
 * 从 LogRingBuffer 查询最近的内存日志
 */
export const fetchRecentLogs = (
  workerId: string | number,
  params?: {
    limit?: number;
    level?: string;
    keyword?: string;
  }
): Promise<{
    code: number;
    data: {
      worker_id: string;
      count: number;
      logs: Array<{
        timestamp: string;
        level: string;
        message: string;
        worker_id: string;
      }>;
      query_time: string;
    };
  }> => {
  return apiRequest.get(`/workers/${workerId}/logs/recent`, params);
};

/**
 * 获取全局日志统计
 */
export const fetchLogStats = (): Promise<{
  code: number;
  data: {
    current_size: number;
    max_size: number;
    utilization_percent: number;
    level_distribution: Record<string, number>;
  };
}> => {
  return apiRequest.get('/workers/logs/stats');
};

// ============================================
// Trading Statistics API
// ============================================

export const getTradingSummary = (workerId: number): Promise<ApiResponse<TradingSummary>> => {
  return apiRequest.get(`/workers/${workerId}/stats/trading-summary`);
};

export const getPositionSummary = (workerId: number): Promise<ApiResponse<PositionSummary>> => {
  return apiRequest.get(`/workers/${workerId}/stats/position-summary`);
};

export const getPnLDistribution = (workerId: number): Promise<ApiResponse<PnLDistribution>> => {
  return apiRequest.get(`/workers/${workerId}/stats/pnl-distribution`);
};

export const getTradeHistoryChart = (workerId: number, days?: number): Promise<ApiResponse<TradeHistoryChart>> => {
  return apiRequest.get(`/workers/${workerId}/stats/trade-history-chart`, { days: days || 30 });
};

// ============================================
// Worker Overview API (聚合总览)
// ============================================

export interface OverviewApiData {
  metrics: OverviewMetrics;
  cumulative_pnl_series: TradeHistoryChart;
  pnl_distribution: PnLDistribution;
  window: OverviewWindow;
}

/**
 * 获取 Worker 总览数据（一次拉取聚合 KPI、累计收益曲线、盈亏分布）
 * @param workerId Worker ID
 * @param window 时间窗口 24h/7d/30d/90d/all
 */
export const getOverview = (
  workerId: number,
  window: OverviewWindow = '30d'
): Promise<OverviewApiData> => {
  // apiRequest.get 的第二参本身就是 axios params（index.ts:450-451）：
  // 此处历史写法包了两层 { params: { window } }，window 从未到达后端，
  // 任何窗口都返回默认 30d（WorkerOverviewTab 的窗口切换同样踩坑）。
  return apiRequest.get(`/workers/${workerId}/stats/overview`, { window });
};

/**
 * 获取 Worker 交易汇总（支持时间窗口过滤）
 * @param workerId Worker ID
 * @param params 筛选参数：window
 */
export const getTradingSummaryFiltered = (
  workerId: number,
  params?: { window?: OverviewWindow }
): Promise<TradingSummary> => {
  return apiRequest.get(`/workers/${workerId}/stats/trading-summary`, params);
};

// ============================================
// Worker Share API（分享系统）
// ============================================

/**
 * 重新上传分享到 quantcell.top（不重新生成 token）
 * 用于首次上传失败后的重试
 * @param workerId Worker ID
 * @param shareId Share Token ID
 */
export function retryShareRemoteUpload(
  workerId: number,
  shareId: number
): Promise<{ id: number; short_url: string | null; remote_status: string }> {
  return apiRequest.post(`/workers/${workerId}/share/${shareId}/retry-remote`);
}

/**
 * 创建一个分享 token
 * @param workerId Worker ID
 * @param payload 分享配置：expires_in_seconds / one_time / max_views
 */
export const createShareToken = (
  workerId: number,
  payload?: {
    expires_in_seconds?: number;
    one_time?: boolean;
    max_views?: number;
  }
): Promise<ShareTokenResponse> => {
  return apiRequest.post(`/workers/${workerId}/share`, payload || {});
};

/**
 * 列出该 worker 的所有分享 token（不含明文）
 * @param workerId Worker ID
 */
export const listShareTokens = (
  workerId: number
): Promise<ShareTokenListItem[]> => {
  return apiRequest.get(`/workers/${workerId}/share`);
};

/**
 * 撤销一个分享 token
 * @param workerId Worker ID
 * @param shareId Share Token ID
 */
export const revokeShareToken = (
  workerId: number,
  shareId: number
): Promise<{ id: number; revoked: boolean; revoked_at: string | null }> => {
  return apiRequest.delete(`/workers/${workerId}/share/${shareId}`);
};

/**
 * 物理删除一个分享 token（与撤销不同：记录会从数据库彻底移除）
 * @param workerId Worker ID
 * @param shareId Share Token ID
 */
export const deleteShareToken = (
  workerId: number,
  shareId: number
): Promise<{ id: number; deleted: boolean; remote_revoked: boolean }> => {
  return apiRequest.post(`/workers/${workerId}/share/${shareId}/delete`);
};

// ============================================
// Worker API 导出
// ============================================

export const workerApi = {
  // CRUD
  getWorkers,
  getWorker,
  createWorker,
  updateWorker,
  updateWorkerConfig,
  deleteWorker,
  cloneWorker,
  batchOperation,

  // Lifecycle
  startWorker,
  stopWorker,
  restartWorker,
  archiveWorkerJournal,
  getWorkerStatus,
  healthCheck,

  // Monitoring
  getWorkerMetrics,
  getMetricsHistory,
  getWorkerLogs,
  clearWorkerLogs,
  getRustLogLevel,
  setRustLogLevel,
  getWorkerTrades,

  // Strategy
  getStrategyParameters,
  updateStrategyParameters,
  getRiskControl,
  upsertRiskControl,
  deleteRiskControl,
  getRiskStatus,
  getPositions,
  getOrders,

  // WebSocket / SSE
  WorkerLogStream,
  WorkerLogStreamSSE,

  // Log Statistics
  fetchRecentLogs,
  fetchLogStats,

  // Trading Statistics
  getTradingSummary,
  getPositionSummary,
  getPnLDistribution,
  getTradeHistoryChart,

  // Overview
  getOverview,
  getTradingSummaryFiltered,

  // Share（分享系统）
  createShareToken,
  listShareTokens,
  revokeShareToken,
  deleteShareToken,
  retryShareRemoteUpload,
};

export default workerApi;
