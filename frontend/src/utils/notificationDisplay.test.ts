import { describe, expect, test } from 'vitest';
import { renderNotification, renderDetail } from './notificationDisplay';

// 最小 t 实现：查 zh 文案 + {{var}} 插值，缺键返回键名（显式暴露漏键）
const zh: Record<string, string> = {
  data_kind_kline: 'K线数据',
  market_spot: '现货',
  market_um: 'U本位合约',
  notifications_symbols_more: '等 {{count}} 个标的',
  notifications_error_line: '错误：{{error}}',
  notifications_title_collector_task_success: '数据采集任务已完成',
  notifications_title_collector_task_warning: '数据采集任务已中断',
  notifications_title_research_error: '深度研究任务失败',
};
const t = (key: string, opts?: Record<string, unknown>): string => {
  let s = zh[key] ?? key;
  for (const [k, v] of Object.entries(opts ?? {})) s = s.replaceAll(`{{${k}}}`, String(v));
  return s;
};

type Row = Parameters<typeof renderNotification>[0];
const row = (over: Partial<Row> & Pick<Row, 'title' | 'content' | 'level' | 'source'>): Row => over as Row;

describe('renderDetail 按 display.key 分派', () => {
  test('kline 全字段拼装（与旧中文详情同一形态）', () => {
    const detail = renderDetail(
      {
        key: 'notifications.collector_task.detail.kline',
        params: {
          data_type: 'kline',
          symbols: ['BTCUSDT', 'ETHUSDT'],
          market: 'spot',
          interval: ['1h'],
          start: '2025-11-01 00:00:00',
          end: '2025-11-30 00:00:00',
        },
      },
      t,
    );
    expect(detail).toBe('K线数据 · BTCUSDT ETHUSDT · 现货 · 1h · 2025-11-01 → 2025-11-30');
  });

  test('kline 标的 >3 收敛为前 3 + 等 N 个', () => {
    const detail = renderDetail(
      {
        key: 'notifications.collector_task.detail.kline',
        params: { data_type: 'kline', symbols: ['A', 'B', 'C', 'D'], market: 'um' },
      },
      t,
    );
    expect(detail).toBe('K线数据 · A B C 等 4 个标的 · U本位合约');
  });

  test('named 直接取 name；缺段/未知 key/无 display 由上层回退 content', () => {
    expect(renderDetail({ key: 'notifications.research.detail.named', params: { name: '主力因子挖掘' } }, t)).toBe(
      '主力因子挖掘',
    );
    expect(renderDetail({ key: 'notifications.shield.unknown', params: {} }, t)).toBe('');
    expect(renderDetail({ key: '' }, t)).toBe('');
  });
});

describe('renderNotification', () => {
  test('display 存在：title 按 source+level 推导，error 附加为尾行', () => {
    const item = row({
      title: '深度研究任务失败', // 旧中文 title（i18n 命中后表达的是同一含义）
      content: '主力因子挖掘\nLLM 超时',
      level: 'error',
      source: 'research',
      display: { key: 'notifications.research.detail.named', params: { name: '主力因子挖掘', error: 'LLM 超时' } },
    });
    const r = renderNotification(item, t);
    expect(r.title).toBe('深度研究任务失败');
    expect(r.detail).toBe('主力因子挖掘\n错误：LLM 超时');
  });

  test('无 display（存量行）：title/content 原样', () => {
    const item = row({
      title: '回测任务已完成',
      content: 'DualMA\nTraceback',
      level: 'success',
      source: 'backtest',
      display: null,
    });
    expect(renderNotification(item, t)).toEqual({ title: '回测任务已完成', detail: 'DualMA\nTraceback' });
  });

  test('WS 行（无后端 title 列）title 推导兜底原文', () => {
    const item = row({
      title: '数据采集任务失败',
      content: 'K线数据 · BTCUSDT · 现货',
      level: 'warning',
      source: 'collector_task',
      display: { key: 'notifications.collector_task.detail.kline', params: { data_type: 'kline', symbols: ['BTCUSDT'] } },
    });
    expect(renderNotification(item, t).title).toBe('数据采集任务已中断'); // level=warning → warning 键
  });
});
