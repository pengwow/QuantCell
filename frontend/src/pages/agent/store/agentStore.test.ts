// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import i18n from '../../../i18n/config';
import { saveToken } from '../../../utils/tokenManager';
import { useAgentStore } from './agentStore';
import type { Message, Session } from './agentStore';

// 401 统一收口在 api/index：mock 掉，避免 jsdom 真的跳转 /login
vi.mock('../../../api/index', () => ({
  ApiError: class ApiError extends Error {
    code: number;
    constructor(code: number, message: string) {
      super(message);
      this.code = code;
      this.name = 'ApiError';
    }
  },
  handleUnauthorized: vi.fn(),
}));

// 审批 REST 不在本用例范围（会连带拉入 axios 实例）
vi.mock('../../../api/agentApi', () => ({ resolveApproval: vi.fn() }));

import { handleUnauthorized } from '../../../api/index';

const jsonResponse = (body: unknown, status = 200): Response =>
  ({ ok: status >= 200 && status < 300, status, json: async () => body }) as unknown as Response;

const fetchMock = vi.fn();
const handleUnauthorizedMock = vi.mocked(handleUnauthorized);

const SESSION_A: Session = { id: 's1', name: '会话一', createdAt: '2026-01-01', updatedAt: '2026-01-02' };
const SESSION_B: Session = { id: 's2', name: '会话二', createdAt: '2026-01-03', updatedAt: '2026-01-04' };
const SEED_MESSAGE: Message = { id: 'm1', role: 'user', content: 'hi', timestamp: '' };

/** 取某端点的调用（按 URL + method 精确匹配） */
const callsOf = (path: string, method = 'GET') =>
  fetchMock.mock.calls.filter(
    ([url, init]) =>
      String(url) === `/api/v1${path}` &&
      ((init as RequestInit | undefined)?.method ?? 'GET') === method,
  );

const headersOf = (path: string, method = 'GET') =>
  ((callsOf(path, method)[0][1] as RequestInit).headers ?? {}) as Record<string, string>;

beforeEach(() => {
  useAgentStore.setState({
    messages: [],
    sessions: [],
    currentSessionId: 'default',
    tools: [],
    loading: false,
    streaming: false,
    error: null,
  });
  localStorage.clear();
  saveToken({ access_token: 'test-token', refresh_token: 'refresh', token_type: 'bearer' });
  fetchMock.mockReset();
  handleUnauthorizedMock.mockReset();
  vi.stubGlobal('fetch', fetchMock);
  // 失败路径会 console.error，测试里静音
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('agentFetch 统一请求封装', () => {
  it('六个端点全部补 Authorization: Bearer 与 Content-Type', async () => {
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const u = String(url);
      if (u.endsWith('/agent/tools')) return jsonResponse([]);
      if (u.endsWith('/agent/sessions') && (init?.method ?? 'GET') === 'POST') {
        return jsonResponse({ success: true, session: { id: 's1', name: 'n', created_at: 't' } });
      }
      if (u.endsWith('/agent/sessions')) return jsonResponse({ success: true, sessions: [] });
      if (u.endsWith('/history')) return jsonResponse({ success: true, history: [] });
      return jsonResponse({ success: true });
    });

    await useAgentStore.getState().fetchSessions();
    await useAgentStore.getState().createSession();
    await useAgentStore.getState().clearSession('s1');
    await useAgentStore.getState().fetchTools();
    await useAgentStore.getState().fetchHistory('s1');
    await useAgentStore.getState().deleteSession('s1');

    const endpoints: Array<[string, string]> = [
      ['/agent/sessions', 'GET'],
      ['/agent/sessions', 'POST'],
      ['/agent/sessions/s1/clear', 'POST'],
      ['/agent/sessions/s1/history', 'GET'],
      ['/agent/sessions/s1', 'DELETE'],
      ['/agent/tools', 'GET'],
    ];
    for (const [path, method] of endpoints) {
      const calls = callsOf(path, method);
      expect(calls.length, `${method} ${path} 未发出`).toBeGreaterThan(0);
      const headers = headersOf(path, method);
      expect(headers.Authorization, `${method} ${path} 缺 Bearer`).toBe('Bearer test-token');
      expect(headers['Content-Type'], `${method} ${path} 缺 Content-Type`).toBe('application/json');
    }
  });

  it('401 交给 handleUnauthorized，不产生假会话也不写 localStorage', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'Not authenticated' }, 401));

    expect(await useAgentStore.getState().createSession()).toBe(false);
    expect(handleUnauthorizedMock).toHaveBeenCalledTimes(1);
    expect(useAgentStore.getState().sessions).toEqual([]);
    expect(useAgentStore.getState().currentSessionId).toBe('default');
    expect(localStorage.getItem('ai-agent-sessions')).toBeNull();
  });

  it('fetchTools 对非数组响应（如 {detail}）兜底为空列表', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'Not authenticated' }));

    await useAgentStore.getState().fetchTools();
    expect(useAgentStore.getState().tools).toEqual([]);
  });

  it('fetchHistory 对非数组 history 不渲染', async () => {
    useAgentStore.setState({ messages: [SEED_MESSAGE] });
    fetchMock.mockResolvedValue(jsonResponse({ success: true, history: { detail: 'x' } }));

    await useAgentStore.getState().fetchHistory('s1');
    expect(useAgentStore.getState().messages).toEqual([SEED_MESSAGE]);
  });
});

describe.each([401, 500])('%i 失败时不改本地状态', (status) => {
  beforeEach(() => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'boom' }, status));
    useAgentStore.setState({
      sessions: [SESSION_A, SESSION_B],
      currentSessionId: SESSION_A.id,
      messages: [SEED_MESSAGE],
    });
  });

  it('createSession 返回 false 且不追加会话', async () => {
    expect(await useAgentStore.getState().createSession()).toBe(false);
    expect(useAgentStore.getState().sessions).toEqual([SESSION_A, SESSION_B]);
    expect(useAgentStore.getState().currentSessionId).toBe(SESSION_A.id);
  });

  it('clearSession 返回 false 且不清空消息', async () => {
    expect(await useAgentStore.getState().clearSession(SESSION_A.id)).toBe(false);
    expect(useAgentStore.getState().messages).toEqual([SEED_MESSAGE]);
  });

  it('fetchHistory 不覆盖当前消息', async () => {
    await useAgentStore.getState().fetchHistory(SESSION_A.id);
    expect(useAgentStore.getState().messages).toEqual([SEED_MESSAGE]);
  });

  it('deleteSession 返回 false 且不移除会话', async () => {
    expect(await useAgentStore.getState().deleteSession(SESSION_A.id)).toBe(false);
    expect(useAgentStore.getState().sessions).toEqual([SESSION_A, SESSION_B]);
    expect(useAgentStore.getState().currentSessionId).toBe(SESSION_A.id);
  });
});

describe('成功路径映射', () => {
  it('fetchSessions 按后端 key 映射，default 会话给可读名', async () => {
    // 预置消息，避免 fetchSessions 顺带拉历史
    useAgentStore.setState({ messages: [SEED_MESSAGE] });
    fetchMock.mockResolvedValue(
      jsonResponse({
        success: true,
        sessions: [
          { key: 'default', name: 'default', created_at: '2026-01-01', updated_at: '2026-01-02' },
          { key: 's2', name: '会话二', created_at: '2026-01-03' },
        ],
      }),
    );

    await useAgentStore.getState().fetchSessions();
    expect(useAgentStore.getState().sessions).toEqual([
      {
        id: 'default',
        name: i18n.t('agent_default_session'),
        createdAt: '2026-01-01',
        updatedAt: '2026-01-02',
      },
      { id: 's2', name: '会话二', createdAt: '2026-01-03', updatedAt: '2026-01-03' },
    ]);
  });

  it('createSession 返回 true，追加会话并切到新会话', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        success: true,
        session: { id: 'new-1', name: '会话 1', created_at: '2026-02-01', updated_at: '2026-02-02' },
      }),
    );

    expect(await useAgentStore.getState().createSession()).toBe(true);
    expect(useAgentStore.getState().currentSessionId).toBe('new-1');
    expect(useAgentStore.getState().sessions).toEqual([
      { id: 'new-1', name: '会话 1', createdAt: '2026-02-01', updatedAt: '2026-02-02' },
    ]);
  });

  it('fetchTools 成功时落数组', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse([{ name: 'get_klines', description: 'K线查询' }]),
    );

    await useAgentStore.getState().fetchTools();
    expect(useAgentStore.getState().tools).toEqual([{ name: 'get_klines', description: 'K线查询' }]);
  });

  it('fetchHistory 成功时映射消息并过滤 system/tool/空助手', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        success: true,
        history: [
          { role: 'system', content: 'sys' },
          { role: 'user', content: 'hi' },
          { role: 'tool', content: 'tool-output' },
          { role: 'assistant', content: '' },
          { role: 'assistant', content: 'hello' },
        ],
      }),
    );

    await useAgentStore.getState().fetchHistory('s1');
    const messages = useAgentStore.getState().messages;
    expect(messages.map((m) => [m.role, m.content])).toEqual([
      ['user', 'hi'],
      ['assistant', 'hello'],
    ]);
    expect(messages[0].id).toBe('history-s1-0');
  });

  it('clearSession 返回 true 并清空当前会话消息', async () => {
    useAgentStore.setState({
      sessions: [SESSION_A],
      currentSessionId: SESSION_A.id,
      messages: [SEED_MESSAGE],
    });
    fetchMock.mockResolvedValue(jsonResponse({ success: true }));

    expect(await useAgentStore.getState().clearSession(SESSION_A.id)).toBe(true);
    expect(useAgentStore.getState().messages).toEqual([]);
  });

  it('deleteSession 返回 true，移除会话并切到首个可用会话', async () => {
    useAgentStore.setState({
      sessions: [SESSION_A, SESSION_B],
      currentSessionId: SESSION_A.id,
      messages: [SEED_MESSAGE],
    });
    fetchMock.mockResolvedValue(jsonResponse({ success: true }));

    expect(await useAgentStore.getState().deleteSession(SESSION_A.id)).toBe(true);
    expect(useAgentStore.getState().sessions).toEqual([SESSION_B]);
    expect(useAgentStore.getState().currentSessionId).toBe(SESSION_B.id);
    expect(useAgentStore.getState().messages).toEqual([]);
  });
});
