// @vitest-environment jsdom
/**
 * agentStore 的 REST 通道回归：会话 / 工具 / 历史 / 清空 / 删除六个端点
 * 必须带 JWT（Web/Docker 部署 auth_enabled=true 下否则 401），失败路径
 * 不得伪造本地会话或清空已有消息。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useAgentStore } from './agentStore';
import type { Message } from './agentStore';
import { removeToken, saveToken } from '../../../utils/tokenManager';

const { unauthorizedSpy } = vi.hoisted(() => ({ unauthorizedSpy: vi.fn() }));

// 只替换 401 收口，保留 ApiError / apiRequest 等真实导出（agentApi 依赖它们）
vi.mock('../../../api/index', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api/index')>();
  return {
    ...actual,
    handleUnauthorized: () => unauthorizedSpy(),
  };
});

const fetchMock = vi.fn();

const jsonResponse = (body: unknown, status = 200) =>
  ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  }) as unknown as Response;

const authHeaderOf = (call: unknown[]) => {
  const init = call[1] as RequestInit | undefined;
  return new Headers(init?.headers).get('Authorization');
};

const sampleMessage: Message = {
  id: 'm1',
  role: 'user',
  content: '你好',
  timestamp: '2026-12-16T00:00:00.000Z',
};

beforeEach(() => {
  vi.stubGlobal('fetch', fetchMock);
  fetchMock.mockReset();
  unauthorizedSpy.mockReset();
  localStorage.clear();
  saveToken({ access_token: 'test-token', refresh_token: 'refresh', token_type: 'Bearer' });
  useAgentStore.setState({
    messages: [],
    sessions: [],
    currentSessionId: 'default',
    tools: [],
    loading: false,
    streaming: false,
    error: null,
  });
});

afterEach(() => {
  removeToken();
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe('agentStore REST 鉴权', () => {
  it('会话 / 工具 / 历史 / 创建 / 清空 / 删除六个请求都带 Bearer', async () => {
    fetchMock.mockImplementation((url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url);
      if (u.endsWith('/history')) return Promise.resolve(jsonResponse({ success: true, history: [] }));
      if (u.endsWith('/tools')) return Promise.resolve(jsonResponse([]));
      if (u.endsWith('/clear')) return Promise.resolve(jsonResponse({ success: true }));
      if (init?.method === 'POST') {
        return Promise.resolve(
          jsonResponse({
            success: true,
            session: { id: 's2', name: '新会话', created_at: '', updated_at: '' },
          }),
        );
      }
      if (init?.method === 'DELETE') return Promise.resolve(jsonResponse({ success: true }));
      return Promise.resolve(
        jsonResponse({
          success: true,
          sessions: [{ key: 's1', name: '会话一', created_at: '', updated_at: '' }],
        }),
      );
    });

    // fetchSessions 在 messages 为空时会顺带拉一次 history
    await useAgentStore.getState().fetchSessions();
    await useAgentStore.getState().fetchTools();
    await useAgentStore.getState().createSession();
    await useAgentStore.getState().clearSession('s1');
    await useAgentStore.getState().deleteSession('s2');

    expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(6);
    for (const call of fetchMock.mock.calls) {
      expect(authHeaderOf(call)).toBe('Bearer test-token');
    }
  });

  it('fetchSessions 401：触发统一 401 收口，且不伪造本地「默认会话」', async () => {
    fetchMock.mockImplementation(() =>
      Promise.resolve(jsonResponse({ detail: { reason: '未提供认证令牌' } }, 401)),
    );

    await useAgentStore.getState().fetchSessions();

    // fetchSessions 在消息为空时会顺带拉 history，两次 401 都要走统一收口
    expect(unauthorizedSpy).toHaveBeenCalled();
    expect(useAgentStore.getState().sessions).toEqual([]);
    // 旧实现会把默认会话写进 localStorage，刷新后变成服务端不存在的假会话
    expect(localStorage.getItem('ai-agent-sessions')).toBeNull();
  });

  it('fetchSessions 成功时按 key/name 映射会话', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        success: true,
        sessions: [
          { key: 's1', name: '会话一', created_at: '2026-01-01', updated_at: '2026-01-02' },
          { key: 'default', name: 'default', created_at: '', updated_at: '' },
        ],
      }),
    );

    await useAgentStore.getState().fetchSessions();

    const sessions = useAgentStore.getState().sessions;
    expect(sessions.map((s) => s.id)).toEqual(['s1', 'default']);
    expect(sessions[0]).toMatchObject({ name: '会话一', createdAt: '2026-01-01' });
    // name === key 的旧会话回落到可读名
    expect(sessions[1].name).not.toBe('default');
  });

  it('fetchTools 返回非数组时收敛为空列表，不把 {detail} 塞进 tools', async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: '服务器错误' }));

    await useAgentStore.getState().fetchTools();

    expect(useAgentStore.getState().tools).toEqual([]);
  });
});

describe('agentStore 失败路径', () => {
  it('createSession 失败返回 false，不改会话列表也不切当前会话', async () => {
    useAgentStore.setState({
      sessions: [{ id: 's1', name: '会话一', createdAt: '', updatedAt: '' }],
    });
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'boom' }, 500));

    const created = await useAgentStore.getState().createSession();

    expect(created).toBe(false);
    expect(useAgentStore.getState().sessions).toHaveLength(1);
    expect(useAgentStore.getState().currentSessionId).toBe('default');
  });

  it('createSession 成功返回 true 并切到新会话', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        success: true,
        session: { id: 's9', name: '会话 9', created_at: '2026-12-16', updated_at: '2026-12-16' },
      }),
    );

    const created = await useAgentStore.getState().createSession();

    expect(created).toBe(true);
    expect(useAgentStore.getState().currentSessionId).toBe('s9');
    expect(useAgentStore.getState().sessions.map((s) => s.id)).toContain('s9');
  });

  it('clearSession 失败返回 false 且保留当前消息', async () => {
    useAgentStore.setState({ messages: [sampleMessage], currentSessionId: 's1' });
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'unauthorized' }, 401));

    const cleared = await useAgentStore.getState().clearSession('s1');

    expect(cleared).toBe(false);
    expect(useAgentStore.getState().messages).toHaveLength(1);
  });

  it('clearSession 成功返回 true 并清空当前会话消息', async () => {
    useAgentStore.setState({ messages: [sampleMessage], currentSessionId: 's1' });
    fetchMock.mockResolvedValue(jsonResponse({ success: true }));

    const cleared = await useAgentStore.getState().clearSession('s1');

    expect(cleared).toBe(true);
    expect(useAgentStore.getState().messages).toEqual([]);
  });

  it('fetchHistory 失败时保留已有消息（刷新不把历史失败伪装成空会话）', async () => {
    useAgentStore.setState({ messages: [sampleMessage] });
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'boom' }, 500));

    await useAgentStore.getState().fetchHistory('default');

    expect(useAgentStore.getState().messages).toEqual([sampleMessage]);
  });

  it('fetchHistory 成功时过滤 system/tool 并映射为可渲染消息', async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({
        success: true,
        history: [
          { role: 'system', content: '系统提示' },
          { role: 'user', content: '你好' },
          { role: 'tool', content: '工具往返' },
          { role: 'assistant', content: '在的' },
        ],
      }),
    );

    await useAgentStore.getState().fetchHistory('s1');

    const messages = useAgentStore.getState().messages;
    expect(messages.map((m) => m.content)).toEqual(['你好', '在的']);
  });

  it('deleteSession 失败返回 false 且会话仍在', async () => {
    useAgentStore.setState({
      sessions: [{ id: 's1', name: '会话一', createdAt: '', updatedAt: '' }],
      currentSessionId: 's1',
    });
    fetchMock.mockResolvedValue(jsonResponse({ detail: 'boom' }, 500));

    const deleted = await useAgentStore.getState().deleteSession('s1');

    expect(deleted).toBe(false);
    expect(useAgentStore.getState().sessions).toHaveLength(1);
  });
});
