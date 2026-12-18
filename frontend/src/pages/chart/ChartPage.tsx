import { useEffect, useRef, useState, useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import { Button, Card, Input, Modal, Segmented, Spin, App } from 'antd';
import type { KLineData } from 'klinecharts';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { dataApi, type InstrumentItem } from '../../api/dataApi';
import { archiveApi } from '../../api/archiveApi';
import { backtestApi, exchangeApi } from '../../api';
import ChartShell, { type ChartShellHandle } from '../../components/chart/ChartShell';
import * as realtimeApi from '../../api/realtimeApi';
import RealtimeToggleButton from '../../components/RealtimeToggleButton';
import TokenDisplay from '../../components/TokenDisplay';
import PageContainer from '../../components/PageContainer';
import { PERIOD_BAR_ITEMS, formatBarDate, formatUtcBarTime } from '../../components/chart/chartConstants';
import {
  CHART_ASSET_OPTIONS,
  CHART_EXCHANGE_OPTIONS,
  DAILY_PERIOD_ITEMS,
  DEFAULT_CHART_EXCHANGE,
  chartTimeZone,
  chartVenueMatchesExchange,
  inferChartExchange,
  normalizeChartExchange,
  parseChartAsset,
  type ChartAssetClass,
} from './chartAssets';
import { OrderBookPanel } from '../../components/chart/orderbook/OrderBookPanel';
import { TradeTape } from '../../components/chart/orderbook/TradeTape';
import type { FillPoint } from '../../components/chart/orderbook/fillMarkers';
import type { DepthProfileSnapshot } from '../../components/chart/orderbook/depthOverlay';
import wsService from '../../services/websocketService';
import {
  loadChartPrefs,
  saveUiPrefs,
  saveOrderbookPrefs,
  getOrderbookPrefsSnapshot,
  type ChartAssetPrefs,
  type OrderbookPrefs,
} from '../../services/chartPreferences';
import { setPageTitle } from '@/utils/pageTitle';
// 搜索弹窗的样式类（symbol-search-results 等）定义在此文件中
import './ChartPage.css';

interface Symbol {
  code: string;
  name: string;
  exchange?: string;
  base?: string;
  /** 缺省 crypto；ST/FU 的 code 是完整 instrument_id（如 600519.XSHG / IH2512.CFFEX） */
  assetClass?: ChartAssetClass;
  /** 交易所代码（A 股 XSHG/XSHE，期货 CFFEX/SHFE/DCE/CZCE/INE/GFEX，美股 XNYS/XNAS） */
  venue?: string;
  rawSymbol?: string;
  rawName?: string;
  status?: InstrumentItem['status'];
}

// 商品条目（后端 /data/products 返回的字段）
interface ProductItem {
  symbol: string;
  name?: string;
  exchange?: string;
  base?: string;
  [key: string]: unknown;
}

// 实时行情K线（交易所推送格式，o/h/l/c/v 为字符串）
interface RealtimeKline {
  t: number;
  s?: number | string;
  i?: number | string;
  o: string;
  h: string;
  l: string;
  c: string;
  v: string;
  [key: string]: unknown;
}

// 实时推送消息，data 可能多层嵌套
interface RealtimeMessage {
  k?: RealtimeKline;
  data?: unknown;
  [key: string]: unknown;
}

// 判断对象是否为实时K线（具备关键字段 t/o/c）
const isRealtimeKline = (value: unknown): value is RealtimeKline => {
  if (value === null || typeof value !== 'object') return false;
  const node = value as Record<string, unknown>;
  return typeof node.t === 'number' && typeof node.o === 'string' && typeof node.c === 'string';
};

// 从实时消息中解析K线，兼容多层 data 嵌套（保持原有 3 层解析逻辑）
const extractRealtimeKline = (message: unknown): RealtimeKline | null => {
  let current: unknown = message;
  for (let depth = 0; depth < 3; depth++) {
    if (!current || typeof current !== 'object') return null;
    const node = current as RealtimeMessage;
    if (node.k) return node.k;
    if (isRealtimeKline(node)) return node;
    current = node.data;
  }
  return null;
};

// 实时数据更新配置
const REALTIME_UPDATE_CONFIG = {
  throttleInterval: 100,
  maxVisibleBars: 200,
  batchThreshold: 5,
  batchInterval: 200,
};

// 后端 ProductItem -> 前端 Symbol 最小映射（历史口径：缺省 name 用 symbol 兜底）
const toSymbols = (list: ProductItem[]): Symbol[] =>
  list.map((item: ProductItem) => ({
    code: item.symbol,
    name: item.name || item.symbol,
    exchange: item.exchange,
    base: item.base,
    assetClass: 'crypto',
    venue: item.exchange?.toUpperCase(),
    rawSymbol: item.symbol,
    rawName: item.name,
  }));

// /data/instruments 条目 → 图表品种；完整 instrument_id 是对 ST/FU K 线接口唯一有效的 code
const instrumentToSymbol = (item: InstrumentItem): Symbol => {
  const rawName = item.name || item.raw_symbol;
  return {
    code: item.instrument_id,
    name: rawName && rawName !== item.raw_symbol ? `${rawName} ${item.raw_symbol}` : item.raw_symbol,
    exchange: item.venue,
    venue: item.venue,
    base: item.asset_class === 'stock' ? 'S' : 'F',
    assetClass: item.asset_class === 'futures' ? 'futures' : 'stock',
    rawSymbol: item.raw_symbol,
    rawName,
    status: item.status,
  };
};

// 恢复偏好/搜索落点：按 instrument_id 精确取目录条目（含交易所与中文名）
const fetchInstrumentSymbol = async (asset: 'stock' | 'futures', code: string): Promise<Symbol | null> => {
  try {
    const response = await dataApi.getInstruments({ asset_class: asset, instrument_ids: code, limit: 5 });
    const hit = (response?.items ?? []).find(item => item.instrument_id === code);
    return hit ? instrumentToSymbol(hit) : null;
  } catch {
    return null;
  }
};

// 归档里有本地日线、目录里却查不到的标的（例：到期的 IH2512.CFFEX）也能拼出最小可用品种
const localSymbolFallback = (asset: 'stock' | 'futures', id: string): Symbol => ({
  code: id,
  name: id,
  base: asset === 'stock' ? 'S' : 'F',
  assetClass: asset,
  venue: id.includes('.') ? id.split('.').pop() : undefined,
  rawSymbol: id.split('.')[0],
});

// 本地归档里确有 1d 文件的 instrument_id（含到期/停牌标的）；只保留当前交易所的标的
const fetchLocalSymbolIds = async (asset: 'stock' | 'futures', exchange: string): Promise<string[]> => {
  try {
    if (asset === 'futures') {
      const res = await archiveApi.listSymbols('kline', 'futures', '1d', 'futures');
      const suffix = `.${exchange.toUpperCase()}`;
      return (res?.symbols ?? []).filter(id => id.toUpperCase().endsWith(suffix));
    }
    const market = exchange === 'us' ? 'us' : 'cn_a';
    const res = await archiveApi.listSymbols('kline', market, '1d', 'stock');
    return (res?.symbols ?? []).filter(id => chartVenueMatchesExchange('stock', exchange, id.split('.').pop()));
  } catch {
    return [];
  }
};

// 首次进入 ST/FU：从归档清单里挑第一个本地确有日线的 instrument_id（含到期/停牌标的），避免空图开局
const fetchFirstAvailableSymbol = async (
  asset: 'stock' | 'futures',
  exchange: string,
  knownIds?: string[],
): Promise<Symbol | null> => {
  try {
    const ids = knownIds ?? await fetchLocalSymbolIds(asset, exchange);
    for (const id of ids.slice(0, 3)) {
      const symbol = await fetchInstrumentSymbol(asset, id);
      if (symbol) return symbol;
    }
    if (ids[0]) return localSymbolFallback(asset, ids[0]);
  } catch (error) {
    console.warn('[ChartPage] 查询本地日线标的失败:', error);
  }
  return null;
};

// 该交易所在本地没有日线时，用目录第一只活跃标的占位：至少让页头/空态对应当前交易所，并可继续搜索
const fetchFirstCatalogSymbol = async (asset: 'stock' | 'futures', exchange: string): Promise<Symbol | null> => {
  try {
    let items: InstrumentItem[] = [];
    if (asset === 'stock' && exchange === 'us') {
      // ponytail: 美股目录快照全部是 delisted，先用 AAPL 作无本地数据时的占位；目录状态修复后可改成按 active 取第一条
      const us = await dataApi.getInstruments({ asset_class: 'stock', market: 'us', q: 'AAPL', limit: 1 });
      items = us?.items ?? [];
      if (!items.length) {
        const any = await dataApi.getInstruments({ asset_class: 'stock', market: 'us', limit: 1 });
        items = any?.items ?? [];
      }
    } else {
      const response = asset === 'stock'
        ? await dataApi.getInstruments({ asset_class: 'stock', market: 'cn_a', status: 'active', limit: 1 })
        : await dataApi.getInstruments({ asset_class: 'futures', venue: exchange, status: 'active', limit: 1 });
      items = response?.items ?? [];
    }
    const item = items[0];
    return item ? instrumentToSymbol(item) : null;
  } catch {
    return null;
  }
};

// 页头现价块数据（demo px-box 语义）：价格 = 末根 close，涨跌 = 末根/前根 close - 1
interface PxInfo {
  close: number;
  prevClose: number;
  /** 末根 bar 时间戳（ms epoch，用于 px_tag 的 UTC 时间） */
  ts: number;
}

// 现价块口径（demo 已验证：68412.5/67991-1 = +0.6198%）：数据不足 2 根或 close 非有限数 → null，整块不渲染
const computePxInfo = (bars: KLineData[]): PxInfo | null => {
  if (!bars || bars.length < 2) return null;
  const last = bars[bars.length - 1];
  const prev = bars[bars.length - 2];
  const close = Number(last.close);
  const prevClose = Number(prev.close);
  if (!(close > 0) || !(prevClose > 0)) return null;
  return { close, prevClose, ts: last.timestamp };
};

// px_tag 时间段（OHLC 联动条同用）：ms → UTC "MM-DD HH:mm"，统一走 chartConstants 的 formatUtcBarTime
// （直接读 getUTC* 字段，不动 dayjs 全局 UTC 配置）；页面内沿用旧名少改调用点
const formatUtcTime = formatUtcBarTime;

// 千分位形制与 demo 68,412.5 同构；8 位小数上限兜底低价品种
const pxPriceFmt = new Intl.NumberFormat('en-US', { maximumFractionDigits: 8 });

/**
 * 实时图表页：只负责数据加载、实时订阅队列、品种搜索与系统配置自动连接。
 * 图表实例、指标、画图、周期栏、设置等通用能力全部由共享壳 ChartShell 承载
 * （与行情回放页共用同一壳）。
 */
const ChartPage = () => {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  // /chart 的资产类别由 URL ?asset= 驱动：crypto 缺省（不带参数），非法值回落 crypto
  const assetClass = parseChartAsset(searchParams.get('asset'));
  const isCrypto = assetClass === 'crypto';
  // 供延时回调（实时引擎自动连接）读取最新资产，避免切到 ST/FU 后仍被 crypto 定时器拉起
  const assetClassRef = useRef(assetClass);
  assetClassRef.current = assetClass;

  // 共享壳句柄：数据更新后通过它重新喂数
  const shellRef = useRef<ChartShellHandle>(null);

  // 设置页面标题
  useEffect(() => {
    setPageTitle(t('chart'));
  }, [t]);

  // crypto 可选交易所以服务端支持列表为准；拉取失败沿用内置 Binance/OKX
  useEffect(() => {
    let cancelled = false;
    exchangeApi.getSupportedExchanges()
      .then((response) => {
        if (cancelled) return;
        const list = [...new Set((response?.exchanges ?? []).map(value => String(value).trim().toLowerCase()).filter(Boolean))];
        if (list.length) setCryptoExchanges(list);
      })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, []);

  // 品种和周期状态
  // 深链 ?asset=stock/futures 首次渲染就落到对应资产的占位品种，不先闪一下 BTC
  const [currentSymbol, setCurrentSymbol] = useState<Symbol>(() =>
    assetClass === 'crypto'
      ? { code: 'BTCUSDT', name: 'BTC/USDT', base: 'BTC', assetClass: 'crypto' }
      : { code: '', name: '', base: assetClass === 'stock' ? 'S' : 'F', assetClass },
  );
  // WS 内部品种口径无斜杠（如 ETHUSDT）；currentSymbol.code 来自品种列表，可能带斜杠（ETH/USDT）。
  // 引擎频道订阅与 depth/trades 过滤必须用无斜杠口径，否则永远匹配不上（TradeTape 曾因此恒空态）
  const wsSymbol = currentSymbol.code.replace('/', '');
  // 交易所没有可用标的时为占位空 symbol：不能拿空串去发深度/成交流/回测等 crypto 专属请求
  const hasSymbol = currentSymbol.code !== '';
  // 供 processBatchUpdate 等稳定回调读取当前品种（避免 useCallback 依赖抖动引起下游订阅重建）
  const wsSymbolRef = useRef(wsSymbol);
  wsSymbolRef.current = wsSymbol;
  const [currentPeriod, setCurrentPeriod] = useState(assetClass === 'crypto' ? '1h' : '1d');

  // 加载状态
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 资产/交易所初始化中（校验偏好、找目录/本地有数据的标的）：完成前不发 K 线请求，避免拿旧标的/错交易所取数
  const [assetSymbolLoading, setAssetSymbolLoading] = useState(true);
  const [prefsLoaded, setPrefsLoaded] = useState(false);
  // 交易所选择按资产隔离：crypto=Binance/OKX，stock=cn_a/us，futures=六所；crypto 选项以服务端支持列表为准
  const [exchangeByAsset, setExchangeByAsset] = useState<Record<ChartAssetClass, string>>(() => ({ ...DEFAULT_CHART_EXCHANGE }));
  const [cryptoExchanges, setCryptoExchanges] = useState<string[]>(() => CHART_EXCHANGE_OPTIONS.crypto.map(option => option.value));
  const activeExchange = exchangeByAsset[assetClass] ?? DEFAULT_CHART_EXCHANGE[assetClass];
  const [barsLoaded, setBarsLoaded] = useState(false);
  const [barCount, setBarCount] = useState(0);

  // 搜索弹窗状态
  const [searchVisible, setSearchVisible] = useState(false);
  const [searchKeyword, setSearchKeyword] = useState('');
  const [searchResults, setSearchResults] = useState<Symbol[]>([]);
  const [searchLoading, setSearchLoading] = useState(false);
  // 搜索请求序号：旧资产/旧关键词的慢响应不得覆盖当前结果
  const searchReqRef = useRef(0);

  // 实时数据状态：realtimeActive 是「引擎就绪」信号（RealtimeToggleButton 完成启动/连接后才回调 true），
  // 引擎频道的订阅必须等它就位，否则页面加载早期必报「订阅失败」
  const [realtimeActive, setIsRealtimeActive] = useState(false);
  const [systemConfig, setSystemConfig] = useState({
    realtime_enabled: false,
    data_mode: 'cache' as 'realtime' | 'cache',
  });

  // 实时数据引用
  const realtimeDataQueueRef = useRef<unknown[]>([]);
  const lastUpdateTimeRef = useRef<number>(0);
  const batchUpdateTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const klineDataRef = useRef<KLineData[]>([]);
  // K线请求序号：品种/周期切换并发拉取时，只有最后一次请求允许写回 klineDataRef（防旧响应盖新图）
  const klineReqSeqRef = useRef(0);
  // 页头现价块（右上「标的 · 时间 UTC 收盘 + 价格 + 涨跌」）：ref 不触发渲染，用该 state 承载数据变化
  const [pxInfo, setPxInfo] = useState<PxInfo | null>(null);

  // 分资产记忆交易所/标的/周期（byAsset）：ST/FU 与 crypto 各自独立，旧 symbol/interval 字段继续保留兼容
  const byAssetRef = useRef<Partial<Record<ChartAssetClass, ChartAssetPrefs>>>({});
  const persistAssetPrefs = useCallback((asset: ChartAssetClass, patch: ChartAssetPrefs) => {
    const prev = byAssetRef.current[asset] ?? {};
    const next: ChartAssetPrefs = { ...prev, ...patch };
    const exchange = patch.exchange ?? prev.exchange ?? DEFAULT_CHART_EXCHANGE[asset];
    // 只切交易所时不把上一个交易所的 symbol 留给新交易所；若该交易所有历史选择则恢复它
    if (patch.exchange && !patch.symbol) {
      next.symbol = next.symbolsByExchange?.[exchange];
      if (next.symbol === undefined) delete next.symbol;
    }
    if (patch.symbol) {
      next.symbolsByExchange = { ...(prev.symbolsByExchange ?? {}), [exchange]: patch.symbol };
    }
    byAssetRef.current = { ...byAssetRef.current, [asset]: next };
    saveUiPrefs({ byAsset: byAssetRef.current });
  }, []);

  // 加载K线数据：拿到数据后由壳统一喂数（内部重新 setDataLoader + resize）
  const loadKlineData = useCallback(async () => {
    if (!prefsLoaded || assetSymbolLoading) return;
    // 资产切换过渡期：currentSymbol 仍可能是上一资产，绝不混发请求
    if ((currentSymbol.assetClass ?? 'crypto') !== assetClass) return;
    if (!currentSymbol.code) {
      setLoading(false);
      return;
    }
    const seq = ++klineReqSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      // crypto 保持原多周期请求；ST/FU 只发日线（后端 stock 分支会忽略 interval，前端只发 1d）
      const data = isCrypto
        ? await dataApi.getKlines({
            symbol: currentSymbol.code,
            interval: currentPeriod,
            limit: 500,
            venue: activeExchange.toUpperCase(),
          })
        : await dataApi.getKlines({
            symbol: currentSymbol.code,
            interval: '1d',
            limit: 500,
            market_type: assetClass,
          });

      // 竞态守卫：慢的旧请求返回时直接丢弃，否则旧品种数据会覆盖新品种图表
      if (seq !== klineReqSeqRef.current) return;

      // API 返回的数据已经是正确的格式，直接使用
      if (data && Array.isArray(data)) {
        // types/data 的 KlineData 与 klinecharts KLineData 字段一致（后者多 volume?/turnover? 可选字段与索引签名），此处做受控断言
        klineDataRef.current = data as unknown as KLineData[];
        shellRef.current?.refreshData();
        setPxInfo(computePxInfo(klineDataRef.current));
        setBarCount(klineDataRef.current.length);
        setBarsLoaded(true);
      }
    } catch (error) {
      // 过时请求的失败同样静默丢弃，避免已被取代的旧请求误报错误
      if (seq !== klineReqSeqRef.current) return;
      setError('加载K线数据失败');
      message.error('加载K线数据失败');
      console.error('加载K线数据失败:', error);
    } finally {
      if (seq === klineReqSeqRef.current) setLoading(false);
    }
  }, [currentSymbol, currentPeriod, message, assetClass, isCrypto, activeExchange, prefsLoaded, assetSymbolLoading]);

  // 当品种或周期变化时重新加载数据（setSymbol/setPeriod 由壳内部响应 props 变化完成）
  useEffect(() => {
    void loadKlineData();
  }, [loadKlineData]);

  // 切品种/周期即清现价块：旧 close 属旧数据，新数据到位前不得闪现（到位后由 loadKlineData 重设）
  useEffect(() => {
    setPxInfo(null);
  }, [currentSymbol.code, currentPeriod]);

  // 组件挂载时读取图表偏好：byAsset 统一分资产；旧 symbol/interval 只回退为 crypto
  useEffect(() => {
    let cancelled = false;
    loadChartPrefs().then(({ uiPrefs }) => {
      if (cancelled) return;
      const byAsset: Partial<Record<ChartAssetClass, ChartAssetPrefs>> = { ...(uiPrefs.byAsset ?? {}) };
      if (!byAsset.crypto && (uiPrefs.symbol || uiPrefs.interval)) {
        byAsset.crypto = { symbol: uiPrefs.symbol, interval: uiPrefs.interval };
      }
      const exchanges: Record<ChartAssetClass, string> = { ...DEFAULT_CHART_EXCHANGE };
      (['crypto', 'stock', 'futures'] as const).forEach((asset) => {
        const entry: ChartAssetPrefs = { ...(byAsset[asset] ?? {}) };
        const exchange = normalizeChartExchange(asset, entry.exchange ?? inferChartExchange(asset, entry.symbol));
        entry.exchange = exchange;
        // 旧偏好只有 symbol 没有 exchange：补上推断出的交易所，并写入该交易所的标的记忆
        if (entry.symbol) entry.symbolsByExchange = { ...(entry.symbolsByExchange ?? {}), [exchange]: entry.symbol };
        byAsset[asset] = entry;
        exchanges[asset] = exchange;
      });
      byAssetRef.current = byAsset;
      setExchangeByAsset(exchanges);
      setPrefsLoaded(true);
    });
    return () => { cancelled = true; };
  }, []);

  // 偏好载入后 / 资产或交易所切换时初始化当前资产：crypto 按交易所取目录品种；ST/FU 只走到该交易所本地有日线的 instrument_id
  useEffect(() => {
    if (!prefsLoaded) return;
    let cancelled = false;
    const asset = assetClass;
    const exchange = activeExchange;
    const saved = byAssetRef.current[asset];
    const savedSymbol = saved?.symbolsByExchange?.[exchange]
      ?? (saved?.exchange === exchange ? saved.symbol : undefined);

    // 清空上一种资产的图/现价（先作废旧响应，再由新数据请求填回）
    klineDataRef.current = [];
    klineReqSeqRef.current += 1;
    setPxInfo(null);
    setBarCount(0);
    setBarsLoaded(false);
    setError(null);
    setAssetSymbolLoading(true);

    if (asset === 'crypto') {
      const interval = saved?.interval && PERIOD_BAR_ITEMS.some(p => p.value === saved.interval) ? saved.interval : '1h';
      const settle = (nextSymbol: Symbol | null) => {
        if (cancelled) return;
        setCurrentPeriod(interval);
        setCurrentSymbol(nextSymbol ?? { code: '', name: '', base: 'BTC', assetClass: 'crypto' });
        setAssetSymbolLoading(false);
        // 没命中该交易所品种时只记交易所/周期，不用空标的覆盖其他交易所的历史选择
        persistAssetPrefs('crypto', nextSymbol
          ? { symbol: nextSymbol.code, interval, exchange }
          : { interval, exchange });
      };
      void (async () => {
        try {
          if (savedSymbol) {
            const response = await dataApi.getProducts({ filter: savedSymbol, exchange, limit: 20 });
            const productsList = (response?.products || []) as unknown as ProductItem[];
            const hit = toSymbols(productsList).find(p => p.code === savedSymbol && chartVenueMatchesExchange('crypto', exchange, p.venue));
            if (cancelled) return;
            if (hit) {
              settle(hit);
              return;
            }
          }
          // 无保存标的/保存标的已不在该交易所：取该交易所目录的第一只品种（Binance 即 BTC/USDT）
          const response = await dataApi.getProducts({ exchange, limit: 1 });
          const first = toSymbols((response?.products || []) as unknown as ProductItem[])
            .find(p => chartVenueMatchesExchange('crypto', exchange, p.venue));
          if (cancelled) return;
          settle(first ?? null);
        } catch {
          // 目录拉取失败时不能把另一个交易所的旧 symbol 当作本交易所数据展示；保留旧偏好，本次空态
          settle(null);
        }
      })();
      return () => { cancelled = true; };
    }

    void (async () => {
      // 只恢复当前交易所本地确实还有日线的保存标的；无数据标的不记忆，避免重进资产后落在空图里找不到回来的路
      const localIds = await fetchLocalSymbolIds(asset, exchange);
      let symbol: Symbol | null = null;
      let hasLocalData = false;
      if (savedSymbol && localIds.includes(savedSymbol)) {
        symbol = await fetchInstrumentSymbol(asset, savedSymbol) ?? localSymbolFallback(asset, savedSymbol);
        hasLocalData = true;
      }
      if (!symbol) {
        symbol = await fetchFirstAvailableSymbol(asset, exchange, localIds);
        hasLocalData = !!symbol;
      }
      // 该交易所没有本地日线时，用目录第一只活跃标的占位，空态文案才能显示真正选中的标的
      if (!symbol) symbol = await fetchFirstCatalogSymbol(asset, exchange);
      if (cancelled) return;
      setCurrentPeriod('1d');
      setCurrentSymbol(symbol ?? { code: '', name: '', assetClass: asset, base: asset === 'stock' ? 'S' : 'F' });
      setAssetSymbolLoading(false);
      if (hasLocalData && symbol) {
        persistAssetPrefs(asset, { symbol: symbol.code, interval: '1d', exchange });
      } else {
        // 目录占位不代表本地有日线：只记交易所/周期，不覆盖该交易所上次选的本地标的
        persistAssetPrefs(asset, { interval: '1d', exchange });
      }
    })();
    return () => { cancelled = true; };
  }, [assetClass, activeExchange, prefsLoaded, persistAssetPrefs]);

  // 组件挂载时获取系统配置并自动连接实时引擎
  useEffect(() => {
    const fetchSystemConfig = async () => {
      try {
        const config = await realtimeApi.getRealtimeConfig();
        if (config) {
          setSystemConfig({
            realtime_enabled: config.realtime_enabled,
            data_mode: config.data_mode,
          });

          // 如果系统配置启用了实时引擎，自动启动
          if (config.realtime_enabled) {
            console.log('[ChartPage] 系统配置启用了实时引擎，自动连接...');
            setTimeout(() => {
              handleAutoConnect();
            }, 1000);
          }
        }
      } catch (err) {
        console.error('获取系统配置失败:', err);
      }
    };
    fetchSystemConfig();
  }, []);

  // 自动连接实时引擎
  const handleAutoConnect = async () => {
    if (assetClassRef.current !== 'crypto') return;
    try {
      console.log('[ChartPage] 自动连接实时引擎...');

      // 1. 检查实时引擎状态
      const status = await realtimeApi.getRealtimeStatus();
      console.log('[ChartPage] 引擎状态:', status);

      // 2. 如果引擎未运行，启动引擎
      if (status.status !== 'running') {
        console.log('[ChartPage] 引擎未运行，启动引擎...');
        const startResult = await realtimeApi.startRealtimeEngine();
        if (!startResult.success) {
          console.error('[ChartPage] 启动引擎失败');
          return;
        }
      }

      // 3. 连接交易所
      if (!status.connected) {
        console.log('[ChartPage] 连接交易所...');
        const connectResult = await realtimeApi.connectExchange();
        if (!connectResult.success) {
          console.error('[ChartPage] 连接交易所失败');
          return;
        }
      }

      console.log('[ChartPage] 实时引擎自动连接成功');
    } catch (error) {
      console.error('[ChartPage] 自动连接实时引擎失败:', error);
    }
  };

  // ========== 订单簿 / 深度轮廓 / 成交流水接线（设置开关 + WS 订阅 + 回测成交标记） ==========

  // 订单簿面板/深度轮廓/成交流水偏好：挂载后从后端一次性回放
  const [orderbookPrefs, setOrderbookPrefs] = useState<OrderbookPrefs | null>(null);
  const [depthData, setDepthData] = useState<DepthProfileSnapshot | null>(null);
  const [backtestFills, setBacktestFills] = useState<FillPoint[]>([]);
  const [backtestOptions, setBacktestOptions] = useState<{ label: string; value: string }[]>([]);
  // WS 连接标记：动态 topic 订阅在断线重连后不会自动恢复，用它作为订阅 effect 的依赖触发重订阅
  const [wsConnected, setWsConnected] = useState(wsService.getConnected());

  useEffect(() => {
    let cancelled = false;
    loadChartPrefs().then(() => {
      if (!cancelled) setOrderbookPrefs(getOrderbookPrefsSnapshot());
    });
    return () => { cancelled = true; };
  }, []);

  // 设置弹窗的偏好更新：patch 为「顶层键完整值」粒度（见 ChartSettingModal 各 onChange），
  // 浅合并单步 setState 即可，落库复用 saveOrderbookPrefs 的 800ms 防抖（弹窗仅在偏好非空时打开，
  // prev 兜底取当前快照防载入竞态）
  const updateOrderbookPrefs = useCallback((patch: Partial<OrderbookPrefs>) => {
    setOrderbookPrefs((prev) => ({ ...(prev ?? getOrderbookPrefsSnapshot()), ...patch }));
    saveOrderbookPrefs(patch);
  }, []);

  useEffect(() => {
    const onConnectionChange = (connected: boolean) => setWsConnected(connected);
    wsService.onConnectionChange(onConnectionChange);
    return () => wsService.offConnectionChange(onConnectionChange);
  }, []);

  // 盘口深度/成交流水的喂流需求：面板或深度轮廓开 → 交易所 depth20 引擎频道 + 'depth' 广播 topic；
  // 成交流水开 → aggTrade 引擎频道 + 'trades' 广播 topic。条件变化/断线重连时对称增删
  // ST/FU 仅本地日线，不接盘口/成交流水（也不订阅 crypto 的 WS topics）
  const needsDepthFeed = isCrypto && hasSymbol && ((orderbookPrefs?.panel ?? false) || (orderbookPrefs?.depthProfile ?? false));
  const needsTradeFeed = isCrypto && hasSymbol && (orderbookPrefs?.tradeTape ?? false);

  // 引擎频道的交易所侧订阅（depth20/aggTrade）：必须等实时引擎就绪（realtimeActive），
  // 提前发起会被 engine.subscribe 拒绝并返回「订阅失败」；与下方 WS 广播 topic 订阅解耦
  useEffect(() => {
    if (!realtimeActive || (!needsDepthFeed && !needsTradeFeed)) return;
    const channels: string[] = [];
    if (needsDepthFeed) {
      // 引擎频道固定 depth20 档快照流，与显示档数（depthLevels）解耦：渲染在前端截取。
      // 必须显式 @100ms：币安部分订单簿流默认 1s 推一条，不带后缀订单簿只有 1Hz
      channels.push(`${wsSymbol}@depth20@100ms`);
    }
    if (needsTradeFeed) {
      channels.push(`${wsSymbol}@aggTrade`);
    }
    realtimeApi.subscribeKlineChannels(channels).catch((e) => {
      console.error('[ChartPage] Failed to subscribe depth/trade engine channels:', e);
    });
    return () => {
      realtimeApi.unsubscribeKlineChannels(channels).catch(() => {});
    };
  }, [realtimeActive, needsDepthFeed, needsTradeFeed, wsSymbol]);

  // WS 广播 topic（depth/trades）由常驻 ws_push 消费者产出，与引擎启动时序无关，仅随 WS 连接触发
  useEffect(() => {
    if (!wsConnected || (!needsDepthFeed && !needsTradeFeed)) return;
    const topics: string[] = [];
    if (needsDepthFeed) {
      topics.push('depth');
    }
    if (needsTradeFeed) {
      topics.push('trades');
    }
    wsService.subscribe(topics);
    return () => {
      wsService.unsubscribe(topics);
    };
  }, [needsDepthFeed, needsTradeFeed, currentSymbol.code, wsConnected]);

  // 深度轮廓数据 listener：仅开关开启时收集；topic 收发由上面的订阅 effect 统一持有
  const depthProfileOn = isCrypto && hasSymbol && (orderbookPrefs?.depthProfile ?? false);
  useEffect(() => {
    if (!depthProfileOn) {
      setDepthData(null); // 关闭时清残快照，避免重开瞬间闪旧数据
      return;
    }
    const handleDepth = (data: unknown) => {
      const snapshot = data as { symbol?: string; bids?: [number, number][]; asks?: [number, number][] } | null;
      if (!snapshot?.bids?.length || !snapshot?.asks?.length) return;
      setDepthData({
        // overlay 按 WS 口径（大写）比对品种，这里统一大写化
        symbol: (snapshot.symbol ?? currentSymbol.code).toUpperCase(),
        bids: snapshot.bids,
        asks: snapshot.asks,
        timestamp: Date.now(),
      });
    };
    wsService.on('depth', handleDepth);
    return () => wsService.off('depth', handleDepth);
  }, [depthProfileOn, currentSymbol.code]);

  // 回测成交点：设置里选定回测任务后按 T9 契约拉 fills_detail（秒级时间戳），
  // 换算毫秒 FillPoint 传给壳画 replay 标记；清空选择 / 品种切换时同步清理
  const backtestFillTaskId = isCrypto && hasSymbol ? (orderbookPrefs?.tradeMarkers?.backtestId ?? null) : null;
  useEffect(() => {
    if (!backtestFillTaskId) {
      setBacktestFills([]);
      return;
    }
    let cancelled = false;
    backtestApi.getBacktestDetail(backtestFillTaskId)
      .then((detail) => {
        if (cancelled) return;
        setBacktestFills((detail.fills_detail ?? []).map((fill) => ({
          timestamp: fill.timestamp * 1000, // fills_detail 秒级 → FillPoint 毫秒
          side: fill.side === 'sell' ? 'sell' : 'buy',
          price: fill.price,
          quantity: fill.quantity,
          source: 'backtest' as const,
        })));
      })
      .catch((e) => {
        console.warn('[ChartPage] Failed to fetch backtest fills:', backtestFillTaskId, e);
        if (!cancelled) setBacktestFills([]);
      });
    return () => { cancelled = true; };
  }, [backtestFillTaskId, currentSymbol.code]);

  // 回测任务下拉（设置弹窗选用）：ponytail 挂载时一次性拉取，新任务需刷新页面 —— 升级路径为打开弹窗时重拉
  useEffect(() => {
    let cancelled = false;
    backtestApi.getBacktestList({ page: 1, page_size: 50 })
      .then((resp) => {
        if (cancelled) return;
        setBacktestOptions((resp.backtests ?? []).map((task) => ({
          label: `${task.strategy_name} ${task.created_at.slice(0, 16).replace('T', ' ')}`,
          value: task.id,
        })));
      })
      .catch((e) => console.warn('[ChartPage] Failed to fetch backtest task list:', e));
    return () => { cancelled = true; };
  }, []);

  // 搜索品种
  const handleSearch = useCallback(async () => {
    const req = ++searchReqRef.current;
    setSearchLoading(true);
    try {
      let results: Symbol[] = [];
      if (assetClass === 'crypto') {
        const response = await dataApi.getProducts({
          filter: searchKeyword || undefined,
          exchange: activeExchange,
          limit: 100,
        });
        // API 返回 { products: [...] } 格式
        // 后端商品对象可能带 name/exchange 等额外字段，用 ProductItem 承载（CryptoSymbol 为前端最小类型）
        results = toSymbols((response?.products || []) as unknown as ProductItem[])
          .filter(p => chartVenueMatchesExchange('crypto', activeExchange, p.venue));
      } else {
        // ST/FU 走统一标的目录：支持中文名/代码搜索，并按当前交易所/市场过滤；code 用完整 instrument_id（带交易所后缀）
        const response = assetClass === 'stock'
          ? await dataApi.getInstruments({
              asset_class: 'stock',
              market: activeExchange === 'us' ? 'us' : 'cn_a',
              q: searchKeyword.trim() || undefined,
              limit: 30,
            })
          : await dataApi.getInstruments({
              asset_class: 'futures',
              venue: activeExchange,
              q: searchKeyword.trim() || undefined,
              limit: 30,
            });
        const matched = (response?.items ?? []).map(instrumentToSymbol)
          .filter(item => chartVenueMatchesExchange(assetClass, activeExchange, item.venue));
        // 目录里没有但本地归档确有日线的标的（如到期的 IH2512.CFFEX）补进结果并置顶；
        // 否则唯一有期货数据的合约搜不到、用户也无从选回
        const localIds = await fetchLocalSymbolIds(assetClass, activeExchange);
        const keyword = searchKeyword.trim().toLowerCase();
        const localMatches = localIds.filter(id => !keyword || id.toLowerCase().includes(keyword));
        const seen = new Set(matched.map(item => item.code));
        const localSymbols: Symbol[] = [];
        for (const id of localMatches.slice(0, 3)) {
          if (seen.has(id)) continue;
          seen.add(id);
          localSymbols.push(await fetchInstrumentSymbol(assetClass, id) ?? localSymbolFallback(assetClass, id));
        }
        results = [...localSymbols, ...matched];
      }
      if (req !== searchReqRef.current) return;
      setSearchResults(results);
    } catch (error) {
      if (req !== searchReqRef.current) return;
      message.error('搜索失败');
      console.error('搜索品种失败:', error);
    } finally {
      if (req === searchReqRef.current) setSearchLoading(false);
    }
  }, [searchKeyword, message, assetClass, activeExchange]);

  // 当搜索弹窗打开时自动搜索
  useEffect(() => {
    if (searchVisible) {
      handleSearch();
    }
  }, [searchVisible, handleSearch]);

  // 当搜索关键词变化时重新搜索
  useEffect(() => {
    if (searchVisible) {
      const timer = setTimeout(() => {
        handleSearch();
      }, 300);
      return () => clearTimeout(timer);
    }
  }, [searchKeyword, searchVisible, handleSearch]);

  // 选择品种
  const handleSelectSymbol = (symbol: Symbol) => {
    // 切品种必须先清空旧 K 线：ChartShell（子组件）的 setSymbol effect 先于本页加载 effect 执行，
    // klinecharts 的 setSymbol 会同步回调 getBars，把 ref 里的旧品种数据快照成新品种的图
    klineDataRef.current = [];
    setBarsLoaded(false);
    setBarCount(0);
    setError(null);
    setPxInfo(null);
    setCurrentSymbol(symbol);
    setSearchVisible(false);
    setSearchKeyword('');
    // ST/FU 固定日线；crypto 保持当前周期
    const interval = assetClass === 'crypto' ? currentPeriod : '1d';
    if (assetClass !== 'crypto' && currentPeriod !== '1d') setCurrentPeriod('1d');
    persistAssetPrefs(assetClass, { symbol: symbol.code, interval, exchange: activeExchange });
  };

  // 空态快捷恢复：直接选回当前交易所第一个本地有日线的标的（600519 / IH2512），不用靠目录搜索碰运气
  const handleUseLocalSymbol = async () => {
    if (isCrypto) return;
    const symbol = await fetchFirstAvailableSymbol(assetClass, activeExchange);
    if (symbol) handleSelectSymbol(symbol);
    else setSearchVisible(true);
  };

  // 切周期与切品种同理：setPeriod 触发的同步 getBars 会把旧周期数据快照成新周期图，先清空
  const handleChangePeriod = useCallback((interval: string) => {
    klineDataRef.current = [];
    setBarsLoaded(false);
    setBarCount(0);
    setCurrentPeriod(interval);
    if (currentSymbol.code) persistAssetPrefs(assetClass, { symbol: currentSymbol.code, interval, exchange: activeExchange });
  }, [assetClass, currentSymbol.code, persistAssetPrefs, activeExchange]);

  // 资产切换：URL ?asset= 是唯一事实源；立即清掉上一资产的图/现价/搜索，再由初始化 effect 重新选标的
  const handleAssetChange = (next: ChartAssetClass) => {
    if (next === assetClass) return;
    const nextParams = new URLSearchParams(searchParams);
    if (next === 'crypto') nextParams.delete('asset');
    else nextParams.set('asset', next);
    setSearchParams(nextParams);

    klineReqSeqRef.current += 1;
    klineDataRef.current = [];
    setLoading(false);
    setAssetSymbolLoading(true);
    setError(null);
    setBarsLoaded(false);
    setBarCount(0);
    setPxInfo(null);
    setSearchVisible(false);
    setSearchKeyword('');
    setSearchResults([]);
    // 先放占位品种，避免 URL 变化到异步初始化完成之间继续显示上一资产的名字/图标
    if (next === 'crypto') {
      setCurrentSymbol({ code: '', name: '', base: 'BTC', assetClass: 'crypto' });
    } else {
      setCurrentPeriod('1d');
      setCurrentSymbol({ code: '', name: '', base: next === 'stock' ? 'S' : 'F', assetClass: next });
    }
    shellRef.current?.refreshData();
  };

  // 交易所切换：偏好按资产隔离；保留搜索弹窗与关键词（搜索 effect 会按新交易所重查），再走同一套初始化选标的
  const handleExchangeChange = (next: string) => {
    if (next === activeExchange) return;
    persistAssetPrefs(assetClass, { exchange: next });
    setExchangeByAsset(prev => ({ ...prev, [assetClass]: next }));
    klineReqSeqRef.current += 1;
    klineDataRef.current = [];
    setLoading(false);
    setAssetSymbolLoading(true);
    setError(null);
    setBarsLoaded(false);
    setBarCount(0);
    setPxInfo(null);
    searchReqRef.current += 1;
    setSearchResults([]);
    if (assetClass === 'crypto') {
      setCurrentSymbol({ code: '', name: '', base: 'BTC', assetClass: 'crypto' });
    } else {
      setCurrentPeriod('1d');
      setCurrentSymbol({ code: '', name: '', base: assetClass === 'stock' ? 'S' : 'F', assetClass });
    }
    shellRef.current?.refreshData();
  };
  // 批量处理实时数据更新
  const processBatchUpdate = useCallback(() => {
    if (realtimeDataQueueRef.current.length === 0) return;

    const queue = realtimeDataQueueRef.current;

    try {
      const currentData = klineDataRef.current || [];

      queue.forEach((data) => {
        // 从实时消息（可能嵌套多层）中解析K线
        const kline = extractRealtimeKline(data);
        if (!kline) {
          return;
        }

        // 品种过滤：切品种瞬间旧订阅的残留推送不得混入新图（消息缺 s 字段时无法判定，放行）
        if (kline.s != null && String(kline.s).toUpperCase() !== wsSymbolRef.current.toUpperCase()) {
          return;
        }

        const bar: KLineData = {
          timestamp: kline.t,
          open: parseFloat(kline.o),
          high: parseFloat(kline.h),
          low: parseFloat(kline.l),
          close: parseFloat(kline.c),
          volume: parseFloat(kline.v),
        };

        const existingIndex = currentData.findIndex(
          (item) => item.timestamp === bar.timestamp
        );

        if (existingIndex >= 0) {
          currentData[existingIndex] = bar;
        } else {
          currentData.push(bar);
        }
      });

      if (currentData.length > REALTIME_UPDATE_CONFIG.maxVisibleBars) {
        const startIndex = currentData.length - REALTIME_UPDATE_CONFIG.maxVisibleBars;
        klineDataRef.current = currentData.slice(startIndex);
      } else {
        klineDataRef.current = currentData;
      }
      setPxInfo(computePxInfo(klineDataRef.current));

      requestAnimationFrame(() => {
        // 数据已在 klineDataRef 更新完毕，通知壳重新喂数（setDataLoader + resize）
        shellRef.current?.refreshData();
      });

      realtimeDataQueueRef.current = [];

      console.log(`[Realtime] 批量更新完成: 处理${queue.length}条, 总计${klineDataRef.current.length}条`);
    } catch (err) {
      console.error('[Realtime] 批量处理数据失败:', err);
    }
  }, []);

  // 处理实时数据更新
  const handleRealtimeData = useCallback((data: unknown) => {
    if (!data) {
      console.warn('[Realtime] 接收到空数据');
      return;
    }

    const now = Date.now();
    const timeSinceLastUpdate = now - lastUpdateTimeRef.current;

    // 从实时消息（可能嵌套多层）中解析K线
    const kline = extractRealtimeKline(data);

    if (kline) {
      console.log(`[Realtime] 收到K线: ${kline.s}@${kline.i}, close=${kline.c}, queue=${realtimeDataQueueRef.current.length + 1}`);
    }

    realtimeDataQueueRef.current.push(data);

    if (timeSinceLastUpdate >= REALTIME_UPDATE_CONFIG.throttleInterval) {
      if (batchUpdateTimerRef.current) {
        clearTimeout(batchUpdateTimerRef.current);
        batchUpdateTimerRef.current = null;
      }

      lastUpdateTimeRef.current = now;
      processBatchUpdate();
    } else {
      if (!batchUpdateTimerRef.current) {
        batchUpdateTimerRef.current = setTimeout(() => {
          lastUpdateTimeRef.current = Date.now();
          processBatchUpdate();
          batchUpdateTimerRef.current = null;
        }, REALTIME_UPDATE_CONFIG.batchInterval);
      }
    }

    if (realtimeDataQueueRef.current.length >= REALTIME_UPDATE_CONFIG.batchThreshold) {
      console.log(`[Realtime] 队列超过阈值 (${REALTIME_UPDATE_CONFIG.batchThreshold})，立即处理`);
      if (batchUpdateTimerRef.current) {
        clearTimeout(batchUpdateTimerRef.current);
        batchUpdateTimerRef.current = null;
      }
      lastUpdateTimeRef.current = now;
      processBatchUpdate();
    }
  }, [processBatchUpdate]);

  // 处理实时状态变化
  const handleRealtimeStatusChange = (isActive: boolean) => {
    setIsRealtimeActive(isActive);
  };

  // 现价块派生：涨跌方向（末根>前根涨 / <前根跌 / 相等中性）；文案正数带 +，0 不带符号
  const pxPct = pxInfo ? (pxInfo.close / pxInfo.prevClose - 1) * 100 : 0;
  const pxUp = pxPct > 0;
  const pxDown = pxPct < 0;

  // ST/FU 日线视图派生：周期只剩 1D、副标本地日线口径、现价标签按交易所时区显示日期
  const periods = isCrypto ? PERIOD_BAR_ITEMS : DAILY_PERIOD_ITEMS;
  const subtitle = isCrypto
    ? t('chart.page.sub', { mode: systemConfig.data_mode })
    : t(assetClass === 'stock' ? 'chart.page.sub_stock' : 'chart.page.sub_futures');
  const pxTimeZone = chartTimeZone(assetClass, currentSymbol.venue);
  const pxTagText = pxInfo
    ? isCrypto
      ? t('chart.page.px_tag', { symbol: currentSymbol.name, time: formatUtcTime(pxInfo.ts) })
      : t('chart.page.px_tag_daily', {
          symbol: currentSymbol.name,
          time: formatBarDate(pxInfo.ts, pxTimeZone ?? 'Asia/Shanghai'),
        })
    : '';
  // 没选到标的（含交易所无可用品种）时显示选择提示；ST/FU 还可能在一次日线请求返回空集后显示空态
  const showEmptyState = !loading && !assetSymbolLoading && !error
    && (!currentSymbol.code || (!isCrypto && barsLoaded && barCount === 0));
  const assetLabelKey = assetClass === 'stock'
    ? 'dm_asset_stock'
    : assetClass === 'futures'
      ? 'dm_asset_futures'
      : 'dm_asset_crypto';
  const exchangeLabel = t(assetClass === 'stock' ? 'dm_market_label' : 'chart.asset.exchange_label');
  const cryptoExchangeValues = cryptoExchanges.includes(activeExchange) ? cryptoExchanges : [...cryptoExchanges, activeExchange];
  const exchangeOptions = assetClass === 'crypto'
    ? cryptoExchangeValues.map(value => ({ value, label: t(value, value.toUpperCase()) }))
    : CHART_EXCHANGE_OPTIONS[assetClass].map(option => ({ value: option.value, label: t(option.labelKey ?? option.value) }));
  const exchangeSegmented = (
    <Segmented
      size="small"
      value={activeExchange}
      options={exchangeOptions}
      onChange={(value) => handleExchangeChange(String(value))}
    />
  );
  const assetSegmented = (
    <Segmented
      className="chart-asset-switch"
      size="small"
      value={assetClass}
      options={CHART_ASSET_OPTIONS.map(option => ({ value: option.value, label: t(option.labelKey) }))}
      onChange={(value) => handleAssetChange(value as ChartAssetClass)}
    />
  );

  return (
    <>
      <PageContainer
        className="chart-page-wrap"
        title={t('chart')}
        // 方案 A：资产切换紧贴标题，与标题同行；现价块显隐不会推动它
        titleExtra={assetSegmented}
        /* mono 真值副标：市场 + 当前品种 + 引擎数据模式（getRealtimeConfig 真值，非装饰文案） */
        subtitle={subtitle}
        actions={
          // 现价块独占右侧动作区，保持单行基线式（tag · 价格 · chip 同行）；
          // 「切换品种」入口仍在图表顶栏（onOpenSymbolSearch），交易所选择只留在标的搜索弹窗内。
          pxInfo && (
            <div className="chart-px-box">
              <span className="chart-px-tag qc-mono">
                {pxTagText}
              </span>
              <span className={`chart-px-num qc-mono${pxUp ? ' up' : pxDown ? ' down' : ''}`}>
                {pxPriceFmt.format(pxInfo.close)}
              </span>
              <span className={`qc-chip ${pxUp ? 'ok' : pxDown ? 'down' : 'quiet'}`}>
                {`${pxPct > 0 ? '+' : ''}${pxPct.toFixed(2)}%`}
              </span>
            </div>
          )
        }
      >
        <Card className="qc-card chart-card">
          <ChartShell
            ref={shellRef}
            chartId="language-k-line"
            symbol={currentSymbol}
            periods={periods}
            currentPeriod={currentPeriod}
            onChangePeriod={handleChangePeriod}
            getBars={() => klineDataRef.current}
            onOpenSymbolSearch={() => setSearchVisible(true)}
            realtimeSlot={isCrypto && hasSymbol && !assetSymbolLoading ? (
              <RealtimeToggleButton
                symbol={currentSymbol.code}
                interval={currentPeriod.toLowerCase()}
                defaultRealtimeEnabled={systemConfig.realtime_enabled}
                onRealtimeData={handleRealtimeData}
                onStatusChange={handleRealtimeStatusChange}
              />
            ) : undefined}
            indicatorScope="all"
            loading={loading || assetSymbolLoading}
            error={error}
            rightPanelSlot={
              // 「订单簿面板」是右栏总开关：关闭即整体卸载右栏（含成交流水），
              // K线图 flex 自动铺满释放的横向空间；重新开启时右栏恢复，图表自动缩回。
              // 布局偏好由 saveOrderbookPrefs 持久化到后端，下次进入自动套用
              // 资产初始化完成前不挂载订单簿，避免切资产瞬间用占位/旧品种发证券请求
              isCrypto && hasSymbol && !assetSymbolLoading && orderbookPrefs?.panel ? (
                // 右栏子块为原生元素，间距用 gap；成交流水从属于面板开关
                <>
                  <OrderBookPanel symbol={wsSymbol} depthLevels={orderbookPrefs.depthLevels} />
                  {orderbookPrefs.tradeTape && <TradeTape symbol={wsSymbol} />}
                </>
              ) : null
            }
            depthData={isCrypto && hasSymbol ? depthData : undefined}
            orderbookModalProps={
              isCrypto && orderbookPrefs
                ? {
                    orderbook: orderbookPrefs,
                    onOrderbookChange: updateOrderbookPrefs,
                    backtestOptions,
                  }
                : undefined
            }
            backtestFills={isCrypto ? backtestFills : undefined}
            showAlerts={isCrypto}
            emptyState={showEmptyState ? (
              <div className="chart-empty-state">
                {currentSymbol.code ? (
                  <>
                    <div className="chart-empty-title">
                      {t('chart.asset.empty_title', { symbol: currentSymbol.name })}
                    </div>
                    <div className="chart-empty-desc">{t('chart.asset.empty_desc')}</div>
                    <div className="chart-empty-actions">
                      <Button size="small" onClick={() => setSearchVisible(true)}>
                        {t('chart.asset.choose_other')}
                      </Button>
                      <Button size="small" onClick={() => void handleUseLocalSymbol()}>
                        {t('chart.asset.use_local')}
                      </Button>
                      <Button
                        size="small"
                        type="primary"
                        onClick={() => navigate(`/data-management?asset=${assetClass}&tab=collection`)}
                      >
                        {t('chart.asset.empty_action')}
                      </Button>
                    </div>
                  </>
                ) : (
                  <>
                    <div className="chart-empty-title">
                      {t('chart.asset.pick_title', {
                        asset: t(assetLabelKey),
                      })}
                    </div>
                    <div className="chart-empty-desc">{t('chart.asset.pick_desc')}</div>
                    <div className="chart-empty-actions">
                      <Button size="small" type="primary" onClick={() => setSearchVisible(true)}>
                        {t('chart.asset.pick_button')}
                      </Button>
                    </div>
                  </>
                )}
              </div>
            ) : null}
          />
        </Card>
      </PageContainer>

      {/* 品种搜索弹窗 */}
      <Modal
        title={t('chart.searchSymbol', '搜索标的')}
        open={searchVisible}
        onCancel={() => {
          setSearchVisible(false);
          setSearchKeyword('');
          setSearchResults([]);
        }}
        footer={null}
        width={600}
      >
        <div className="symbol-search-exchange">
          <span className="symbol-search-exchange-label">{exchangeLabel}</span>
          {exchangeSegmented}
        </div>
        <Input
          placeholder={t(
            assetClass === 'stock'
              ? 'chart.searchPlaceholder.stock'
              : assetClass === 'futures'
                ? 'chart.searchPlaceholder.futures'
                : 'chart.searchPlaceholder',
          )}
          value={searchKeyword}
          onChange={(e) => setSearchKeyword(e.target.value)}
          allowClear
          style={{ marginBottom: 16 }}
        />
        <div className="symbol-search-results">
          {searchLoading ? (
            <div className="search-loading">
              <Spin size="large" />
              <div>加载中...</div>
            </div>
          ) : searchResults.length === 0 ? (
            <div className="search-empty">
              未找到匹配的商品
            </div>
          ) : (
            searchResults.map((product) => (
              <div
                key={product.code}
                className="search-result-item"
                onClick={() => handleSelectSymbol(product)}
              >
                <div className="search-result-icon">
                  <TokenDisplay symbol={product.base || product.code.charAt(0)} size={32} />
                </div>
                <div className="search-result-info">
                  <div className="search-result-code">{product.rawSymbol || product.code}</div>
                  <div className="search-result-name">{product.rawName || product.name}</div>
                </div>
                {product.exchange && (
                  <div className="search-result-exchange">{product.exchange}</div>
                )}
              </div>
            ))
          )}
        </div>
      </Modal>
    </>
  );
};

export default ChartPage;
