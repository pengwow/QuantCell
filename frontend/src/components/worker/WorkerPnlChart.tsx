import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Skeleton } from 'antd';
import dayjs from 'dayjs';
import { getOverview } from '../../api/workerApi';
import { formatUSD, formatPercent } from '../../utils/format';
import {
  buildEquityGeometry,
  curveHoverPoints,
  curveTipStyle,
  hitCurveIndex,
} from '../../pages/backtest/bcFormat';

/**
 * Worker 行内累计盈亏迷你图（展开面板内的「简化详情」图块）。
 *
 * - 数据源与详情页总览完全一致：GET /workers/:id/stats/overview（窗口固定 30d，
 *   即详情页总览的默认档），保证「展开面板 ↔ 详情页」数据同源；
 * - 画法参考回测中心行内权益曲线（BacktestList.renderEquityCurve）：同 viewBox
 *   640×180 手绘 SVG + 渐变面积 + 虚线网格 + 末点圆标，走势染色（涨 success /
 *   跌 error / 平中性），高度压缩到 140 适配行内面板；
 * - 交互：hover 最近数据点显示竖向参考线 + 浮动提示（日期/累计盈亏/每日盈亏/交易次数）。
 */

type OverviewData = Awaited<ReturnType<typeof getOverview>>;

// 模块级缓存（workerId → 最近响应）：展开面板反复开关不重复请求；
// 60s 内直接复用，过期命中先渲染旧数据再后台静默刷新（列表页另有 30s 轮询兜新鲜度）
const OVERVIEW_TTL_MS = 60_000;
const overviewCache = new Map<number, { data: OverviewData; at: number }>();

// 与回测中心权益曲线同 viewBox；CSS 高度压缩（preserveAspectRatio="none" 拉伸）
const VIEW_W = 640;
const VIEW_H = 180;
const CHART_H = 140;

const toneColor = (tone: 'up' | 'down' | '') =>
  tone === 'up' ? 'var(--qc-success)' : tone === 'down' ? 'var(--qc-error)' : 'var(--qc-text)';

const WorkerPnlChart = ({ workerId }: { workerId: number }) => {
  const { t } = useTranslation();
  const [data, setData] = useState<OverviewData | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    const apply = (res: OverviewData) => {
      if (cancelled) return;
      overviewCache.set(workerId, { data: res, at: Date.now() });
      setData(res);
    };
    // 切换 worker 先按缓存回显（无缓存即骨架），避免上一行数据串显
    const cached = overviewCache.get(workerId) ?? null;
    setData(cached?.data ?? null);
    setLoading(!cached);
    setFailed(false);
    setHoverIdx(null);
    if (cached && Date.now() - cached.at < OVERVIEW_TTL_MS) return;
    getOverview(workerId, '30d')
      .then(apply)
      .catch(() => {
        // 有旧数据时刷新失败不打断展示；仅无任何数据时提示加载失败
        if (!cancelled && !cached) setFailed(true);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [workerId]);

  const series = data?.cumulative_pnl_series;
  const values = useMemo(() => (series?.cumulative_pnl ?? []).map((v) => Number(v)), [series]);
  const dates = series?.dates ?? [];
  const dailyPnl = series?.daily_pnl ?? [];
  const tradeCount = series?.trade_count ?? [];
  // 曲线可用条件：≥2 个有效点（与回测中心一致，不画单点/坏数据占位）
  const ok = !!series && values.length >= 2 && values.every(Number.isFinite) && values.length === dates.length;

  const geo = useMemo(
    () => (ok ? buildEquityGeometry(values, VIEW_W, 8, VIEW_H - 8) : null),
    [ok, values],
  );

  // hover 任意索引处的坐标：与 buildEquityGeometry 同口径的共享实现
  const pts = useMemo(
    () => (ok ? curveHoverPoints(values, VIEW_W, 8, VIEW_H - 8) : []),
    [ok, values],
  );

  // x 轴时间刻度（与回测中心同形制：8 档线性取点 + 相邻重复标签折叠）
  const ticks = useMemo(() => {
    if (!ok || dates.length < 2) return [];
    const t0 = dayjs(dates[0]).valueOf();
    const t1 = dayjs(dates[dates.length - 1]).valueOf();
    if (!Number.isFinite(t0) || !Number.isFinite(t1) || t1 <= t0) return [];
    const fmt = (t1 - t0) / 86_400_000 >= 90 ? 'YY-MM' : 'MM-DD';
    return Array.from({ length: 8 }, (_, i) => t0 + ((t1 - t0) * i) / 7).reduce<string[]>(
      (acc, ts) => {
        const label = dayjs(ts).format(fmt);
        if (acc[acc.length - 1] !== label) acc.push(label);
        return acc;
      },
      [],
    );
  }, [ok, dates]);

  if (loading && !data) {
    return (
      <div
        style={{
          marginTop: 10,
          padding: '10px 12px',
          border: '1px solid var(--qc-border)',
          borderRadius: 8,
          background: 'var(--qc-bg)',
        }}
      >
        <Skeleton active title={false} paragraph={{ rows: 2 }} />
      </div>
    );
  }

  // 加载失败且无缓存数据 / 无成交记录（无曲线）：面板不画假 0 占位
  if (!ok) {
    if (failed) {
      return (
        <div style={{ marginTop: 10, fontSize: 11.5, color: 'var(--qc-text-quaternary)' }}>
          {t('bt_summary_load_failed')}
        </div>
      );
    }
    return null;
  }

  const tone = geo!.flat ? '' : values[values.length - 1] > values[0] ? 'up' : 'down';
  const stroke = toneColor(tone);
  const gradId = `wt-pnl-grad-${workerId}`;
  const lastValue = values[values.length - 1];

  // 指标条：与详情页总览 KPI 同口径同染色（收益率/胜率/最大回撤/交易次数）
  const m = data!.metrics;
  const statItems = [
    {
      label: t('return_rate'),
      value: formatPercent(m.return_rate, { showSign: true }),
      tone: m.return_rate > 0 ? 'up' : m.return_rate < 0 ? 'down' : '',
    },
    { label: t('win_rate'), value: formatPercent(m.win_rate), tone: m.win_rate >= 50 ? 'up' : 'down' },
    { label: t('max_drawdown'), value: formatPercent(m.max_drawdown), tone: '' },
    { label: t('total_trades'), value: String(m.total_trades ?? 0), tone: '' },
  ];

  const handlePointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = (e.clientX - rect.left) / rect.width;
    setHoverIdx(hitCurveIndex(ratio, values.length));
  };

  const hp = hoverIdx !== null ? pts[hoverIdx] : null;
  const tipStyle = hp ? curveTipStyle(hp, VIEW_W, VIEW_H, CHART_H) : null;

  return (
    <div
      style={{
        marginTop: 10,
        padding: '10px 12px 8px',
        border: '1px solid var(--qc-border)',
        borderRadius: 8,
        background: 'var(--qc-bg)',
      }}
    >
      {/* 头行：窗口口径 + 末点累计盈亏（回测中心「期末净值」行同形制） */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
        <span style={{ fontSize: 10.5, color: 'var(--qc-text-quaternary)' }}>
          {t('backtest_cum_pnl')} · {t('30d')}
        </span>
        <span className="qc-mono" style={{ fontSize: 14, fontWeight: 650, color: toneColor(tone) }}>
          {formatUSD(lastValue, { showSign: true })}
        </span>
      </div>

      {/* 核心指标条（数据与详情页总览 KPI 同源） */}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 18px', marginTop: 6 }}>
        {statItems.map((s) => (
          <div key={s.label}>
            <div style={{ fontSize: 10, color: 'var(--qc-text-quaternary)' }}>{s.label}</div>
            <div className="qc-mono" style={{ fontSize: 12, fontWeight: 600, color: toneColor(s.tone as 'up' | 'down' | '') }}>
              {s.value}
            </div>
          </div>
        ))}
      </div>

      {/* 曲线：手绘 SVG，画法对齐回测中心权益曲线 */}
      <div style={{ position: 'relative', marginTop: 6 }}>
        <svg
          viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
          preserveAspectRatio="none"
          aria-label={t('backtest_cum_pnl')}
          style={{ display: 'block', width: '100%', height: CHART_H, cursor: 'crosshair' }}
          onPointerMove={handlePointerMove}
          onPointerLeave={() => setHoverIdx(null)}
        >
          {geo!.area && (
            <defs>
              <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0" style={{ stopColor: stroke, stopOpacity: 0.26 }} />
                <stop offset="1" style={{ stopColor: stroke, stopOpacity: 0 }} />
              </linearGradient>
            </defs>
          )}
          {[46, 92, 138].map((y) => (
            <line key={y} x1="0" y1={y} x2={VIEW_W} y2={y} style={{ stroke: 'var(--qc-border)' }} strokeDasharray="3 5" />
          ))}
          {geo!.area && <path d={geo!.area} fill={`url(#${gradId})`} />}
          <path
            d={geo!.line}
            fill="none"
            style={{ stroke }}
            strokeWidth="2"
            vectorEffect="non-scaling-stroke"
            strokeLinejoin="round"
            strokeLinecap="round"
          />
          {/* hover 参考线 + 命中点（末点圆标常态显示） */}
          {hp && (
            <line
              x1={hp.x}
              y1={8}
              x2={hp.x}
              y2={VIEW_H - 8}
              style={{ stroke: 'var(--qc-text-quaternary)' }}
              strokeDasharray="2 4"
            />
          )}
          {hp && <circle cx={hp.x} cy={hp.y} r="4" style={{ fill: stroke, stroke: 'var(--qc-bg)', strokeWidth: 1.5 }} />}
          <circle cx={geo!.lastX} cy={geo!.lastY} r="3" style={{ fill: stroke }} />
        </svg>
        {hp && hoverIdx !== null && tipStyle && (
          <div style={tipStyle}>
            <div className="qc-mono" style={{ color: 'var(--qc-text-tertiary)' }}>
              {dayjs(dates[hoverIdx]).format('YYYY-MM-DD')}
            </div>
            <div>
              {t('backtest_cum_pnl')}:{' '}
              <b className="qc-mono" style={{ fontWeight: 650, color: toneColor(values[hoverIdx] > 0 ? 'up' : values[hoverIdx] < 0 ? 'down' : '') }}>
                {formatUSD(values[hoverIdx], { showSign: true })}
              </b>
            </div>
            <div style={{ color: 'var(--qc-text-tertiary)' }}>
              {t('worker_daily_pnl')}{' '}
              <span
                className="qc-mono"
                style={{ color: (dailyPnl[hoverIdx] ?? 0) > 0 ? 'var(--qc-success)' : (dailyPnl[hoverIdx] ?? 0) < 0 ? 'var(--qc-error)' : 'var(--qc-text)' }}
              >
                {formatUSD(dailyPnl[hoverIdx], { showSign: true })}
              </span>
              {' · '}
              {t('trade_count')} <span className="qc-mono">{tradeCount[hoverIdx] ?? 0}</span>
            </div>
          </div>
        )}
      </div>

      {ticks.length > 0 && (
        <div
          className="qc-mono"
          style={{ display: 'flex', justifyContent: 'space-between', padding: '6px 2px 0', marginTop: 4, fontSize: 10, color: 'var(--qc-text-quaternary)' }}
        >
          {ticks.map((label, i) => (
            <span key={i}>{label}</span>
          ))}
        </div>
      )}
    </div>
  );
};

export default WorkerPnlChart;
