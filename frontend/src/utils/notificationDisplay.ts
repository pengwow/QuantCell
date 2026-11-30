/**
 * 通知渲染统一入口：任务类通知优先按后端 display 载荷（语言中立）+ 界面语言渲染，
 * 否则回退后端固化中文行（存量行 / 非结构化通知 / 未知分派 key）。
 *
 * display.key 只做渲染分派，不是 i18next 键；i18n 文案全部走平铺键
 * （data_kind_* / market_* / archive_label_* / notifications_title_* 等）。
 * InboxPage、NotificationInbox 的 InboxItemRow、App.tsx 的 WS toast 三处共用。
 */
/** 最小翻译函数结构：react-i18next 的 t 与测试 mock 均满足，避免把 TFunction 全签名拉进单测 */
type Translate = (key: string, opts?: Record<string, unknown>) => string;

export type NotificationDisplay = { key: string; params?: Record<string, unknown> };

export type RenderableNotification = {
  title: string;
  content: string;
  level: string;
  source: string;
  display?: NotificationDisplay | null;
};

/** level → title 键后缀（任务域终态只产 success/error/warning；info 仅供兜底） */
const LEVEL_SUFFIX: Record<string, string> = {
  success: 'success',
  error: 'error',
  critical: 'error',
  warning: 'warning',
  info: 'info',
};

const str = (v: unknown): string => (typeof v === 'string' || typeof v === 'number' ? String(v) : '');

/** 标的段：最多展示 3 个，超出「前 3 + 等 N 个」（N = 总数，与旧版中文详情同口径） */
const symbolsPart = (v: unknown, t: Translate): string => {
  const symbols = Array.isArray(v) ? v.map(String) : [];
  if (symbols.length === 0) return '';
  return symbols.length <= 3
    ? symbols.join(' ')
    : `${symbols.slice(0, 3).join(' ')} ${t('notifications_symbols_more', { count: symbols.length })}`;
};

const marketPart = (v: unknown, t: Translate): string => (str(v) ? t(`market_${str(v)}`) : '');

const rangePart = (start: unknown, end: unknown): string => {
  const s = str(start);
  const e = str(end);
  // 只到日期粒度，与旧中文详情一致（后端存「YYYY-MM-DD HH:mm:ss」全值）
  return s && e ? `${s.slice(0, 10)} → ${e.slice(0, 10)}` : '';
};

/** kline / archive 共段的拼装（label · 标的 · 市场 · 周期 · 时间窗） */
const collectorDetail = (
  label: string,
  p: Record<string, unknown>,
  t: Translate,
  withInterval: boolean,
): string => {
  const parts = [label];
  const symbols = symbolsPart(p.symbols, t);
  if (symbols) parts.push(symbols);
  const market = marketPart(p.market, t);
  if (market) parts.push(market);
  if (withInterval) {
    const intervals = Array.isArray(p.interval) ? p.interval.map(String).join('/') : str(p.interval);
    if (intervals) parts.push(intervals);
  }
  const range = rangePart(p.start, p.end);
  if (range) parts.push(range);
  return parts.join(' · ');
};

/** display.key → 详情文案；未知/缺 key 返回空串（上层回退 content 原文） */
export function renderDetail(d: NotificationDisplay | undefined | null, t: Translate): string {
  if (!d?.key) return '';
  const p = (d.params ?? {}) as Record<string, unknown>;
  switch (d.key) {
    case 'notifications.collector_task.detail.kline':
      return collectorDetail(t(`data_kind_${str(p.data_type) || 'kline'}`), p, t, true);
    case 'notifications.collector_task.detail.archive':
      // 归档类型机器值直接拼键（archive_label_<archive_type>），未知值 t 回显键名也比裸标识好不了——维持 t 默认
      return collectorDetail(
        t(`archive_label_${str(p.archive_type)}`, { defaultValue: str(p.archive_type) }),
        p,
        t,
        false,
      );
    default:
      // 四域 named 模板：用户输入原样，不翻译
      if (d.key.endsWith('.detail.named')) return str(p.name);
      return '';
  }
}

/** 行渲染统一出口：title（i18n 推导，兜底原文）+ 详情（display 优先，回退 content） */
export function renderNotification(item: RenderableNotification, t: Translate): { title: string; detail: string } {
  const rendered = renderDetail(item.display, t);
  const detail = rendered || item.content; // 回退：存量中文 detail / WS 直传 content
  const error = str(item.display?.params?.error);
  // 错误行：后端只携机器原文，前缀词按界面语言翻译；回退的 content 里已含 error 时跳过防重复
  const detailWithError =
    error && !detail.includes(error) ? `${detail}\n${t('notifications_error_line', { error })}` : detail;
  const title = item.display?.key
    ? t(`notifications_title_${item.source}_${LEVEL_SUFFIX[item.level] ?? 'info'}`, { defaultValue: item.title })
    : item.title;
  return { title, detail: detailWithError };
}
