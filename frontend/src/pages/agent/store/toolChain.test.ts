import { describe, expect, it } from 'vitest';
import {
  appendToolCalls,
  finishToolCall,
  startToolCall,
  toolCallNodes,
  toolCallStatusFromResult,
} from './toolChain';

describe('toolCallNodes / appendToolCalls', () => {
  it('同轮多工具初始全部 pending', () => {
    const nodes = toolCallNodes([
      { id: 'a', name: 'get_kline', arguments: { symbol: 'BTCUSDT' } },
      { id: 'b', name: 'web_search', arguments: { query: 'btc' } },
    ]);
    expect(nodes.map(n => n.status)).toEqual(['pending', 'pending']);
    expect(nodes.map(n => n.name)).toEqual(['get_kline', 'web_search']);
  });

  it('后续 ReAct 轮次追加节点，不覆盖上一轮；重复 id 跳过', () => {
    const first = toolCallNodes([{ id: 'a', name: 't1' }]);
    const next = appendToolCalls(first, [{ id: 'b', name: 't2' }]);
    expect(next.map(n => n.id)).toEqual(['a', 'b']);
    expect(appendToolCalls(next, [{ id: 'b', name: 't2' }])).toHaveLength(2);
  });

  it('缺 id 的旧事件用序号+名称兜底，后续轮次不因合成 id 撞车被丢弃', () => {
    expect(toolCallNodes([{ name: 't1' }])[0].id).toBe('tool-0-t1');
    expect(toolCallNodes('bad')).toEqual([]);
    const later = appendToolCalls(toolCallNodes([{ id: 'a', name: 't1' }]), [{ name: 't1' }]);
    expect(later).toHaveLength(2);
  });
});

describe('startToolCall', () => {
  it('只推进正在执行的同名节点，未执行节点保持 pending', () => {
    let calls = toolCallNodes([
      { id: 'a', name: 't1' },
      { id: 'b', name: 't2' },
    ]);
    calls = startToolCall(calls, 't1');
    expect(calls.map(c => c.status)).toEqual(['running', 'pending']);

    // 第一个工具返回后，第二个未执行节点不能显示成功
    calls = finishToolCall(calls, { name: 't1', result: 'ok', elapsed: 0.3 });
    expect(calls.map(c => c.status)).toEqual(['success', 'pending']);
  });

  it('tool_start 找不到对应节点时补一个 running 节点（事件乱序不丢反馈）', () => {
    const calls = startToolCall([], 'orphan', { path: 'a.txt' });
    expect(calls).toEqual([
      { id: 'tool-start-0-orphan', name: 'orphan', arguments: { path: 'a.txt' }, status: 'running' },
    ]);
  });
});

describe('finishToolCall', () => {
  it('同轮多工具结果与耗时分别保留，不互相覆盖', () => {
    let calls = toolCallNodes([
      { id: 'a', name: 't1' },
      { id: 'b', name: 't2' },
    ]);
    calls = startToolCall(calls, 't1');
    calls = finishToolCall(calls, { name: 't1', result: 'r1', elapsed: 0.2 });
    calls = startToolCall(calls, 't2');
    calls = finishToolCall(calls, { name: 't2', result: 'r2', elapsed: 61.5 });

    expect(calls[0]).toMatchObject({ status: 'success', result: 'r1', elapsed: 0.2 });
    expect(calls[1]).toMatchObject({ status: 'success', result: 'r2', elapsed: 61.5 });
  });

  it('同名工具连续调用按顺序落到各自节点', () => {
    let calls = toolCallNodes([
      { id: 'a', name: 'read_file' },
      { id: 'b', name: 'read_file' },
    ]);
    calls = startToolCall(calls, 'read_file');
    calls = finishToolCall(calls, { name: 'read_file', result: 'first' });
    calls = startToolCall(calls, 'read_file');
    calls = finishToolCall(calls, { name: 'read_file', result: 'second' });

    expect(calls.map(c => c.result)).toEqual(['first', 'second']);
    expect(calls.map(c => c.status)).toEqual(['success', 'success']);
  });

  it('registry 的 "错误[code]" 结果落 error 态', () => {
    expect(toolCallStatusFromResult('错误[not_found]: 工具不存在')).toBe('error');
    expect(toolCallStatusFromResult('  \n错误[blocked_scope]: x')).toBe('error');
    expect(toolCallStatusFromResult('{"success": true}')).toBe('success');

    let calls = toolCallNodes([{ id: 'a', name: 't1' }]);
    calls = startToolCall(calls, 't1');
    calls = finishToolCall(calls, { name: 't1', result: '错误[internal]: boom' });
    expect(calls[0].status).toBe('error');
    expect(calls[0].result).toBe('错误[internal]: boom');
  });

  it('未上报 / 非法耗时保持 undefined，不补 0s', () => {
    let calls = toolCallNodes([{ id: 'a', name: 't1' }]);
    calls = startToolCall(calls, 't1');
    calls = finishToolCall(calls, { name: 't1', result: 'ok' });
    expect(calls[0].elapsed).toBeUndefined();
    expect(calls[0].status).toBe('success');
  });

  it('找不到匹配节点时原样返回（不凭空造结果）', () => {
    const calls = toolCallNodes([{ id: 'a', name: 't1' }]);
    expect(finishToolCall(calls, { name: 'other', result: 'x' })).toEqual(calls);
  });
});
