/**
 * 工具链节点状态机（纯函数，vitest 直接跑）。
 *
 * 后端 SSE 只有 tool_calls / tool_start / tool_result 三种事件，且 tool_start /
 * tool_result 都不带调用 id（loop.py:405/428），只能按「同名 + 尚未终态」顺序匹配。
 * 同轮多工具各自保留自己的状态、耗时与结果，不再共用一个 message 级 hasResult。
 */
import { AGENT_TOOL_ERROR_PREFIX } from '@/constants/agentContract';

export type ToolCallStatus = 'pending' | 'running' | 'success' | 'error';

export interface ToolCall {
  id: string;
  name: string;
  arguments: Record<string, unknown>;
  /** pending=未开始 / running=执行中 / success / error（由 tool_result 结果落定） */
  status: ToolCallStatus;
  /** 该次工具执行耗时（秒），来源 SSE tool_result.data.elapsed；未上报则 undefined */
  elapsed?: number;
  /** 该次工具返回文本（后端截断到 500 字符），来源 SSE tool_result.data.result */
  result?: string;
}

const asArgs = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};

/** tool_calls 事件 → 全部 pending 的新节点（各自等自己的 tool_start 推进） */
export const toolCallNodes = (rawTools: unknown, offset = 0): ToolCall[] => {
  const list = Array.isArray(rawTools) ? rawTools : [];
  return list.map((raw, i) => {
    const tc = (raw ?? {}) as { id?: unknown; name?: unknown; arguments?: unknown };
    const name = String(tc.name ?? '');
    return {
      id: typeof tc.id === 'string' && tc.id ? tc.id : `tool-${offset + i}-${name}`,
      name,
      arguments: asArgs(tc.arguments),
      status: 'pending',
    };
  });
};

/** 后续 ReAct 轮次的工具节点接在已有链路后面，不覆盖上一轮节点；重复 id（重放）跳过 */
export const appendToolCalls = (calls: ToolCall[], rawTools: unknown): ToolCall[] => {
  const known = new Set(calls.map(c => c.id));
  return [...calls, ...toolCallNodes(rawTools, calls.length).filter(n => !known.has(n.id))];
};

/**
 * tool_start：把第一个同名 pending 节点推进到 running。
 * 事件乱序/缺 tool_calls 时补一个 running 节点，保证「正在跑哪个工具」不丢。
 */
export const startToolCall = (
  calls: ToolCall[],
  name: string,
  args?: unknown,
): ToolCall[] => {
  const idx = calls.findIndex(c => c.name === name && c.status === 'pending');
  if (idx === -1) {
    return [
      ...calls,
      {
        id: `tool-start-${calls.length}-${name}`,
        name,
        arguments: asArgs(args),
        status: 'running',
      },
    ];
  }
  return calls.map((c, i) => (i === idx ? { ...c, status: 'running' } : c));
};

/** registry 失败统一返回 "错误[<code>]: ..."，据此落 error 态 */
export const toolCallStatusFromResult = (result: string): ToolCallStatus =>
  result.trimStart().startsWith(AGENT_TOOL_ERROR_PREFIX) ? 'error' : 'success';

/** tool_result：优先落在同名 running 节点，其次 pending（旧后端无 tool_start） */
export const finishToolCall = (
  calls: ToolCall[],
  data: { name?: unknown; result?: unknown; elapsed?: unknown },
): ToolCall[] => {
  const name = String(data.name ?? '');
  let idx = calls.findIndex(c => c.name === name && c.status === 'running');
  if (idx === -1) idx = calls.findIndex(c => c.name === name && c.status === 'pending');
  if (idx === -1) return calls;

  const result =
    typeof data.result === 'string'
      ? data.result
      : data.result == null
        ? ''
        : JSON.stringify(data.result);
  const elapsed =
    typeof data.elapsed === 'number' && Number.isFinite(data.elapsed) && data.elapsed >= 0
      ? data.elapsed
      : undefined;

  return calls.map((c, i) =>
    i === idx
      ? {
          ...c,
          status: toolCallStatusFromResult(result),
          result,
          ...(elapsed !== undefined ? { elapsed } : {}),
        }
      : c,
  );
};
