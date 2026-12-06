/**
 * 回测回放页面组件
 * 功能：回放回测过程，展示K线图表和交易信号
 */
import { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  Card,
  Select,
  Space,
  Spin,
  Alert,
  App,
  Tooltip,
  Segmented,
  Switch,
} from 'antd';
import { StockOutlined, GlobalOutlined } from '@ant-design/icons';
import { registerLocale } from 'klinecharts';
import type { KLineData } from 'klinecharts';
import TradeTable, { type Trade as TradeTableTrade } from '../../components/TradeTable';
import { usePricePlan } from '../../hooks/usePricePlan';
import {
  drawPricePlanOverlays,
  clearPricePlanOverlays,
  planToOverlayLevels,
} from '../../components/chart/pricePlanOverlays';
import ChartShell from '../../components/chart/ChartShell';
import type { ChartShellHandle } from '../../components/chart/ChartShell';
import type { FillPoint } from '../../components/chart/orderbook/fillMarkers';
import ReplayControlBar from '@/components/replay/ReplayControlBar';
import { useReplayClock } from '@/hooks/useReplayClock';
import { feedReplayChart } from '@/utils/feedReplayChart';
import { backtestApi } from '../../api';
import type { ReplayData, ReplayKline, InstrumentInfo } from '../../types/backtest';
import { instrumentIdToRawSymbol, type InstrumentId } from '@/utils/instrumentId';
import { buildLeverageMap } from '../../types/backtest';
import PortfolioReplayView from './PortfolioReplayView';
// 显式带 .tsx 扩展名：同目录存在仅大小写不同的 factorSnapshot.ts，
// macOS 默认大小写不敏感文件系统下省略扩展名会误解析到该文件
import FactorSnapshot from './FactorSnapshot.tsx';
import './backtest.css';
import PageContainer from '@/components/PageContainer';
import { usePageBack } from '@/hooks/usePageBack';
import { setPageTitle } from '@/utils/pageTitle';

const { Option } = Select;

// Segmented 视角切换图标放模块级，文案经 i18n 在组件内组装并 useMemo 保引用稳定——
// 避免每次 render 新引用触发 antd 内部 rebuild
// （rebuild 时 onMouseMove 监听残留会造成 setViewMode 死循环）
const VIEW_MODE_ICONS = {
  symbol: <StockOutlined />,
  portfolio: <GlobalOutlined />,
};

/**
 * 回放 K 线与 klinecharts 的 KLineData 字段存在差异（时间字段名、类型），统一转换为数值格式
 */
const toChartKlines = (klines: ReplayKline[]): KLineData[] =>
  klines.map((k) => ({
    timestamp: Number(k.timestamp ?? k.time) || 0,
    open: Number(k.open) || 0,
    high: Number(k.high) || 0,
    low: Number(k.low) || 0,
    close: Number(k.close) || 0,
    volume: Number(k.volume) || 0,
  }));

const BacktestReplay = () => {
  const { backtestId } = useParams<{ backtestId: string }>();
  // 仅接受新 instrument_id；旧 ?symbol= 不做兼容或猜测。
  const [searchParams] = useSearchParams();
  const initialInstrument = searchParams.get('instrument_id') || '';
  const { t } = useTranslation();
  const { message } = App.useApp();
  // 统一返回逻辑：returnUrl 优先（保留列表筛选状态），否则历史返回
  const handleBack = usePageBack();

  // 设置页面标题
  useEffect(() => {
    setPageTitle(t('backtest_replay'));
  }, [t]);

  // 回放数据
  const [replayData, setReplayData] = useState<ReplayData | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  const [instruments, setInstruments] = useState<InstrumentInfo[]>([]);
  const [selectedInstrument, setSelectedInstrument] = useState<InstrumentId | ''>('');
  const [loadingSymbols, setLoadingSymbols] = useState<boolean>(false);

  // 推进回调 ref：rAF 引擎只认引用稳定的转发通道，实际逻辑每渲染重赋值。
  // 这里不能用 useCallback 包裹：空依赖会捕获首渲的 replayData（null），
  // max 恒为 0 导致播放永远停在索引 0；普通函数每渲染重建，rAF 帧内经
  // advanceRef.current 取到的永远是最新闭包（正是 advanceRef 模式的本意）
  const advanceRef = useRef<(n: number) => void>(() => {});
  const handleAdvance = (n: number) => {
    setCurrentIndex((prev) => {
      const max = (replayData?.klines?.length || 1) - 1;
      return Math.min(prev + n, max);
    });
  };
  advanceRef.current = handleAdvance;

  // 播放控制状态：useReplayClock 提供 isPlaying/speed；进度仍为 currentIndex
  const [currentIndex, setCurrentIndex] = useState<number>(0);
  const { isPlaying, speed, play, pause, setSpeed } = useReplayClock({
    baseIntervalMs: 500,
    onAdvance: (n) => advanceRef.current(n),
  });

  // 视角：多品种回测默认进入全局（组合）视角，单品种只有品种视角
  const [viewMode, setViewMode] = useState<'symbol' | 'portfolio'>('symbol');

  // Segmented 文案，引用仅在语言变化时更新，保持原模块级常量的引用稳定性
  const viewModeOptions = useMemo(
    () => [
      { label: t('backtest_view_symbol'), value: 'symbol', icon: VIEW_MODE_ICONS.symbol },
      { label: t('backtest_view_portfolio'), value: 'portfolio', icon: VIEW_MODE_ICONS.portfolio },
    ],
    [t],
  );

  // 视角切换过渡：统一为整页 Spin 动画，避免 portfolio 数据快到时瞬间替换
  // ponytail: 首次挂载跳过，否则已缓存数据的首屏也会白转 300ms
  const [viewChanging, setViewChanging] = useState(false);
  const firstViewChangeRef = useRef(true);
  useEffect(() => {
    if (firstViewChangeRef.current) {
      firstViewChangeRef.current = false;
      return;
    }
    setViewChanging(true);
    const t = setTimeout(() => setViewChanging(false), 300);
    return () => clearTimeout(t);
  }, [viewMode]);

  // 图表引用：宿主组件句柄（init/dispose 生命周期由 ChartShell 自管）
  const shellRef = useRef<ChartShellHandle>(null);

  // ===== 价格计划对照（spec ④）：叠加计划档位线（signalTag, source='pricePlan'），
  // 与回放 fills 标记（jsonAnnotation）同图对照。开关默认关，不新增请求直到用户打开 =====
  const [planOn, setPlanOn] = useState(false);
  // 参考价 ≈ 回放首根收盘价（区间起点价）。ponytail: 精确口径是回测详情回传固化 ref_price，
  // 当前 /backtests/{id}/replay 详情未带该字段；首根 close 近似已满足对照用途，
  // 升级路径 = replay 详情加 ref_price 后在此直接用
  const planRefPrice = (() => {
    const first = replayData?.klines?.[0];
    const close = Number(first?.close);
    return Number.isFinite(close) && close > 0 ? close : null;
  })();
  const { data: planPreview } = usePricePlan({
    strategyName: planOn ? replayData?.strategy_name ?? null : null,
    params: {},
    refPrice: planRefPrice,
  });

  // 播到最后一根自动暂停（原 playTimer updater 内 handlePause 的等价语义）
  useEffect(() => {
    const total = replayData?.klines?.length || 0;
    if (isPlaying && total > 0 && currentIndex >= total - 1) {
      pause();
    }
  }, [isPlaying, currentIndex, replayData, pause]);

  // B/S 简洁成交标记（决策②）：round-trip 契约 trades 为秒级 timestamp、
  // entry_side 为开仓方向。只画 entry 侧标记，转毫秒后交给 ChartShell 的
  // backtestFills 通道（幂等先清后加）。ponytail: 128x 下逐 bar 全量 filter，
  // 交易数上千时可改二分；当前量级不做
  const currentMs = Number(replayData?.klines?.[currentIndex]?.timestamp) || 0;
  const fillPoints = useMemo<FillPoint[]>(
    () =>
      (replayData?.trades ?? [])
        .filter((trade) => trade.timestamp * 1000 <= currentMs)
        .map((trade) => ({
          timestamp: trade.timestamp * 1000,
          side: (trade.entry_side === 'buy' ? 'buy' : 'sell') as 'buy' | 'sell',
          price: Number(trade.entry_price) || 0,
          quantity: Number(trade.quantity) || 0,
          source: 'backtest' as const,
        })),
    [replayData, currentMs]
  );

  // 回放 K 线频率（唯一项→周期栏只显示、不可切换，决策③）；命名用 interval：
  // vocab-lint 门禁对 K 线频率语境禁用独立词 period（canonical 词即 interval）
  const interval = replayData?.interval || '15m';
  const periodItems = useMemo(() => [{ label: interval, value: interval }], [interval]);

  useEffect(() => {
    const chart = shellRef.current?.getChart();
    if (!chart) return;
    if (viewMode !== 'symbol' || !planOn) {
      clearPricePlanOverlays(chart);
      return;
    }
    // 端点铺满回放区间（toChartKlines 已把 klines 统一为 KLineData 形状）
    drawPricePlanOverlays(chart, planToOverlayLevels(planPreview), toChartKlines(replayData?.klines ?? []));
    // 依赖 viewMode：全局视角下无计划线（B/S 标记只在 symbol 视角喂），切回即恢复
  }, [viewMode, planOn, planPreview, replayData]);

  // 注册语言包（文案经 i18n 求值，语言切换时重新注册；图表 locale 名保持 'zh-CN' 不变）
  useEffect(() => {
    registerLocale('zh-CN', {
      time: t('backtest_locale_time'),
      open: t('backtest_locale_open'),
      high: t('backtest_locale_high'),
      low: t('backtest_locale_low'),
      close: t('backtest_locale_close'),
      volume: t('backtest_locale_volume'),
      change: t('backtest_locale_change'),
      turnover: t('backtest_locale_turnover'),
      second: t('backtest_locale_second'),
      minute: t('backtest_locale_minute'),
      hour: t('backtest_locale_hour'),
      day: t('backtest_locale_day'),
      week: t('backtest_locale_week'),
      month: t('backtest_locale_month'),
      year: t('backtest_locale_year'),
    });
  }, [t]);

  /**
   * 加载货币对列表
   * 后端返回数据结构: { symbols: ["ETH/USDT", "BTC/USDT"], total: 2 }
   * 注意：apiRequest 已经通过响应拦截器返回 data 字段，不需要再访问 .data
   */
  const loadInstruments = async () => {
    if (!backtestId) return;

    setLoadingSymbols(true);
    setError(null);

    try {
      const data = await backtestApi.getBacktestInstruments(backtestId);
      const instrumentIds: InstrumentId[] = data?.instrument_ids || [];
      const formatted: InstrumentInfo[] = instrumentIds.map((instrument_id) => ({
        instrument_id,
        status: 'success',
        message: t('backtest_symbol_success'),
      }));

      setInstruments(formatted);
      setViewMode(instrumentIds.length > 1 ? 'portfolio' : 'symbol');

      if (formatted.length > 0) {
        const preferred = initialInstrument && instrumentIds.includes(initialInstrument)
          ? initialInstrument
          : formatted[0].instrument_id;
        setSelectedInstrument(preferred);
      }
    } catch (err) {
      console.error('加载回测标的列表失败:', err);
      message.error(t('backtest_load_symbols_failed'));
    } finally {
      setLoadingSymbols(false);
    }
  };

  /**
   * 加载回放数据
   * 后端新格式：data 中包含 kline_data, trades, equity_curve, metrics, backtest_config 等
   */
  const loadReplayData = async (instrumentId?: InstrumentId) => {
    if (!backtestId) return;

    setLoading(true);
    setError(null);

    try {
      const response = await backtestApi.getReplayData(backtestId, instrumentId);

      // 后端返回的新格式：response 直接是 data 内容
      // 包含：id, strategy_name, backtest_config, metrics, equity_curve, trades, kline_data, equity_data, status, created_at, metadata
      const data = response;

      // 调试日志
      console.log('[BacktestReplay] 获取回放数据:', {
        kline_data_length: data.kline_data?.length || 0,
        trades_length: data.trades?.length || 0,
        equity_curve_length: data.equity_curve?.length || 0,
        strategy_name: data.strategy_name,
        instrument_id: data.backtest_config?.instrument_id || instrumentId,
        interval: data.backtest_config?.interval,
      });

      // round-trip 契约后端已带 trade_id/symbol entry/exit 全字段，直接透传
      const mappedData = {
        klines: data.kline_data || [],
        trades: data.trades || [],
        equity_curve: data.equity_curve || [],
        strategy_name: data.strategy_name || '',
        backtest_config: data.backtest_config || {},
        factors: data.factors ?? null,
        // 生效保证金回显：仅启用保证金时回放交易表显示「保证金占用」列
        margin_applied: data.margin_applied ?? false,
        margin_specs_effective: data.margin_specs_effective ?? [],
        instrument_id: data.backtest_config?.instrument_id || instrumentId || '',
        interval: data.backtest_config?.interval || '15m',
      };

      setReplayData(mappedData);
    } catch (err) {
      console.error('加载回放数据失败:', err);
      setError(t('backtest_load_replay_failed_retry'));
      message.error(t('backtest_load_replay_failed'));
    } finally {
      setLoading(false);
    }
  };

  /**
   * 处理货币对切换
   */
  const handleInstrumentChange = (value: InstrumentId) => {
    setSelectedInstrument(value);
    handleReset();
    loadReplayData(value);
  };

  const handleTogglePlay = useCallback(() => {
    if (!replayData?.klines?.length) return;
    if (isPlaying) {
      pause();
    } else {
      play();
    }
  }, [replayData, isPlaying, play, pause]);

  // 单步（±1）：先停时钟再推进，语义与行情回放一致
  const handleStep = useCallback(
    (delta: number) => {
      pause();
      setCurrentIndex((prev) => {
        const max = (replayData?.klines?.length || 1) - 1;
        return Math.min(Math.max(prev + delta, 0), max);
      });
    },
    [replayData, pause]
  );

  // 停止并回到开头（原 handleStop；符号切换也复用）
  const handleReset = useCallback(() => {
    pause();
    setCurrentIndex(0);
  }, [pause]);

  // 跳滑块：直接设索引（喂数 effect 消费）
  const handleSeekIndex = useCallback((idx: number) => setCurrentIndex(idx), []);

  // 秒级时间戳 → 已加载 K 线内的最早满足索引（二分；别于行情页同样的 lowerBound）
  const handleSeekTime = useCallback(
    (tsMs: number) => {
      const klines = replayData?.klines ?? [];
      if (klines.length === 0) return;
      let lo = 0;
      let hi = klines.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (Number(klines[mid].timestamp) < tsMs) lo = mid + 1;
        else hi = mid;
      }
      setCurrentIndex(Math.min(lo, klines.length - 1));
    },
    [replayData]
  );

  // 组件挂载时加载货币对列表
  useEffect(() => {
    loadInstruments();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 挂载时一次性初始化
  }, [backtestId]);

  // 货币对列表加载完成后（且处于品种视角）加载回放数据；
  // 从全局视角切回时重新加载，以便重新初始化图表
  useEffect(() => {
    if (viewMode === 'symbol' && selectedInstrument) {
      loadReplayData(selectedInstrument);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 组件函数每渲染重建，补 deps 会重复执行
  }, [viewMode, selectedInstrument]);

  // 数据就绪或游标变化 → 统一喂数四连（refreshData / 本地指标 / 后端指标 / scrollToDataIndex）。
  // viewChanging 进依赖原因同 loadReplayData effect 注释：过渡 Spin 期间容器卸载，
  // 重新挂载后本 effect 随 viewChanging=false 的渲染自然补跑，覆盖首挂喂数
  useEffect(() => {
    if (!replayData || viewMode !== 'symbol' || viewChanging) return;
    if (!shellRef.current?.getChart()) return;
    feedReplayChart(shellRef.current, currentIndex);
  }, [replayData, currentIndex, viewMode, viewChanging]);

  // 切到全局视角：暂停品种时钟；K 线图实例随容器卸载由 ChartShell 自行释放
  useEffect(() => {
    if (viewMode !== 'portfolio') return;
    pause();
  }, [viewMode, pause]);

  // 渲染加载状态：品种列表加载、品种视角下回放数据加载、视角切换过渡统一走整页 Spin
  if (loadingSymbols || (loading && viewMode === 'symbol') || viewChanging) {
    return (
      <PageContainer title={t('backtest_replay')} onBack={handleBack}>
        <div className="flex justify-center items-center py-24">
          <Spin size="large" />
        </div>
      </PageContainer>
    );
  }

  // 渲染错误状态
  if (error && viewMode === 'symbol') {
    return (
      <PageContainer title={t('backtest_replay')} onBack={handleBack}>
        <Alert
          title={t('error')}
          description={error}
          type="error"
          showIcon
        />
      </PageContainer>
    );
  }

  // §5 页头副标只写真实数据：当前品种 · 周期（未加载数据时不渲染）
  const replaySubtitle = [selectedInstrument, replayData?.backtest_config?.interval]
    .filter(Boolean)
    .join(' · ') || undefined;

  return (
    <PageContainer title={t('backtest_replay')} subtitle={replaySubtitle} onBack={handleBack}>
      {instruments.length > 1 && (
        <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 12 }}>
          <Segmented
            value={viewMode}
            onChange={(value) => setViewMode(value as 'symbol' | 'portfolio')}
            options={viewModeOptions}
          />
        </div>
      )}

      {viewMode === 'portfolio' && backtestId ? (
        <PortfolioReplayView
          backtestId={backtestId}
          instrumentIds={instruments.map((item) => item.instrument_id)}
        />
      ) : (
      <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
        <ReplayControlBar
          isPlaying={isPlaying}
          speed={speed}
          totalCount={replayData?.klines?.length || 0}
          currentIndex={currentIndex}
          disabled={!replayData}
          timestampAt={(idx) => Number(replayData?.klines?.[idx]?.timestamp) || 0}
          onSeekTime={handleSeekTime}
          onTogglePlay={handleTogglePlay}
          onStep={handleStep}
          onReset={handleReset}
          onChangeSpeed={setSpeed}
          onSeekIndex={handleSeekIndex}
          actionsSlot={
            // 品种切换与价格计划对照开关是回测视角的会话级控制，置于 Row1 右端
            <Space align="center">
              <StockOutlined style={{ fontSize: 18, color: 'var(--qc-info)' }} />
              <span style={{ fontWeight: 500 }}>{t('symbol')}</span>
              <Select
                value={selectedInstrument}
                onChange={handleInstrumentChange}
                style={{ width: 230 }}
                disabled={loadingSymbols || instruments.length === 0}
                loading={loadingSymbols}
                placeholder={t('select_symbol_placeholder')}
                suffixIcon={<StockOutlined />}
              >
                {instruments.map((item) => (
                  <Option key={item.instrument_id} value={item.instrument_id}>
                    {item.instrument_id}
                  </Option>
                ))}
              </Select>
              {/* 价格计划对照开关（spec ④）：叠加计划档位线与回放实际成交对照 */}
              <Tooltip title={t('pricePlan.chart_replay_switch_tooltip')}>
                <span style={{ display: 'inline-flex', alignItems: 'center' }}>
                  <Switch size="small" checked={planOn} onChange={setPlanOn} />
                </span>
              </Tooltip>
            </Space>
          }
        />

        {/* 图表区域：ChartShell 宿主（周期栏唯一项→只显示不可切换） */}
        <Card styles={{ body: { padding: 0, height: '600px' } }} className="qc-card replay-chart-card">
          <ChartShell
            ref={shellRef}
            chartId="backtest-replay-kline"
            symbol={{
              // 图表宿主消费 raw 行情代码；身份提交与筛选仍使用完整 instrument_id。
              code: instrumentIdToRawSymbol(replayData?.instrument_id || selectedInstrument || ''),
              name: selectedInstrument || replayData?.instrument_id,
            }}
            periods={periodItems}
            currentPeriod={interval}
            onChangePeriod={() => {}} // 决策③：回测回放的周期在会话创建时已定，栏位只读
            getBars={() => toChartKlines((replayData?.klines ?? []).slice(0, currentIndex + 1))}
            drawingBarLocked
            indicatorScope="all"
            showAlerts={false}
            backtestFills={fillPoints}
          />
        </Card>

        {/* 共享资金池提示：品种视角的权益/成交取自共享账户口径，需明确标注（仅共享模式出现） */}
        {replayData?.backtest_config?.capital_mode === 'shared' && (
          <Alert
            type="info"
            showIcon
            title={t('backtest_shared_equity_title')}
            description={t('backtest_shared_equity_desc')}
          />
        )}

        {/* 因子快照：随播放时刻对齐显示当前因子值与信号（无因子数据的回测不渲染） */}
        <FactorSnapshot factors={replayData?.factors} currentMs={currentMs} />

        {/* 交易详情表格 - 使用 TradeTable 组件，根据播放进度动态显示 */}
        {replayData && (
          <Card size="small" title={t('backtest_trade_details')} className="qc-card">
            {(() => {
              // 根据当前播放进度过滤交易
              const currentKline = replayData.klines?.[currentIndex];
              // 回放K线时间与交易时间统一使用毫秒比较
              const currentTime = Number(currentKline?.timestamp) || 0;

              const visibleTrades = (replayData.trades?.filter((trade) => {
                // 回测数据使用 timestamp (秒级)，需要转换为毫秒
                const tradeTime = trade.timestamp ? trade.timestamp * 1000 : 0;
                return tradeTime <= currentTime;
              }) || []) as TradeTableTrade[];
              
              return (
                <>
                  <div style={{ marginBottom: 12 }}>
                    <span className="bt-note">
                      {t('backtest_trade_count_filtered', { visible: visibleTrades.length, total: replayData.trades?.length || 0 })}
                    </span>
                  </div>
                  <TradeTable
                    data={visibleTrades}
                    loading={loading}
                    pagination={true}
                    leverageByInstrument={buildLeverageMap(
                      replayData.margin_applied,
                      replayData.margin_specs_effective
                    )}
                  />
                </>
              );
            })()}
          </Card>
        )}
      </Space>
      )}
    </PageContainer>
  );
};

export default BacktestReplay;
