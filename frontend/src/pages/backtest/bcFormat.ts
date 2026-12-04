/**
 * 回测配置页头副标（page-sub）的纯格式化函数。
 * 只对真实表单值做形制转换，不做任何默认值编造。
 */
import type { CSSProperties } from 'react';

/** 1000000 → "1,000,000"（demo page-sub：初始资金 100,000 USDT 的千分位形制） */
export const formatCashGrouped = (v: number): string => v.toLocaleString('en-US');

/** 0.001 → "0.1%"；0.0005 → "0.05%"（demo page-sub：手续费 0.05% 单边的百分数形制） */
export const formatFeePercent = (v: number): string =>
  `${(v * 100).toFixed(4).replace(/\.?0+$/, '')}%`;

/** 秒 → 紧凑 mono 时长（demo 头部「耗时 42s」形制）。
 * ≥48h 返回 null：跨天的耗时是陈旧/重启任务的产物，没有摘要价值（区间已在头部单独展示）——
 * 省略比展示「耗时 1459037s」更诚实。 */
export const formatElapsedCompact = (seconds: number): string | null => {
  if (!Number.isFinite(seconds) || seconds < 0) return null;
  if (seconds < 60) return `${Math.round(seconds)}s`;
  const minutes = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  if (minutes < 60) return `${minutes}m ${String(s).padStart(2, '0')}s`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours}h ${String(minutes % 60).padStart(2, '0')}m`;
  return null;
};

/** 权益曲线 SVG 几何（demo svg.eq viewBox 640×180 的镜像）。
 * 输入权益值序列（时间轴均匀间隔，来自服务端保首尾的均匀采样），输出折线/面积
 * 路径与末点坐标；面积只在上/下走势时有意义（平线为一条水平线，返回 flat=true，
 * 渲染端不画面积、不染色）。 */
export const buildEquityGeometry = (
  values: number[],
  width = 640,
  top = 8,
  bottom = 172,
): { line: string; area: string; lastX: number; lastY: number; flat: boolean } => {
  const n = values.length;
  if (n === 0) return { line: '', area: '', lastX: 0, lastY: bottom, flat: true };
  const min = Math.min(...values);
  const max = Math.max(...values);
  const flat = max === min;
  const span = bottom - top;
  const x = (i: number) => (n === 1 ? width : (i * width) / (n - 1));
  const y = (v: number) => (flat ? (top + bottom) / 2 : bottom - ((v - min) / (max - min)) * span);
  const pts = values.map((v, i) => `${x(i).toFixed(2)},${y(v).toFixed(2)}`);
  const line = `M${pts.join(' L')}`;
  const area = flat ? '' : `${line} L${width.toFixed(2)},${bottom.toFixed(2)} L0,${bottom.toFixed(2)} Z`;
  return {
    line,
    area,
    lastX: x(n - 1),
    lastY: y(values[n - 1]),
    flat,
  };
};

// —— 行内折线 hover 交互三件套 ——
// worker 展开面板（WorkerPnlChart）与回测中心行内权益曲线（EquityCurve）共用。
// hover 参考线/高亮点的几何必须与 buildEquityGeometry 完全同口径，集中在同文件防止两处实现漂移。

/** x 轴按索引均匀分布（同 buildEquityGeometry），指针横向比例 → 最近采样点索引 */
export const hitCurveIndex = (ratio: number, n: number): number =>
  Math.max(0, Math.min(n - 1, Math.round(ratio * (n - 1))));

/** 与 buildEquityGeometry 同 min/max/y 映射逐点复算坐标（hover 参考线/高亮点/提示锚定用） */
export const curveHoverPoints = (
  values: number[],
  width = 640,
  top = 8,
  bottom = 172,
): { x: number; y: number }[] => {
  const n = values.length;
  if (n === 0) return [];
  const min = Math.min(...values);
  const max = Math.max(...values);
  const flat = max === min;
  const span = bottom - top;
  return values.map((v, i) => ({
    x: n === 1 ? width : (i * width) / (n - 1),
    y: flat ? (top + bottom) / 2 : bottom - ((v - min) / (max - min)) * span,
  }));
};

/** hover 提示框预设 style：锚定命中点，靠右半区（>55%）翻到锚点左侧防面板右缘裁切。
 * 定位与外观一体返回，两端直接展开使用，保证交互形制一致。 */
export const curveTipStyle = (
  pt: { x: number; y: number },
  viewW: number,
  viewH: number,
  chartH: number,
): CSSProperties => {
  const flip = pt.x / viewW > 0.55;
  return {
    position: 'absolute',
    left: `${((pt.x / viewW) * 100).toFixed(2)}%`,
    top: Math.max(4, Math.min(chartH - 8, (pt.y / viewH) * chartH)),
    transform: flip
      ? 'translate(calc(-100% - 10px), calc(-100% - 8px))'
      : 'translate(10px, calc(-100% - 8px))',
    zIndex: 3,
    pointerEvents: 'none',
    background: 'var(--qc-surface)',
    border: '1px solid var(--qc-border)',
    borderRadius: 6,
    padding: '6px 9px',
    fontSize: 11,
    lineHeight: 1.6,
    boxShadow: '0 4px 14px rgba(0,0,0,0.14)',
    whiteSpace: 'nowrap' as const,
  };
};
