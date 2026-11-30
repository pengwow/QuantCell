/**
 * 行情回放页：基于历史K线的「时间机器」——只喂给图表已播放的 bar，
 * 指标在截断数组上计算，避免未来函数偷看。
 * 数据按块游标加载（chunk=2000），前进预取 / 回退补块，支持超大历史窗口回放。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { Alert, App, Button, Card, DatePicker, Flex, Form, Input } from 'antd';
import dayjs from 'dayjs';
import type { Dayjs } from 'dayjs';
import type { KLineData } from 'klinecharts';
import { dataApi } from '@/api/dataApi';
import ChartShell, { type ChartShellHandle } from '@/components/chart/ChartShell';
import { PERIOD_BAR_ITEMS } from '@/components/chart/chartConstants';
import ReplayControlBar from '@/components/replay/ReplayControlBar';
import PageContainer from '@/components/PageContainer';
import { useReplayClock } from '@/hooks/useReplayClock';
import { feedReplayChart } from '@/utils/feedReplayChart';
import { setPageTitle } from '@/utils/pageTitle';
import { useTranslation } from 'react-i18next';

// 回放配置：分块大小、预取比例、播放节奏（播放间隔一律由此推算）
const REPLAY_CONFIG = {
  chunkSize: 2000, // 每块加载的 bar 数
  prefetchRatio: 0.2, // 播到块尾前该比例处预取下一块；退到块头该比例处向前补块
  baseIntervalMs: 500, // 1x 速度下每根 bar 的间隔
  stepMs: 1000, // 「跳到时间」输入为秒级精度（DatePicker showTime）
};

// 回放偏好（品种 / 周期 / 起始时间），下次进入自动回填
const LAST_KEY = 'qc:market-replay:last';

const formatTs = (ts?: number) => (ts ? dayjs(ts).format('YYYY-MM-DD HH:mm:ss') : '-');

// 周期字符串 → 毫秒（分块请求按相邻块时间衔接需要）
const intervalToMs = (interval: string): number => {
  const m = interval.match(/^(\d+)([mhdwMy])$/);
  if (!m) return 60 * 60 * 1000;
  const n = parseInt(m[1], 10);
  switch (m[2]) {
    case 'm':
      return n * 60_000;
    case 'h':
      return n * 3_600_000;
    case 'd':
      return n * 86_400_000;
    case 'w':
      return n * 7 * 86_400_000;
    case 'M':
      return n * 30 * 86_400_000;
    case 'y':
      return n * 365 * 86_400_000;
    default:
      return 60 * 60 * 1000;
  }
};

// 二分查找第一个 timestamp >= ts 的下标（「跳到时间」用）
const lowerBound = (bars: KLineData[], ts: number): number => {
  let lo = 0;
  let hi = bars.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (bars[mid].timestamp < ts) lo = mid + 1;
    else hi = mid;
  }
  return lo;
};

interface ReplayParams {
  symbol?: string;
  startDate?: Dayjs | null;
}

const KlineReplayPage: React.FC = () => {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const location = useLocation();
  // 行情回放从数据管理页进入，属于详情级页面，返回入口与其他详情页统一
  const navigate = useNavigate();
  const handleBack = useCallback(() => navigate('/data-management'), [navigate]);

  useEffect(() => {
    setPageTitle(t('market_replay') || '行情回放');
  }, [t]);

  const shellRef = useRef<ChartShellHandle>(null);

  // ===== 启动表单 =====
  const [form] = Form.useForm();

  // ===== 会话状态 =====
  const [started, setStarted] = useState(false);
  const [loading, setLoading] = useState(false);
  const [symbol, setSymbol] = useState('BTCUSDT');
  const [klineInterval, setKlineInterval] = useState('1h');
  const [loadError, setLoadError] = useState<string | null>(null);

  // ===== 播放状态 =====
  const [currentIndex, setCurrentIndex] = useState(0);
  const [barsCount, setBarsCount] = useState(0);
  const [atStart, setAtStart] = useState(false); // 左侧已无更早数据
  const [atEnd, setAtEnd] = useState(false); // 右侧已无更多数据

  // ===== 游标引用（播放引擎读 ref，避免闭包过期）=====
  const barsRef = useRef<KLineData[]>([]);
  const indexRef = useRef(0);
  const periodSwitchingRef = useRef(false); // 周期切换防连点：请求在途时忽略周期栏点击
  const chunkLoadingRef = useRef(false);
  const pastExhaustedRef = useRef(false); // 前面（更早）没有数据
  const futureExhaustedRef = useRef(false); // 后面没有更多数据
  const sessionParamsRef = useRef<ReplayParams | null>(null); // 当前会话启动参数，重置用
  const symbolRef = useRef(symbol);
  const intervalRef = useRef(klineInterval);
  const intervalMsRef = useRef(60 * 60 * 1000);

  symbolRef.current = symbol;
  intervalRef.current = klineInterval;
  intervalMsRef.current = intervalToMs(klineInterval);

  // 统一喂数：图表读 barsRef 截断到当前索引。回补/预取会整块前插或追加数据
  // （游标索引随之前后平移），喂数后显式滚动到当前 bar 保证可见区与游标一致
  const feed = useCallback(() => {
    feedReplayChart(shellRef.current, indexRef.current);
  }, []);

  // 拉一块数据：order=asc 从 start 向后取，order=desc 从 end 向前取；后端返回恒为升序
  const fetchChunk = useCallback(
    async (sym: string, per: string, opts: { startMs?: number; endMs?: number }) => {
      const resp = await dataApi.getKlines({
        symbol: sym,
        interval: per,
        limit: REPLAY_CONFIG.chunkSize,
        ...(opts.startMs !== undefined
          ? { start_time: opts.startMs, order: 'asc' }
          : { end_time: opts.endMs, order: 'desc' }),
      });
      const raw = Array.isArray(resp) ? resp : resp.data ?? resp.klines ?? [];
      return raw as KLineData[];
    },
    []
  );

  // 设置当前索引（含进度状态推导），不喂数——由调用方决定是否 feed
  const applyIndex = useCallback((idx: number) => {
    const bars = barsRef.current;
    const clamped = Math.max(0, Math.min(idx, bars.length - 1));
    indexRef.current = clamped;
    setCurrentIndex(clamped);
    setAtStart(clamped === 0 && pastExhaustedRef.current);
  }, []);

  // 向前预取：播到块尾前 prefetchRatio 时加载下一块
  const maybePrefetchNext = useCallback(async () => {
    const bars = barsRef.current;
    if (futureExhaustedRef.current || chunkLoadingRef.current || bars.length === 0) return;
    if (indexRef.current < bars.length - Math.ceil(REPLAY_CONFIG.chunkSize * REPLAY_CONFIG.prefetchRatio))
      return;
    chunkLoadingRef.current = true;
    try {
      const next = await fetchChunk(symbolRef.current, intervalRef.current, {
        startMs: bars[bars.length - 1].timestamp + intervalMsRef.current,
      });
      if (next.length === 0) {
        futureExhaustedRef.current = true;
        setAtEnd(true);
        return;
      }
      barsRef.current = [...bars, ...next];
      setBarsCount(barsRef.current.length);
      if (next.length < REPLAY_CONFIG.chunkSize) {
        futureExhaustedRef.current = true;
        setAtEnd(true);
      }
    } catch (err) {
      // 分块拉取失败不中断播放，只提示；下个预取窗口会重试
      console.error('预取下一块失败:', err);
    } finally {
      chunkLoadingRef.current = false;
    }
  }, [fetchChunk]);

  // 向前补块：退到块头 prefetchRatio 内且更早还有数据时，往前补一块并平移索引。
  // 返回是否真的发生了补块（调用方据此决定喂数时机，避免中途用残缺数据刷图闪烁）
  const maybeFillPast = useCallback(async (): Promise<boolean> => {
    const bars = barsRef.current;
    if (pastExhaustedRef.current || chunkLoadingRef.current || bars.length === 0) return false;
    if (indexRef.current >= Math.ceil(REPLAY_CONFIG.chunkSize * REPLAY_CONFIG.prefetchRatio)) return false;
    chunkLoadingRef.current = true;
    try {
      const prev = await fetchChunk(symbolRef.current, intervalRef.current, {
        endMs: bars[0].timestamp - 1,
      });
      if (prev.length === 0) {
        pastExhaustedRef.current = true;
        setAtStart(true);
        return false;
      }
      barsRef.current = [...prev, ...bars];
      indexRef.current += prev.length;
      setCurrentIndex(indexRef.current);
      setBarsCount(barsRef.current.length);
      if (prev.length < REPLAY_CONFIG.chunkSize) {
        pastExhaustedRef.current = true;
        setAtStart(true);
      }
      feed(); // 前插完成：窗口起点变了，必须重新喂数刷新图表
      return true;
    } catch (err) {
      console.error('补历史块失败:', err);
      return false;
    } finally {
      chunkLoadingRef.current = false;
    }
  }, [fetchChunk, feed]);

  // 播放时钟：rAF 时间积累器在 hook 内部；变速只改推进速率、不重置位置。
  // onAdvance 经 hook 内部 ref 每渲染转发，此处内联箭头间接引用下文的 advanceBy
  // 是安全的（回调仅在 rAF 帧内执行，届时 advanceBy 已初始化）
  const clock = useReplayClock({
    baseIntervalMs: REPLAY_CONFIG.baseIntervalMs,
    onAdvance: (n) => advanceBy(n),
  });

  // 前进 n 根：clamp、到尽头自动暂停、触发预取
  const advanceBy = useCallback(
    (n: number) => {
      const bars = barsRef.current;
      if (bars.length === 0) return;
      const target = indexRef.current + n;
      if (n > 0 && target >= bars.length - 1) {
        applyIndex(bars.length - 1);
        if (futureExhaustedRef.current) {
          clock.pause();
        } else {
          void maybePrefetchNext();
        }
        // 边界分支也要喂数：尽头自动暂停后不会再有后续帧进来刷图，漏 feed 会让
        // 末根 bar 永不上屏；预取在途期间索引不变，重复喂数是幂等的
        feed();
        return;
      }
      applyIndex(target);
      if (n > 0) {
        void maybePrefetchNext();
      } else {
        void maybeFillPast(); // 后退到块头附近时向前补块
      }
      feed();
    },
    [applyIndex, clock.pause, feed, maybeFillPast, maybePrefetchNext]
  );

  const handleStep = useCallback(
    (delta: number) => {
      clock.pause();
      advanceBy(delta);
    },
    [advanceBy, clock.pause]
  );

  const handleTogglePlay = useCallback(() => {
    if (barsRef.current.length === 0) return;
    if (clock.isPlaying) {
      clock.pause();
    } else {
      clock.play();
    }
  }, [clock.isPlaying, clock.pause, clock.play]);

  const handleSeekIndex = useCallback(
    (idx: number) => {
      clock.pause();
      applyIndex(idx);
      // 补块路径由补块完成后的 feed 统一刷新：若此刻立即 feed，补块请求在途时
      // 图表会先用极少数据重建（闪现只剩几根 bar），等补块返回才能恢复
      void maybeFillPast().then((filled) => {
        if (!filled) feed();
      });
    },
    [applyIndex, clock.pause, feed, maybeFillPast]
  );

  // 跳到时间：仅在已加载窗口内定位（窗口数据随播放/预取扩展）
  const handleSeekTime = useCallback(
    (tsMs: number) => {
      const bars = barsRef.current;
      if (bars.length === 0) return;
      if (tsMs < bars[0].timestamp || tsMs > bars[bars.length - 1].timestamp) {
        message.info(
          t('backtest_seek_range_hint', {
            start: formatTs(bars[0].timestamp),
            end: formatTs(bars[bars.length - 1].timestamp),
          })
        );
        return;
      }
      handleSeekIndex(lowerBound(bars, tsMs));
    },
    [handleSeekIndex, message, t]
  );

  // 启动回放：从起始时间起拉第一块；周期取上次偏好/URL 值（进图后顶部可随时切，不再预选）
  const startReplay = useCallback(
    async (p: ReplayParams) => {
      const sym = (p.symbol ?? '').trim();
      const per = intervalRef.current;
      const startDate = p.startDate ?? null;
      if (!sym) {
        message.warning(t('backtest_input_symbol'));
        return;
      }
      if (!startDate) {
        message.warning(t('backtest_select_start_time'));
        return;
      }
      clock.pause();
      setLoading(true);
      setLoadError(null);
      try {
        const startMs = startDate.valueOf();
        const chunk = await fetchChunk(sym, per, { startMs });
        if (chunk.length === 0) {
          setLoadError(t('backtest_no_data_after_start', { start: formatTs(startMs), symbol: sym }));
          return;
        }
        barsRef.current = chunk;
        pastExhaustedRef.current = false;
        futureExhaustedRef.current = chunk.length < REPLAY_CONFIG.chunkSize;
        indexRef.current = 0;
        setCurrentIndex(0);
        setBarsCount(chunk.length);
        setAtStart(false);
        setAtEnd(futureExhaustedRef.current);
        setSymbol(sym);
        setKlineInterval(per);
        setStarted(true);
        sessionParamsRef.current = { symbol: sym, startDate: dayjs(startMs) };
        feed(); // 重置时图表已挂载，重新喂数回到首块状态；首次启动时 shell 未挂载，feed 为 no-op
        // 记住偏好，下次进入自动回填
        try {
          localStorage.setItem(LAST_KEY, JSON.stringify({ symbol: sym, interval: per, startMs }));
        } catch {
          // 隐私模式等写入失败可忽略
        }
      } catch (err) {
        console.error('启动回放失败:', err);
        setLoadError(t('backtest_load_data_failed_retry'));
      } finally {
        setLoading(false);
      }
    },
    [clock.pause, fetchChunk, feed, message, t]
  );

  // 重置回放：用当前会话的启动参数重跑 startReplay——游标回起点、补块/预取扩大的窗口
  // 也一并清空回到干净的首块状态。不禁用：即使停在起点，重置仍有「清窗口」的价值
  const handleResetReplay = useCallback(() => {
    if (sessionParamsRef.current) void startReplay(sessionParamsRef.current);
  }, [startReplay]);

  // 回放中切换周期（无缝衔接）：以「当前播放时刻」为新周期窗口的尾部向后拉一块，
  // 索引移到窗口最后一根——旧 bar 在新数据就位前一直显示，图表无空白，
  // 切换后与原时刻对齐继续播放（同 TradingView 切周期语义），前进/后退均可用
  const handleChangePeriod = useCallback(
    async (next: string) => {
      if (!started) {
        setKlineInterval(next);
        return;
      }
      if (next === intervalRef.current || periodSwitchingRef.current) return;
      const wasPlaying = clock.isPlaying;
      clock.pause();
      const bars = barsRef.current;
      if (bars.length === 0) {
        setKlineInterval(next);
        return;
      }
      periodSwitchingRef.current = true;
      try {
        const chunk = await fetchChunk(symbolRef.current, next, {
          endMs: bars[indexRef.current].timestamp,
        });
        if (chunk.length === 0) {
          message.warning(t('backtest_no_data_before_time', { symbol: symbolRef.current, interval: next }));
          return;
        }
        barsRef.current = chunk;
        pastExhaustedRef.current = chunk.length < REPLAY_CONFIG.chunkSize;
        // 新窗口尾部是「当前时刻」，其后是否还有数据由预取判定
        futureExhaustedRef.current = false;
        indexRef.current = chunk.length - 1;
        setCurrentIndex(chunk.length - 1);
        setBarsCount(chunk.length);
        setAtStart(pastExhaustedRef.current);
        setAtEnd(false);
        setKlineInterval(next);
        feed();
        if (wasPlaying) clock.play(); // 播放中切换 → 数据就位后无缝继续
      } catch (err) {
        console.error('切换周期失败:', err);
        message.error(t('backtest_change_period_failed'));
      } finally {
        periodSwitchingRef.current = false;
      }
    },
    [clock.isPlaying, clock.pause, clock.play, fetchChunk, feed, message, started, t]
  );

  // 表单初始值：URL 参数 > 本地偏好 > 默认
  useEffect(() => {
    const qs = new URLSearchParams(location.search);
    let last: { symbol?: string; interval?: string; startMs?: number } | null = null;
    try {
      last = JSON.parse(localStorage.getItem(LAST_KEY) || 'null');
    } catch {
      last = null;
    }
    const initSymbol = qs.get('symbol') || last?.symbol || 'BTCUSDT';
    const initPeriod = qs.get('interval') || last?.interval || '1h';
    form.setFieldsValue({
      symbol: initSymbol,
      startDate: last?.startMs ? dayjs(last.startMs) : undefined,
    });
    setSymbol(initSymbol);
    setKlineInterval(initPeriod);
    // 仅在挂载时初始化一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <PageContainer title={t('market_replay') || '行情回放'} onBack={handleBack}>
      {!started ? (
        <Card title={t('backtest_launch_replay')} className="qc-card" style={{ maxWidth: 720 }}>
          <Alert
            type="info"
            showIcon
            title={t('backtest_replay_intro')}
            style={{ marginBottom: 16 }}
          />
          {loadError && (
            <Alert type="error" showIcon title={loadError} style={{ marginBottom: 16 }} />
          )}
          <Form
            form={form}
            layout="vertical"
            onFinish={(v) => startReplay({ symbol: v.symbol, startDate: v.startDate })}
          >
            <Form.Item
              name="symbol"
              label={t('backtest_symbol_label')}
              rules={[{ required: true, message: t('backtest_input_symbol_example') }]}
            >
              <Input placeholder="BTCUSDT" allowClear />
            </Form.Item>
            <Form.Item
              name="startDate"
              label={t('backtest_start_time')}
              rules={[{ required: true, message: t('backtest_select_replay_start_time') }]}
            >
              <DatePicker showTime style={{ width: '100%' }} placeholder={t('backtest_start_from_time')} />
            </Form.Item>
            <Button type="primary" htmlType="submit" loading={loading}>
              {t('backtest_start_replay')}
            </Button>
          </Form>
        </Card>
      ) : (
        <Flex
          vertical
          gap={16}
          style={{ display: 'flex', width: '100%', height: 'calc(100vh - 88px)' }}
        >
          {/* 高度 88px = PageContainer 上下内边距 py-4(32) + 标题 h1(32) + mb-6(24)，
              整页恰好占满视口无滚动；图表区 flex:1 自动吃掉剩余高度，底部不留白 */}
          <ReplayControlBar
            isPlaying={clock.isPlaying}
            speed={clock.speed}
            totalCount={barsCount}
            currentIndex={currentIndex}
            // 块感知单步禁用：边界数据耗尽才锁定；块内可继续单步（预取/补块兜底）
            canStepBack={!(atStart && currentIndex === 0)}
            canStepForward={!(atEnd && currentIndex >= barsCount - 1)}
            timestampAt={(idx) => barsRef.current[idx]?.timestamp ?? 0}
            onSeekTime={handleSeekTime}
            onTogglePlay={handleTogglePlay}
            onStep={handleStep}
            onReset={handleResetReplay}
            onChangeSpeed={clock.setSpeed}
            onSeekIndex={handleSeekIndex}
          />
          {/* flex:1 替代固定 calc(100vh - 320px)：控制卡高度变化时图表自动吃掉剩余视口，底部无空白带；
              replay-chart-shell 供 ChartPage.css 把图表主体拉到侧边栏边缘而周期栏保持缩进 */}
          <div className="replay-chart-shell" style={{ flex: 1, minHeight: 480 }}>
            <ChartShell
              ref={shellRef}
              chartId="market-replay-k-line"
              symbol={{ code: symbol }}
              periods={PERIOD_BAR_ITEMS}
              currentPeriod={klineInterval}
              onChangePeriod={handleChangePeriod}
              getBars={() => barsRef.current.slice(0, indexRef.current + 1)}
              drawingBarLocked
              indicatorScope="all"
              showAlerts={false}
              loading={false}
              error={loadError}
            />
          </div>
        </Flex>
      )}
    </PageContainer>
  );
};

export default KlineReplayPage;
