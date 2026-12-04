import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import dayjs from 'dayjs';
import type { BacktestSummaryData } from '../../types/backtest';
import {
  buildEquityGeometry,
  curveHoverPoints,
  curveTipStyle,
  formatCashGrouped,
  hitCurveIndex,
} from './bcFormat';

/**
 * 回测中心行内权益曲线（demo .curve-wrap）：从 BacktestList.renderEquityCurve 抽出的
 * 独立子组件，承载自身 hover 状态（面板只服务当前展开行，组件随行卸载即清理）。
 *
 * 服务端采样点 ≤200，只画趋势；染色按走势（末>首 up / 末<首 down / 平线中性不画
 * 面积），期末 NAV 取组合真实 final_equity。交互对齐 worker 展开面板的
 * WorkerPnlChart：悬停出现竖参考线 + 高亮点 + 浮动提示（时间/组合权益，值相对
 * 曲线起点涨跌染色），几何 helper 与 buildEquityGeometry 同口径共享（bcFormat）。
 */
const EquityCurve = ({ summary }: { summary: BacktestSummaryData }) => {
  const { t } = useTranslation();
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const points = summary.equity;
  const values = useMemo(() => (points ?? []).map((p) => Number(p[1])), [points]);
  const ok = !!points && points.length >= 2 && values.every(Number.isFinite);

  const geo = useMemo(() => (ok ? buildEquityGeometry(values) : null), [ok, values]);
  // hover 任意索引处的坐标：与 buildEquityGeometry 同口径的共享实现
  const pts = useMemo(() => (ok ? curveHoverPoints(values) : []), [ok, values]);

  if (!ok || !geo) return null;

  const tone = geo.flat ? '' : values[values.length - 1] > values[0] ? 'up' : 'down';
  const gradId = `bt-eq-${tone || 'flat'}`;
  const stroke = geo.flat ? 'var(--qc-text-quaternary)' : tone === 'up' ? 'var(--qc-success)' : 'var(--qc-error)';
  const finalNav = Number(summary.metrics.final_equity);
  const navValue = Number.isFinite(finalNav) ? finalNav : values[values.length - 1];

  // x 轴时间刻度（demo 8 档）：时间轴线性取等分点真实时间戳；标签按跨度自适应
  // ——≥90 天用 YY-MM，短区间用 MM-DD（8 个等分点落在同一月会得到 8 个相同
  // 月份标签，那比没有刻度更误导）；连续重复标签折叠，零宽区间不渲染刻度行
  const t0 = Number(points![0][0]);
  const t1 = Number(points![points!.length - 1][0]);
  const daySpan = (t1 - t0) / 86_400_000;
  const labelFmt = daySpan >= 90 ? 'YY-MM' : 'MM-DD';
  const ticks = t1 > t0
    ? Array.from({ length: 8 }, (_, i) => t0 + ((t1 - t0) * i) / 7).reduce<string[]>((acc, ts) => {
        const label = dayjs(ts).format(labelFmt);
        if (acc[acc.length - 1] !== label) acc.push(label);
        return acc;
      }, [])
    : [];

  const handlePointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    setHoverIdx(hitCurveIndex((e.clientX - rect.left) / rect.width, values.length));
  };

  const hp = hoverIdx !== null ? pts[hoverIdx] : null;
  const tipStyle = hp ? curveTipStyle(hp, 640, 180, 170) : null;
  // 提示中的权益值按相对曲线首点的涨跌染色（数据本身的差值，非另造口径）
  const hoverValue = hoverIdx !== null ? values[hoverIdx] : null;
  const hoverTone = hoverValue === null ? '' : hoverValue > values[0] ? 'up' : hoverValue < values[0] ? 'down' : '';

  return (
    <div className="bt-curve">
      <div className="bt-curve-val">
        <div className="bt-curve-lb">{t('bt_final_nav')}</div>
        <div className={`qc-mono bt-curve-num${tone ? ` qc-cell-${tone}` : ''}`}>{formatCashGrouped(navValue)}</div>
      </div>
      <div style={{ position: 'relative' }}>
        <svg
          className="bt-curve-svg"
          viewBox="0 0 640 180"
          preserveAspectRatio="none"
          aria-label={t('backtest_equity_curve')}
          style={{ cursor: 'crosshair' }}
          onPointerMove={handlePointerMove}
          onPointerLeave={() => setHoverIdx(null)}
        >
          {geo.area && (
            <defs>
              <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
                <stop
                  offset="0"
                  style={{ stopColor: stroke, stopOpacity: 0.26 }}
                />
                <stop offset="1" style={{ stopColor: stroke, stopOpacity: 0 }} />
              </linearGradient>
            </defs>
          )}
          {[46, 92, 138].map((y) => (
            <line key={y} x1="0" y1={y} x2="640" y2={y} style={{ stroke: 'var(--qc-border)' }} strokeDasharray="3 5" />
          ))}
          {geo.area && <path d={geo.area} fill={`url(#${gradId})`} />}
          <path
            d={geo.line}
            fill="none"
            style={{ stroke }}
            strokeWidth="2"
            vectorEffect="non-scaling-stroke"
            strokeLinejoin="round"
            strokeLinecap="round"
          />
          {/* hover 参考线 + 命中点（数值口径：170 与 .bt-curve-svg 的高度保持一致） */}
          {hp && (
            <line x1={hp.x} y1={8} x2={hp.x} y2={172} style={{ stroke: 'var(--qc-text-quaternary)' }} strokeDasharray="2 4" />
          )}
          {hp && <circle cx={hp.x} cy={hp.y} r="4" style={{ fill: stroke, stroke: 'var(--qc-bg)', strokeWidth: 1.5 }} />}
          <circle cx={geo.lastX} cy={geo.lastY} r="3" style={{ fill: stroke }} />
        </svg>
        {hp && hoverIdx !== null && tipStyle && (
          <div style={tipStyle}>
            <div className="qc-mono" style={{ color: 'var(--qc-text-tertiary)' }}>
              {dayjs(Number(points![hoverIdx][0])).format('YYYY-MM-DD HH:mm')}
            </div>
            <div>
              {t('backtest_portfolio_equity')}:{' '}
              <b
                className="qc-mono"
                style={{
                  fontWeight: 650,
                  color: hoverTone === 'up' ? 'var(--qc-success)' : hoverTone === 'down' ? 'var(--qc-error)' : 'var(--qc-text)',
                }}
              >
                {formatCashGrouped(hoverValue!)}
              </b>
            </div>
          </div>
        )}
      </div>
      {ticks.length > 0 && (
        <div className="qc-mono bt-curve-x">
          {ticks.map((label, i) => (
            <span key={i}>{label}</span>
          ))}
        </div>
      )}
    </div>
  );
};

export default EquityCurve;
