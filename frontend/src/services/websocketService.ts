/**
 * WebSocket客户端服务
 * 实现WebSocket连接管理、消息处理、自动重连等功能
 */

// wire 事件 schema 迁移（P2-10）实现在 wireEventMigration.ts（无浏览器 API 依赖，可单测）
import { migrate_event } from './wireEventMigration';
// WS 握手无法自定义请求头，认证 token 走 ?token= query（后端 ws 路由 query token 校验）
import { getAccessToken } from '../utils/tokenManager';

export { KNOWN_EVENT_SCHEMA_VERSION, migrate_event } from './wireEventMigration';

// WebSocket消息类型定义
export interface WebSocketMessage {
  type: string;
  id: string;
  timestamp: number;
  data?: unknown;
  error?: {
    code: string;
    message: string;
    details?: unknown;
  };
  topic?: string;
  messages?: WebSocketMessage[];
  /** wire 事件 schema 版本（P2-10）：缺失视为 v0，与后端 worker/events.py 对齐 */
  schema_version?: number;
}

// WebSocket客户端配置
export interface WebSocketConfig {
  /** 连接地址；可为函数（每次重连时求值，用于携带可能续期的 token） */
  url: string | (() => string);
  clientId?: string;
  topics?: string[];
  reconnectInterval?: number;
  maxReconnectAttempts?: number;
  pingInterval?: number;
}

// WebSocket事件监听器类型
type WebSocketEventListener = (data: unknown) => void;

export class WebSocketService {
  private socket: WebSocket | null = null;
  private config: WebSocketConfig;
  private reconnectAttempts: number = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setTimeout> | null = null;
  private healthCheckTimer: ReturnType<typeof setTimeout> | null = null;
  private messageListeners: Map<string, Set<WebSocketEventListener>> = new Map();
  private connectionListeners: Set<(connected: boolean) => void> = new Set();
  private messageQueue: WebSocketMessage[] = [];
  // 动态订阅单一事实源：断线重连后服务端连接级订阅账本为空（websocket/manager.py
  // disconnect 清空），仅靠队列重放会漏 depth/trades 等动态主题（chart 页右栏瞎掉），
  // onopen 时按此集合重放订阅；不应在 disconnect() 清空——健康检查的重连路径复用 disconnect
  private activeTopics: Set<string> = new Set();
  private isConnected: boolean = false;
  private clientId: string;
  private lastPongTime: number = 0;
  private healthCheckInterval: number = 15000; // 15秒健康检查
  private pongTimeout: number = 60000; // 60秒pong超时（应该是ping间隔的2倍以上）

  /**
   * 获取连接状态
   */
  get connected(): boolean {
    return this.isConnected;
  }

  constructor(config: WebSocketConfig) {
    this.config = {
      url: config.url,
      clientId: config.clientId || `client_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`,
      topics: config.topics || [],
      reconnectInterval: config.reconnectInterval || 3000,
      maxReconnectAttempts: config.maxReconnectAttempts || 5,
      pingInterval: config.pingInterval || 30000,
    };
    this.clientId = this.config.clientId!;
  }

  /**
   * 连接WebSocket服务器
   */
  connect(): void {
    if (this.socket && (this.socket.readyState === WebSocket.OPEN || this.socket.readyState === WebSocket.CONNECTING)) {
      console.log('[WebSocket] 连接已存在，跳过');
      return;
    }

    try {
      let wsUrl = typeof this.config.url === 'function' ? this.config.url() : this.config.url;
      console.log('[WebSocket] 基础URL:', wsUrl);
      
      if (wsUrl.includes('?')) {
        wsUrl += `&client_id=${this.clientId}`;
      } else {
        wsUrl += `?client_id=${this.clientId}`;
      }

      if (this.config.topics && this.config.topics.length > 0) {
        wsUrl += `&topics=${this.config.topics.join(',')}`;
      }

      // console.log('[WebSocket] 正在连接到:', wsUrl);
      // console.log('[WebSocket] 配置主题:', this.config.topics);
      this.socket = new WebSocket(wsUrl);

      this.socket.onopen = () => {
        console.log('[WebSocket] 连接已建立');
        this.isConnected = true;
        this.reconnectAttempts = 0;
        this.notifyConnectionListeners(true);
        this.startPing();
        this.flushMessageQueue();
        
        // 连接建立后自动订阅默认主题
        if (this.config.topics && this.config.topics.length > 0) {
          console.log('[WebSocket] 自动订阅默认主题:', this.config.topics);
          this.subscribe(this.config.topics);
        }
        // 重放断线前仍生效的动态订阅（depth/trades 等）：必须排在队列重放之后，
        // 兜住队列重放遗漏/时序错开的场景；服务端按 topic 幂等去重，重复订阅无害
        if (this.activeTopics.size > 0) {
          console.log('[WebSocket] 重放动态订阅:', [...this.activeTopics]);
          this.send({
            type: 'subscribe',
            data: { topics: [...this.activeTopics] },
          });
        }
      };

      this.socket.onmessage = (event) => {
        try {
          const rawData = event.data;
          // console.log('[WebSocket] 收到原始数据:', rawData);
          // wire 事件按 schema_version 迁移（P2-10）：高于已知版本的事件当前
          // 前端无法理解，直接丢弃等升级；v0（缺失）/v1 事件透传给分发逻辑
          const migrated = migrate_event(JSON.parse(rawData));
          if (migrated === null) return;
          const message = migrated as unknown as WebSocketMessage;

          if (message.type === 'kline') {
            // data 已收窄为 unknown，编译期无法直接访问字段，此处仅用于日志输出
            const klineData = message.data as { symbol?: string; interval?: string; close?: number } | undefined;
            console.debug(`[WebSocket] 收到K线消息: ${klineData?.symbol}@${klineData?.interval}, close=${klineData?.close}`);
          } else if (message.type === 'batch') {
            console.debug(`[WebSocket] 收到批量消息，数量: ${message.messages?.length || 0}`);
          } else {
            console.debug('[WebSocket] 收到消息:', message.type, message);
          }

          this.handleMessage(message);
        } catch (error) {
          console.error('解析WebSocket消息失败:', error);
        }
      };

      this.socket.onclose = (event) => {
        // 避免重复处理关闭事件
        if (!this.isConnected && !this.socket) {
          return;
        }
        console.log(`[WebSocket] 连接已关闭: code=${event.code}, reason=${event.reason || '无'}, wasClean=${event.wasClean}`);
        this.isConnected = false;
        this.socket = null; // 清除socket引用
        this.notifyConnectionListeners(false);
        this.stopPing();
        // 4401 = 认证失败：token 无效时反复握手没有意义，停止自动重连；
        // 用户重新登录后由页面显式调用 connect() 恢复（函数式 url 会取新 token）
        if (event.code === 4401) {
          console.warn('[WebSocket] 认证失败 (4401)，停止自动重连');
          return;
        }
        this.attemptReconnect();
      };

      this.socket.onerror = (error) => {
        console.error('[WebSocket] 错误:', error);
        // 注意：onerror 后通常会触发 onclose，所以这里不直接重连
        // 只在特定情况下（如连接从未成功建立）才触发重连
        if (this.socket?.readyState === WebSocket.CLOSED && !this.isConnected) {
          console.log('[WebSocket] 连接错误且从未成功建立，准备重连...');
          this.attemptReconnect();
        }
      };
    } catch (error) {
      console.error('WebSocket连接失败:', error);
      this.attemptReconnect();
    }
  }

  /**
   * 断开WebSocket连接
   */
  disconnect(): void {
    if (this.socket) {
      this.socket.close();
      this.socket = null;
    }
    this.stopPing();
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.isConnected = false;
    this.notifyConnectionListeners(false);
  }

  /**
   * 发送消息
   */
  send(message: Partial<WebSocketMessage>): string {
    const fullMessage: WebSocketMessage = {
      type: message.type || 'message',
      id: message.id || `msg_${this.clientId}_${Date.now()}`,
      timestamp: message.timestamp || Date.now(),
      data: message.data,
      topic: message.topic,
    };

    if (this.isConnected && this.socket) {
      try {
        // console.log('[WebSocket] 发送消息:', fullMessage.type, fullMessage);
        this.socket.send(JSON.stringify(fullMessage));
      } catch (error) {
        console.error('[WebSocket] 发送消息失败:', error);
        this.messageQueue.push(fullMessage);
      }
    } else {
      console.log('[WebSocket] 连接未建立，消息加入队列:', fullMessage.type);
      this.messageQueue.push(fullMessage);
      this.connect();
    }

    return fullMessage.id;
  }

  /**
   * 订阅主题
   */
  subscribe(topics: string | string[]): void {
    const topicList = Array.isArray(topics) ? topics : [topics];
    // console.log('[WebSocket] 订阅主题:', topicList);
    topicList.forEach((t) => this.activeTopics.add(t));
    this.send({
      type: 'subscribe',
      data: {
        topics: topicList,
      },
    });
  }

  /**
   * 取消订阅主题
   */
  unsubscribe(topics: string | string[]): void {
    const topicList = Array.isArray(topics) ? topics : [topics];
    topicList.forEach((t) => this.activeTopics.delete(t));
    this.send({
      type: 'unsubscribe',
      data: {
        topics: topicList,
      },
    });
  }

  /**
   * 注册消息监听器
   */
  on(event: string, listener: WebSocketEventListener): void {
    if (!this.messageListeners.has(event)) {
      this.messageListeners.set(event, new Set());
    }
    this.messageListeners.get(event)!.add(listener);
  }

  /**
   * 移除消息监听器
   */
  off(event: string, listener: WebSocketEventListener): void {
    if (this.messageListeners.has(event)) {
      this.messageListeners.get(event)!.delete(listener);
    }
  }

  /**
   * 注册连接状态监听器
   */
  onConnectionChange(listener: (connected: boolean) => void): void {
    this.connectionListeners.add(listener);
  }

  /**
   * 移除连接状态监听器
   */
  offConnectionChange(listener: (connected: boolean) => void): void {
    this.connectionListeners.delete(listener);
  }

  /**
   * 获取连接状态
   */
  getConnected(): boolean {
    return this.isConnected;
  }

  /**
   * 获取客户端ID
   */
  getClientId(): string {
    return this.clientId;
  }

  /**
   * 尝试重连
   * 无限重连，没有最大尝试次数限制
   */
  private attemptReconnect(): void {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
    }

    this.reconnectAttempts++;
    
    // 计算重连间隔，随着重连次数增加而增加，但不超过30秒
    const baseInterval = this.config.reconnectInterval || 3000;
    const maxInterval = 30000;
    const reconnectInterval = Math.min(baseInterval * Math.pow(1.5, Math.min(this.reconnectAttempts - 1, 10)), maxInterval);
    
    console.log(`[WebSocket] 尝试重连 (${this.reconnectAttempts})，间隔: ${Math.round(reconnectInterval)}ms...`);
    
    this.reconnectTimer = setTimeout(() => {
      this.connect();
    }, reconnectInterval);
  }

  /**
   * 开始心跳检测
   */
  private startPing(): void {
    this.stopPing();
    this.lastPongTime = Date.now();
    this.startHealthCheck();
    this.pingTimer = setInterval(() => {
      if (this.isConnected && this.socket) {
        this.send({ type: 'ping' });
      }
    }, this.config.pingInterval!);
  }

  /**
   * 停止心跳检测
   */
  private stopPing(): void {
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
    this.stopHealthCheck();
  }

  /**
   * 开始健康检查
   * 定期检查连接是否存活，如果超过pongTimeout没有收到pong响应，认为连接已断开
   */
  private startHealthCheck(): void {
    this.stopHealthCheck();
    this.healthCheckTimer = setInterval(() => {
      if (this.isConnected) {
        const timeSinceLastPong = Date.now() - this.lastPongTime;
        // 如果超过pongTimeout没有收到pong响应，认为连接已断开
        if (timeSinceLastPong > this.pongTimeout) {
          console.warn(`[WebSocket] 健康检查失败，${timeSinceLastPong}ms未收到pong响应，准备重连...`);
          this.disconnect();
          this.attemptReconnect();
        }
      }
    }, this.healthCheckInterval);
  }

  /**
   * 停止健康检查
   */
  private stopHealthCheck(): void {
    if (this.healthCheckTimer) {
      clearInterval(this.healthCheckTimer);
      this.healthCheckTimer = null;
    }
  }

  /**
   * 处理接收到的消息
   */
  private handleMessage(message: WebSocketMessage): void {
    if (message.type === 'pong') {
      this.lastPongTime = Date.now();
      return;
    }

    if (message.type === 'error') {
      console.error('WebSocket错误:', message.error);
      this.notifyListeners('error', message.error);
      return;
    }

    if (message.type === 'batch') {
      let messages: WebSocketMessage[] = [];
      const batchData = message.data as { messages?: WebSocketMessage[] } | undefined;

      if (Array.isArray(message.messages)) {
        messages = message.messages;
      } else if (batchData && Array.isArray(batchData.messages)) {
        messages = batchData.messages;
      }
      
      if (messages.length > 0) {
        console.log('处理批量消息，数量:', messages.length);
        messages.forEach((msg: WebSocketMessage) => {
          this.handleMessage(msg);
        });
      }
      return;
    }

    if (message.type === 'kline') {
      // console.log('[WebSocket] 收到K线数据:', message.data);
      this.notifyListeners('kline', message.data);
      this.notifyListeners('kline:update', message.data);
      return;
    }

    if (message.type === 'task:progress') {
      // console.log('[WebSocket] 收到任务进度消息:', message);
      this.notifyListeners('task:progress', message.data);
      return;
    }

    if (message.type === 'task:status') {
      // console.log('[WebSocket] 收到任务状态消息:', message);
      this.notifyListeners('task:status', message.data);
      return;
    }

    // console.log('收到其他消息:', message.type, message.data);
    this.notifyListeners(message.type, message.data);
  }

  /**
   * 通知监听器
   */
  private notifyListeners(event: string, data: unknown): void {
    const listeners = this.messageListeners.get(event);

    if (listeners && listeners.size > 0) {
      if (event !== 'kline') {
        console.log(`[WebSocket] 分发消息: event=${event}, listeners=${listeners.size}`);
      }
      listeners.forEach((listener) => {
        try {
          listener(data);
        } catch (error) {
          console.error(`监听器处理错误 (${event}):`, error);
        }
      });
    }
  }

  /**
   * 通知连接状态监听器
   */
  private notifyConnectionListeners(connected: boolean): void {
    this.connectionListeners.forEach(listener => {
      try {
        listener(connected);
      } catch (error) {
        console.error('连接状态监听器处理错误:', error);
      }
    });
  }

  /**
   * 发送队列中的消息
   */
  private flushMessageQueue(): void {
    while (this.messageQueue.length > 0 && this.isConnected && this.socket) {
      const message = this.messageQueue.shift();
      if (message) {
        try {
          this.socket.send(JSON.stringify(message));
        } catch (error) {
          console.error('发送队列消息失败:', error);
          this.messageQueue.unshift(message);
          break;
        }
      }
    }
  }
}

// 创建默认的WebSocket服务实例
// 使用相对路径，让 Vite 代理处理 WebSocket 连接
const defaultConfig: WebSocketConfig = {
  // 函数式 url：每次（重）连时取最新 token 以 ?token= 握手（与 researchWs 同惯例，
  // token 续期后无需刷新页面即可恢复连接；认证关闭时后端豁免，无 token 也放行）
  url: () => {
    const token = getAccessToken();
    return `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}/ws${
      token ? `?token=${encodeURIComponent(token)}` : ''
    }`;
  },
  // notification.* 为站内通知实时推送主题（后端 common/notifications/channels.py 按类别广播，
  // 未订阅收不到——broadcast 带 topic 过滤）
  topics: [
    'task:progress',
    'task:status',
    'system:info',
    'system:status',
    'kline',
    'notification.system',
    'notification.alert',
    'notification.task',
    'notification.trade',
    'notification.security',
  ],
};

export const wsService = new WebSocketService(defaultConfig);

export default wsService;
