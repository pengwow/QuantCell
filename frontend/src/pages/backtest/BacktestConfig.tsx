/**
 * 回测配置页面组件
 * 功能：配置策略回测参数，包括策略信息和回测信息
 */
import React, { useState, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { useLocation, useNavigate } from 'react-router-dom';
import dayjs from 'dayjs';
import {
  Card,
  Form,
  Input,
  Select,
  DatePicker,
  InputNumber,
  Segmented,
  Button,
  Space,
  Flex,
  Row,
  Col,
  Spin,
  Switch,
  Tooltip,
  App,
  Modal,
  Progress,
  Tag,
  theme,
} from 'antd';
import { PlusOutlined, InfoCircleOutlined, EyeOutlined, ArrowLeftOutlined, DownloadOutlined } from '@ant-design/icons';
import { backtestApi, configApi } from '../../api';
import { dataApi } from '../../api/dataApi';
import { factorApi } from '../../api/factor';
import type { FactorDetail } from '../../api/factor';
import BacktestProgressModal from '../../components/BacktestProgressModal';
import type { StepStatusState, ProgressData } from '../../components/BacktestProgressModal';
import type {
  AssetClass,
  BacktestProgressData,
  InstrumentClass,
  Strategy,
  StrategyParam,
} from '../../types/backtest';
import { pollBacktestProgress } from '../../api/backtest';
import PageContainer from '@/components/PageContainer';
import { usePageBack } from '@/hooks/usePageBack';
import { setPageTitle } from '@/utils/pageTitle';
import InstrumentSelect from '@/components/InstrumentSelect';
import MarketSelectionFields from '@/market/MarketSelectionFields';
import {
  findAssetClass,
  getMarketReasonKey,
  getMarketEntry,
  getSelectionDisabledReason,
  instrumentClassForInstrumentId,
  isSelectionReady,
} from '@/market/selection';
import { useMarketCatalog } from '@/market/useMarketCatalog';
import { fetchMarketCatalog } from '@/market/catalog';
import type { MarketSelection } from '@/market/types';
import InstrumentParamOverrides from '../../components/strategyParams/InstrumentParamOverrides';
import {
  buildMarginSpecsPayload,
  pickDirectSymbols,
  type MarginSpecRow,
} from './marginSpecs';
import { cryptoFormPayload, equityFormPayload, isUsVenue, validateEquityForm } from './equityConfig';
import {
  buildFuturesCreateRequest,
  FUTURES_DEFAULT_ACCOUNT,
  marketSpecificFormReset,
  validateFuturesForm,
  type FuturesAccountFormValues,
} from './futuresConfig';
import CffexIfDownloadModal from './CffexIfDownloadModal';
import { downloadCffexIfDailyBatch } from './cffexIfDownload';
import { formatCashGrouped, formatFeePercent } from './bcFormat';
import type { Dayjs } from 'dayjs';
import {
  buildCnAInstrumentId,
  buildUsInstrumentId,
  findInstrumentIdByRawSymbol,
  instrumentIdToRawSymbol,
  instrumentIdVenue,
  isInstrumentId,
  type InstrumentId,
} from '@/utils/instrumentId';
// 页面级样式（.bc-grid / .bc-form 等）：全局原语在 global.css 的 .qc-*，此处只补页面缺口
import './backtest.css';
import { QcTooltip } from '@/components/ui/QcTooltip';

const { RangePicker } = DatePicker;

const LAST_CONFIG_KEY = 'lastBacktestConfig:v2';
const LEGACY_CONFIG_KEY = 'lastBacktestConfig';

// K 线周期档位：与原 Select 完全同集（真实能力不减），demo .seg 形制为 mono 裸值
const INTERVAL_OPTIONS = ['1m', '5m', '15m', '30m', '1h', '4h', '1d'].map((v) => ({ value: v, label: v }));

// demo 2276「预计运行 N bar」估算用：bar 间隔 → 毫秒（与 INTERVAL_OPTIONS 同全集）
const INTERVAL_MS: Record<string, number> = {
  '1m': 60_000,
  '5m': 300_000,
  '15m': 900_000,
  '30m': 1_800_000,
  '1h': 3_600_000,
  '4h': 14_400_000,
  '1d': 86_400_000,
};

interface BacktestConfigProps {
  onRunBacktest?: () => void;
  strategy?: Strategy;
}

// 系统配置项兼容 { value: x } 包装与直接标量两种返回形态，统一抽取标量值
const extractConfigScalar = (item: unknown): string | number | undefined => {
  if (typeof item === 'string' || typeof item === 'number') return item;
  if (item && typeof item === 'object' && 'value' in item) {
    const wrapped = (item as { value?: unknown }).value;
    if (typeof wrapped === 'string' || typeof wrapped === 'number') return wrapped;
  }
  return undefined;
};

// 回测主表单值
interface BacktestFormValues {
  strategy?: string;
  assetClass?: AssetClass;
  venue?: string;
  instrumentClass?: InstrumentClass;
  instrumentIds?: InstrumentId[];
  timeRange?: [Dayjs, Dayjs];
  interval?: string;
  factorNames?: string[];
  commission?: number;
  commissionRate?: number;
  stampDutyRate?: number;
  transferFeeRate?: number;
  regulatoryFeeRate?: number;
  initialCash?: number;
  params?: Record<string, unknown>;
  capitalMode?: 'per_symbol' | 'shared';
  // 按完整 instrument_id 覆盖参数（提交进 strategy_config.strategy_params_by_instrument）
  params_by_instrument?: Record<InstrumentId, Record<string, unknown>>;
  // 以 instrument_id 为键存行值，避免增删品种后下标错位。
  margin_specs?: Record<InstrumentId, MarginSpecRow>;
  marginRate?: number;
  maintenanceMarginRate?: number;
  openFeeRate?: number;
  closeFeeRate?: number;
  closeTodayFeeRate?: number;
  deliveryFeeRate?: number;
  /** 表单固定 kernel；不提供 legacy/python/rust 选项。 */
  runner?: string;
}

const BacktestConfig: React.FC<BacktestConfigProps> = ({ onRunBacktest, strategy: propStrategy }) => {
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  // 统一返回逻辑：returnUrl 优先（保留列表筛选状态），否则历史返回
  const handleBack = usePageBack();
  const { message } = App.useApp();
  const [form] = Form.useForm();
  const watchedStrategy = Form.useWatch('strategy', form);
  // 主题 token：策略下拉的描述文字取 token 颜色，保证亮暗主题下都协调
  const { token } = theme.useToken();
  // instrument_ids 可在表单中动态增删，这里按实时值判断是否多品种回测。
  const watchedInstrumentIds = Form.useWatch('instrumentIds', form) as InstrumentId[] | undefined;
  const isMultiSymbol = (watchedInstrumentIds?.length ?? 0) > 1;
  const watchedAssetClass = Form.useWatch('assetClass', form) as AssetClass | undefined;
  const watchedVenue = Form.useWatch('venue', form) as string | undefined;
  const watchedInstrumentClass = Form.useWatch('instrumentClass', form) as InstrumentClass | undefined;
  const isStock = watchedAssetClass === 'stock';
  // 美股 venue 必须显式（ticker 无法推导交易所）；cn_a 仍按代码段推导
  const isUsStock = isStock && isUsVenue(watchedVenue);
  const isCrypto = watchedAssetClass === 'crypto';
  const isCffexFutures =
    watchedAssetClass === 'futures' &&
    watchedVenue === 'CFFEX' &&
    watchedInstrumentClass === 'futures';
  // 行渲染只依赖已注册的 symbols：若反过来依赖 margin_specs 的 watch 值，
  // 字段又要先渲染才注册，两者互锁会导致整个区块永远不渲染
  const specInstrumentIds = pickDirectSymbols(watchedInstrumentIds);
  // 页头副标取表单实时值（真实口径）：初始资金/手续费随表单联动，runner 取后端默认 kernel
  const watchedCommission = Form.useWatch('commission', form);
  const watchedCommissionRate = Form.useWatch('commissionRate', form);
  const watchedMarginRate = Form.useWatch('marginRate', form) as number | undefined;
  const watchedInitialCash = Form.useWatch('initialCash', form);

  // 设置页面标题
  useEffect(() => {
    setPageTitle(t('backtest_config'));
  }, [t]);

  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [selectedStrategy, setSelectedStrategy] = useState<Strategy | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  // 按完整 instrument_id 覆盖参数：{instrument_id: {param: value}}。
  const [paramsByInstrument, setParamsByInstrument] = useState<
    Record<InstrumentId, Record<string, unknown>>
  >({});

  // LLM 类型判定：与后端 _strategy_kind 同口径（策略 params 里 name=mode 的取值 llm，
  // 见 backend/strategy/service.py:353）。表单值优先（用户可覆盖 mode），未改过时回落到档案默认值
  const watchedParams = Form.useWatch('params', form) as Record<string, unknown> | undefined;
  const watchedTimeRange = Form.useWatch('timeRange', form) as [Dayjs, Dayjs] | undefined;
  const watchedInterval = Form.useWatch('interval', form) as string | undefined;
  const modeParamDefault = selectedStrategy?.params?.find((p) => p.name === 'mode')?.default;
  // demo 2276/2735「预计运行 N bar」：起止 × bar 间隔纯算术估算（未计缺 bar / 停机段，故 UI 标「估算」）
  const estimatedBars =
    watchedTimeRange?.[0] && watchedTimeRange[1] && INTERVAL_MS[watchedInterval ?? '15m']
      ? Math.max(
          0,
          Math.floor(
            watchedTimeRange[1].diff(watchedTimeRange[0]) / INTERVAL_MS[watchedInterval ?? '15m'],
          ),
        )
      : null;
  const isLlmStrategy = watchedParams?.mode !== undefined
    ? watchedParams.mode === 'llm'
    : modeParamDefault === 'llm';

  // 从 location.state 获取策略信息（从策略管理页面传递过来）
  const locationStrategy = location.state?.strategy as Strategy | undefined;
  const showConfig = location.state?.showConfig as boolean | undefined;

  // 优先使用 location.state 中的策略，其次是 props 中的策略
  const strategy = locationStrategy || propStrategy;
  const [defaultInterval, setDefaultInterval] = useState<string>('15m');
  const [defaultCommission, setDefaultCommission] = useState<number>(0.001);
  const [defaultInitialCash, setDefaultInitialCash] = useState<number>(1000);

  const [progressVisible, setProgressVisible] = useState<boolean>(false);
  // 回测前数据预检弹窗状态
  const [precheckVisible, setPrecheckVisible] = useState(false);
  const [precheckMissing, setPrecheckMissing] = useState<Array<{ instrument_id: InstrumentId; interval: string; expected_path: string }>>([]);
  const [precheckDownloading, setPrecheckDownloading] = useState(false);
  const [precheckDownloadProgress, setPrecheckDownloadProgress] = useState(0);
  const [precheckDownloadMsg, setPrecheckDownloadMsg] = useState('');
  const [ifDownloadOpen, setIfDownloadOpen] = useState(false);
  // 逐品种下载进度: { symbol, interval, percentage, status }
  const [precheckSymbolsProgress, setPrecheckSymbolsProgress] = useState<
    { symbol: string; interval: string; percentage: number; status: string }[]
  >([]);
  // 预检待执行的回测数据（下载完成后用它启动回测）
  const pendingBacktestDataRef = useRef<any>(null);
  const precheckAbortRef = useRef<AbortController | null>(null);
  const [currentStep, setCurrentStep] = useState<number>(0);
  const [stepStatus, setStepStatus] = useState<StepStatusState>({
    dataPrep: 'wait',
    execution: 'wait',
    analysis: 'wait',
  });
  const [progressData, setProgressData] = useState<ProgressData>({
    overall: 0,
  });
  const [, setBacktestProgressData] = useState<BacktestProgressData | null>(null);
  const [errorMessage, setErrorMessage] = useState<string>('');
  const [currentTaskId, setCurrentTaskId] = useState<string>('');
  const [isBacktestRunning, setIsBacktestRunning] = useState<boolean>(false);
  const abortControllerRef = React.useRef<AbortController | null>(null);
  const stopPollingRef = React.useRef<(() => void) | null>(null);

  const [factorOptions, setFactorOptions] = useState<FactorDetail[]>([]);
  // 资产类别/合约类别/Venue 全部来自后端描述符；加载失败时不允许瞎猜。
  const { catalog } = useMarketCatalog();
  const [stockSymbols, setStockSymbols] = useState<string[]>([]);
  const [stockSymbolsLoading, setStockSymbolsLoading] = useState(false);
  const [stockPools, setStockPools] = useState<Array<{ id: string | number; name: string; color?: string; symbols: string[] }>>([]);
  const activeMarket = getMarketEntry(catalog ?? undefined, 'backtest', {
    assetClass: watchedAssetClass,
    venue: watchedVenue,
    instrumentClass: watchedInstrumentClass,
  });
  const allowedIntervals = activeMarket?.intervals ?? [];
  const allowedCapitalModes = activeMarket?.capital_modes ?? ['per_symbol'];
  const supportsMargin =
    findAssetClass(catalog ?? undefined, watchedAssetClass)?.instrument_classes.find(
      (item) => item.key === watchedInstrumentClass,
    )?.supports_margin ?? false;
  // 股票自选组按当前 VENUE/主板边界过滤；不支持或属于其它 Venue 的成分不渲染，
  // 只提示忽略数量，绝不静默转换成一个看似合法的 ID。
  const stockPoolSymbols = stockPools.map((pool) => {
    const symbols = (pool.symbols ?? []).filter((raw) => {
      try {
        const id = isUsVenue(watchedVenue)
          ? buildUsInstrumentId(raw, watchedVenue)
          : buildCnAInstrumentId(raw);
        return instrumentIdVenue(id) === watchedVenue;
      } catch {
        return false;
      }
    });
    return { pool, symbols };
  });
  const ignoredStockPoolCount = stockPoolSymbols.reduce(
    (total, item) => total + ((item.pool.symbols?.length ?? 0) - item.symbols.length),
    0,
  );
  const stockPoolsForVenue = stockPoolSymbols.map((item) => ({ ...item.pool, symbols: item.symbols }));
  // 资金使用方式（.qc-seg 形制）：value 沿用后端契约 per_symbol/shared，文案沿用既有词条
  const capitalOptions = [
    { value: 'per_symbol', label: t('backtest_capital_per_symbol'), disabled: !allowedCapitalModes.includes('per_symbol') },
    { value: 'shared', label: t('backtest_capital_shared'), disabled: isCffexFutures || !allowedCapitalModes.includes('shared') },
  ];

  const loadSystemConfig = async () => {
    try {
      const configData = await configApi.getConfig();
      console.log('System config response:', configData);

      if (configData && typeof configData === 'object') {
        // 处理按 name 分组的新格式
        // 格式: { "backtest": { "default_interval": "15m", ... }, ... }
        let configs: Record<string, unknown> = {};

        // 将分组配置扁平化
        Object.entries(configData).forEach(([, groupValues]) => {
          if (groupValues && typeof groupValues === 'object') {
            Object.entries(groupValues as Record<string, unknown>).forEach(([key, value]) => {
              configs[key] = value;
            });
          }
        });

        // 如果没有获取到配置，尝试兼容旧格式
        if (Object.keys(configs).length === 0) {
          const legacyConfigs = configData.configs;
          if (legacyConfigs && typeof legacyConfigs === 'object') {
            configs = legacyConfigs as Record<string, unknown>;
          }
        }

        const intervalConfig = configs['default_interval'] || configs['DEFAULT_INTERVAL'];
        if (intervalConfig !== undefined) {
          const intervalValue = extractConfigScalar(intervalConfig);
          if (intervalValue !== undefined) {
            setDefaultInterval(String(intervalValue));
            console.log('Default interval loaded:', intervalValue);
          }
        }

        const commissionConfig = configs['default_commission'] || configs['DEFAULT_COMMISSION'];
        if (commissionConfig !== undefined) {
          const commissionValue = extractConfigScalar(commissionConfig);
          if (commissionValue !== undefined) {
            setDefaultCommission(Number(commissionValue));
            console.log('Default commission loaded:', commissionValue);
          }
        }

        const initialCashConfig = configs['default_initial_cash'] || configs['DEFAULT_INITIAL_CASH'];
        if (initialCashConfig !== undefined) {
          const initialCashValue = extractConfigScalar(initialCashConfig);
          if (initialCashValue !== undefined) {
            setDefaultInitialCash(Number(initialCashValue));
            console.log('Default initial cash loaded:', initialCashValue);
          }
        }
      }
    } catch (error) {
      console.error('Failed to load system config:', error);
      setDefaultInterval('15m');
      setDefaultCommission(0.001);
      setDefaultInitialCash(1000000);
    }
  };

  const loadStrategies = async () => {
    try {
      setLoading(true);
      const response = await backtestApi.getStrategies();
      console.log('Strategy list response:', response);

      if (response && typeof response === 'object' && Array.isArray(response.strategies)) {
        // API 返回的 StrategyInfo 字段较宽松，映射为页面需要的 Strategy 结构
        setStrategies(response.strategies.map((s) => ({
          name: s.name,
          file_name: s.file_name ?? s.name,
          file_path: s.file_path ?? '',
          description: s.description ?? '',
          version: s.version,
          tags: undefined,
          params: (s.params ?? []) as StrategyParam[],
          factors: (s.factors ?? []) as any,
          created_at: s.created_at ?? '',
          updated_at: s.updated_at ?? '',
        })));
        console.log('Strategy list loaded:', response.strategies);
      } else {
        setStrategies([]);
        console.error('Invalid strategy list data:', response);
        message.warning(t('backtest_strategy_list_invalid'));
      }
    } catch (error) {
      console.error('Failed to load strategy list:', error);
      message.error(t('backtest_strategy_list_load_failed'));
      setStrategies([]);
    } finally {
      setLoading(false);
    }
  };

  // 加载上次回测配置（仅 v2；v1 的 tradingMode/exchange 不做兼容）
  const loadLastBacktestConfig = () => {
    try {
      localStorage.removeItem(LEGACY_CONFIG_KEY);
      const lastConfig = localStorage.getItem(LAST_CONFIG_KEY);
      if (!lastConfig) return;
      const config = JSON.parse(lastConfig);
      console.log('[BacktestConfig] Last saved config loaded:', config);

      // 旧草稿的 symbols/paramsBySymbol 没有可靠 venue，按要求忽略并重新选择；
      // 不做静默猜测，也不提交旧字段别名。
      const instrumentIds = Array.isArray(config.instrumentIds)
        ? config.instrumentIds.filter((value: unknown): value is InstrumentId =>
            typeof value === 'string' && value.includes('.'))
        : [];
      if (instrumentIds.length > 0) {
        form.setFieldsValue({ instrumentIds });
      }
      if (config.assetClass) form.setFieldsValue({ assetClass: config.assetClass });
      if (config.venue) form.setFieldsValue({ venue: config.venue });
      if (config.instrumentClass) form.setFieldsValue({ instrumentClass: config.instrumentClass });
      if (config.interval) form.setFieldsValue({ interval: config.interval });
      if (config.commission !== undefined) form.setFieldsValue({ commission: config.commission });
      if (config.initialCash !== undefined) form.setFieldsValue({ initialCash: config.initialCash });
      if (config.commissionRate !== undefined) form.setFieldsValue({ commissionRate: config.commissionRate });
      if (config.stampDutyRate !== undefined) form.setFieldsValue({ stampDutyRate: config.stampDutyRate });
      if (config.transferFeeRate !== undefined) form.setFieldsValue({ transferFeeRate: config.transferFeeRate });
      if (config.regulatoryFeeRate !== undefined) form.setFieldsValue({ regulatoryFeeRate: config.regulatoryFeeRate });
      if (config.capitalMode !== undefined) form.setFieldsValue({ capitalMode: config.capitalMode });
      for (const key of Object.keys(FUTURES_DEFAULT_ACCOUNT) as Array<keyof FuturesAccountFormValues>) {
        if (config[key] !== undefined) form.setFieldsValue({ [key]: config[key] });
      }
      if (config.startTime && config.endTime) {
        form.setFieldsValue({ timeRange: [dayjs(config.startTime), dayjs(config.endTime)] });
      }
      // 只恢复 v2 草稿的 instrument 覆盖；旧 symbol 键不转换、不提交。
      if (config.paramsByInstrument && typeof config.paramsByInstrument === 'object') {
        setParamsByInstrument(config.paramsByInstrument);
      }
    } catch (error) {
      console.error('[BacktestConfig] Failed to load last backtest config:', error);
    }
  };

  // 保存回测配置到 localStorage（v2：资产类别/venue/合约类别）
  const saveBacktestConfig = (values: BacktestFormValues, instrumentIds: InstrumentId[]) => {
    try {
      const config = {
        instrumentIds,
        assetClass: values.assetClass,
        venue: values.venue,
        instrumentClass: values.instrumentClass,
        interval: values.interval,
        commission: values.commission,
        commissionRate: values.commissionRate,
        stampDutyRate: values.stampDutyRate,
        transferFeeRate: values.transferFeeRate,
        regulatoryFeeRate: values.regulatoryFeeRate,
        initialCash: values.initialCash,
        capitalMode: values.capitalMode,
        marginRate: values.marginRate,
        maintenanceMarginRate: values.maintenanceMarginRate,
        openFeeRate: values.openFeeRate,
        closeFeeRate: values.closeFeeRate,
        closeTodayFeeRate: values.closeTodayFeeRate,
        deliveryFeeRate: values.deliveryFeeRate,
        startTime: values.timeRange?.[0]?.format('YYYY-MM-DD HH:mm:ss'),
        endTime: values.timeRange?.[1]?.format('YYYY-MM-DD HH:mm:ss'),
        paramsByInstrument: values.params_by_instrument,
        savedAt: new Date().toISOString(),
      };
      localStorage.setItem(LAST_CONFIG_KEY, JSON.stringify(config));
      console.log('[BacktestConfig] Backtest config saved:', config);
    } catch (error) {
      console.error('[BacktestConfig] Failed to save backtest config:', error);
    }
  };

  useEffect(() => {
    loadStrategies();
    loadSystemConfig();
    loadLastBacktestConfig();

    // 组件卸载时清理资源
    return () => {
      stopProgressPolling();
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 挂载时一次性初始化
  }, []);

  // 加载因子库中可计算的因子，供回测因子多选
  useEffect(() => {
    factorApi
      .listDetail()
      .then((r) => setFactorOptions(r.factors.filter((f) => f.supported)))
      .catch(() => setFactorOptions([]));
  }, []);

  // A 股自选组必须按 stock 类型取；跨市场组不在这里硬塞给 A 股表单。
  useEffect(() => {
    dataApi.getDataPools({ type: 'stock' }).then((response) => {
      const pools = Array.isArray(response)
        ? response
        : (response.data ?? response.pools ?? response.items ?? []);
      setStockPools(pools.map((pool) => ({
        id: pool.id,
        name: pool.name,
        color: pool.color ?? undefined,
        symbols: pool.symbols ?? [],
      })));
    }).catch(() => setStockPools([]));
  }, []);

  // 直接选股：按 venue 分页拉 active 标的（cn_a 限主板），传 raw 代码给选择器，
  // 由它统一映射为完整 ID；美股 ticker 无法推导 venue，目录为空时走自由输入。
  useEffect(() => {
    if (!isStock || !watchedVenue) {
      setStockSymbols([]);
      setStockSymbolsLoading(false);
      return undefined;
    }
    let cancelled = false;
    setStockSymbolsLoading(true);
    const loadStockSymbols = async () => {
      const pageSize = 1000;
      let offset = 0;
      const symbols: string[] = [];
      try {
        while (!cancelled) {
          const page = await dataApi.getInstruments({
            asset_class: 'stock',
            venue: watchedVenue,
            status: 'active',
            board: isUsVenue(watchedVenue) ? undefined : '主板',
            limit: pageSize,
            offset,
          });
          symbols.push(...page.items.map((item) => item.raw_symbol));
          offset += page.items.length;
          if (page.items.length === 0 || offset >= page.total) break;
        }
        if (!cancelled) setStockSymbols([...new Set(symbols)]);
      } catch (error) {
        console.error('[BacktestConfig] Failed to load stock instruments:', error);
        if (!cancelled) setStockSymbols([]);
      } finally {
        if (!cancelled) setStockSymbolsLoading(false);
      }
    };
    void loadStockSymbols();
    return () => {
      cancelled = true;
    };
  }, [isStock, watchedVenue]);

  // 处理从策略管理页面传递过来的策略信息
  useEffect(() => {
    console.log('[BacktestConfig] location.state:', location.state);
    console.log('[BacktestConfig] locationStrategy:', locationStrategy);
    console.log('[BacktestConfig] propStrategy:', propStrategy);
    console.log('[BacktestConfig] Final strategy:', strategy);
    console.log('[BacktestConfig] showConfig:', showConfig);

    if (strategy) {
      console.log('[BacktestConfig] Strategy set to form:', strategy);
      // 从 strategies 列表取完整对象（含 factors），location/prop 传入的可能缺字段
      const fullStrategy = strategies.find(s => s.name === strategy.name) || strategy;
      setSelectedStrategy(fullStrategy);

      const defaultParams: Record<string, unknown> = {};
      if (fullStrategy.params) {
        fullStrategy.params.forEach(p => {
          defaultParams[p.name] = p.default;
        });
      }

      form.setFieldsValue({
        strategy: fullStrategy.name,
        params: defaultParams,
      });

      if (fullStrategy.tags && fullStrategy.tags.includes('demo')) {
        form.setFieldsValue({
          // demo 也必须由用户明确选择 venue，不能硬编码 BINANCE。
          timeRange: [dayjs('2024-01-01'), dayjs('2024-02-01')],
          interval: '15m',
          initialCash: 100000,
          commission: 0.001
        });
        message.info(t('backtest_demo_config_filled'));
      }

      message.success(t('backtest_strategy_loaded', { name: fullStrategy.name }));
    }
  }, [strategy, form, location.state, locationStrategy, propStrategy, showConfig, message, strategies]);

  useEffect(() => {
    form.setFieldsValue({
      interval: defaultInterval,
      commission: defaultCommission,
      initialCash: defaultInitialCash
    });
  }, [defaultInterval, defaultCommission, defaultInitialCash, form]);

  // 创建/上传策略统一走策略编辑器页面：无路由参数进入时会自动打开创建流程（模板+类型选择），
  // 编辑器带完整代码窗口与 AI 助手，比本页旧的表单弹窗能力更全
  const handleCreateStrategy = () => {
    navigate('/strategy-editor');
  };

  // 根据策略 factors 与因子库交集，回填回测因子多选框
  const autoFillFactorNames = (strategy: Strategy | null) => {
    const factorNamesInLibrary = new Set(factorOptions.map(f => f.name));
    const matchedFactors = (strategy?.factors ?? [])
      .map(f => f.name)
      .filter(name => factorNamesInLibrary.has(name));
    form.setFieldValue('factorNames', matchedFactors);
  };

  // factorOptions 或 selectedStrategy 变化时，回填因子（覆盖预选与加载时序两种场景）
  useEffect(() => {
    if (selectedStrategy) {
      autoFillFactorNames(selectedStrategy);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [factorOptions, selectedStrategy]);

  const handleStrategyChange = (value: string) => {
    const strategy = strategies.find(s => s.name === value);
    setSelectedStrategy(strategy || null);

    if (strategy && strategy.params) {
      const defaultParams: Record<string, unknown> = {};
      strategy.params.forEach(param => {
        defaultParams[param.name] = param.default;
      });
      form.setFieldValue('params', defaultParams);

      if (strategy.tags && strategy.tags.includes('demo')) {
        form.setFieldsValue({
          // demo 也必须由用户明确选择 venue，不能硬编码 BINANCE。
          timeRange: [dayjs('2024-01-01'), dayjs('2024-02-01')],
          interval: '15m',
          initialCash: 100000,
          commission: 0.001
        });
        message.info(t('backtest_demo_config_filled'));
      }
    } else {
      form.setFieldValue('params', {});
    }

    autoFillFactorNames(strategy || null);
  };

  const renderParamInput = (param: StrategyParam) => {
    const type = param.type ? param.type.toLowerCase() : 'string';

    // 后端覆写的 select 类型（direction 等）优先渲染下拉
    if (type === 'select' || (param.options && param.options.length > 0)) {
      return (
        <Select style={{ width: '100%' }}>
          {(param.options || []).map((opt) => (
            <Select.Option key={opt} value={opt}>
              {opt}
            </Select.Option>
          ))}
        </Select>
      );
    }
    if (type === 'int' || type === 'integer') {
      return <InputNumber style={{ width: '100%' }} precision={0} />;
    }
    if (type === 'float' || type === 'number') {
      return <InputNumber style={{ width: '100%' }} step={0.01} />;
    }
    if (type === 'bool' || type === 'boolean') {
      return <Switch />;
    }
    return <Input />;
  };

  /**
   * 处理后端返回的进度数据，更新前端状态
   * 重构版本：简化逻辑，确保状态正确更新
   */
  const handleProgressUpdate = (data: BacktestProgressData) => {
    console.log('[handleProgressUpdate] Progress data received:', JSON.stringify(data, null, 2));
    setBacktestProgressData(data);

    // 处理错误状态
    if (data.error && (data.error.stage === 'initialization' || data.error.stage === 'polling')) {
      setErrorMessage(data.error.message);
      message.error(data.error.message);
      stopProgressPolling();
      setIsBacktestRunning(false);
      setLoading(false);
      setStepStatus({ dataPrep: 'error', execution: 'error', analysis: 'error' });
      return;
    }

    // 处理终止状态：后端已把任务/进度置为 stopped（用户终止后的终态信号），
    // 必须在任何 running 态写入之前收尾，否则运行态会覆盖已设的终止界面
    if (data.status === 'stopped') {
      // 收到后端终止终态：停轮询、关闭弹窗即可（终止成功/强制终止的反馈
      // 已由 stop 请求的 toast 展示），不在步骤条里摆终止态
      stopProgressPolling();
      setProgressVisible(false);
      setIsBacktestRunning(false);
      setLoading(false);
      setCurrentTaskId('');
      return;
    }

    // 根据后端状态计算前端状态
    const newStepStatus: StepStatusState = {
      dataPrep: mapStatus(data.data_prep?.status),
      execution: mapStatus(data.execution?.status),
      analysis: mapStatus(data.analysis?.status),
    };

    // 计算当前步骤
    let newCurrentStep = 0;
    if (data.current_stage === 'execution') {
      newCurrentStep = 1;
    } else if (data.current_stage === 'analysis' || data.current_stage === 'completed') {
      newCurrentStep = 2;
    }

    // 构建进度数据 - 确保所有字段都有默认值
    const newProgressData: ProgressData = {
      overall: data.overall_progress || 0,
      dataPrep: {
        percent: data.data_prep?.progress || 0,
        downloading: data.data_prep?.current_step === 'downloading' || !!data.data_prep?.downloading,
        downloadProgress: data.data_prep?.downloading?.progress || 0,
        message: data.data_prep?.message || getDefaultMessage(data.data_prep?.current_step, 'data_prep'),
      },
      execution: {
        percent: data.execution?.progress || 0,
        current: data.execution?.completed_instruments || 0,
        total: data.execution?.total_instruments || 1,
        currentInstrument: data.execution?.current_instrument_id || '',
        message: data.execution?.message || t('backtest_preparing_execution'),
      },
      analysis: {
        percent: data.analysis?.progress || 0,
        message: data.analysis?.message || t('backtest_waiting_stats'),
      },
    };

    // 更新所有状态
    setProgressData(newProgressData);
    setStepStatus(newStepStatus);
    setCurrentStep(newCurrentStep);

    console.log('[handleProgressUpdate] Updated state:', {
      progressData: newProgressData,
      stepStatus: newStepStatus,
      currentStep: newCurrentStep,
    });

    // 处理完成状态
    if (data.status === 'completed') {
      stopProgressPolling();
      setIsBacktestRunning(false);
      setLoading(false);
      message.success(t('backtest_success_complete'));
      return;
    }

    // 处理失败状态
    if (data.status === 'failed') {
      stopProgressPolling();
      setIsBacktestRunning(false);
      setLoading(false);
      if (data.error) {
        setErrorMessage(data.error.message);
        message.error(data.error.message);
      } else {
        message.error(t('backtest_execute_failed'));
      }
      return;
    }
  };

  /**
   * 将后端状态映射为前端步骤状态
   */
  const mapStatus = (status?: string): StepStatusState['dataPrep'] => {
    switch (status) {
      case 'completed':
        return 'finish';
      case 'running':
        return 'process';
      case 'failed':
        return 'error';
      default:
        return 'wait';
    }
  };

  /**
   * 获取默认消息
   */
  const getDefaultMessage = (step?: string, stage?: string): string => {
    if (stage === 'data_prep') {
      switch (step) {
        case 'checking':
          return t('backtest_step_checking_data');
        case 'downloading':
          return t('backtest_step_downloading_data');
        case 'loading':
          return t('backtest_step_loading_data');
        default:
          return t('backtest_step_preparing_data');
      }
    }
    return t('backtest_step_processing');
  };

  /**
   * 开始轮询获取回测进度
   */
  const startProgressPolling = (taskId: string) => {
    // 停止之前的轮询
    if (stopPollingRef.current) {
      stopPollingRef.current();
    }

    // 重置状态
    setCurrentStep(0);
    setStepStatus({ dataPrep: 'process', execution: 'wait', analysis: 'wait' });
    setProgressData({
      overall: 0,
      dataPrep: {
        percent: 0,
        downloading: false,
        downloadProgress: 0,
        message: t('backtest_step_ready_to_start'),
      },
      execution: {
        percent: 0,
        current: 0,
        total: 1,
        currentInstrument: '',
        message: t('backtest_step_waiting_data'),
      },
      analysis: {
        percent: 0,
        message: t('backtest_step_waiting_execution'),
      },
    });

    // 开始新的轮询
    stopPollingRef.current = pollBacktestProgress(taskId, handleProgressUpdate, {
      initialInterval: 500,
      maxInterval: 5000,
      maxRetries: 60,
      timeout: 300000
    });
  };

  /**
   * 停止轮询
   */
  const stopProgressPolling = () => {
    if (stopPollingRef.current) {
      stopPollingRef.current();
      stopPollingRef.current = null;
    }
  };

  /** 执行回测（提交回测任务并轮询进度）。从 handleSubmit 提取，供预检后和下载后复用。 */
  const executeBacktest = async (backtestData: any) => {
    setIsBacktestRunning(true);
    setErrorMessage('');

    abortControllerRef.current = new AbortController();

    const startTimeout = setTimeout(() => {
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
        message.error(t('backtest_start_timeout'));
        setErrorMessage(t('backtest_start_timeout'));
        setStepStatus(prev => ({ ...prev, dataPrep: 'error' }));
        setIsBacktestRunning(false);
        setLoading(false);
      }
    }, 30000);

    try {
      const backtestResult = await backtestApi.runBacktest(backtestData, abortControllerRef.current.signal);
      clearTimeout(startTimeout);

      if (backtestResult?.status === 'failed') {
        const errorMsg = backtestResult.message || t('backtest_start_failed_generic');
        message.error(errorMsg);
        setErrorMessage(errorMsg);
        setStepStatus(prev => ({ ...prev, dataPrep: 'error' }));
        setIsBacktestRunning(false);
        setLoading(false);
        return;
      }

      const serverTaskId = backtestResult?.data?.task_id || backtestResult?.task_id;
      if (!serverTaskId) {
        message.error(t('backtest_no_task_id'));
        setErrorMessage(t('backtest_no_task_id'));
        setStepStatus(prev => ({ ...prev, dataPrep: 'error' }));
        setIsBacktestRunning(false);
        setLoading(false);
        return;
      }

      setCurrentTaskId(serverTaskId);
      setProgressVisible(true);
      setTimeout(() => {
        startProgressPolling(serverTaskId);
      }, 500);
    } catch (error) {
      clearTimeout(startTimeout);
      if (error instanceof Error && (error.name === 'AbortError' || error.message?.includes('aborted'))) {
        // 前端本地中止（后端任务若已创建会自然跑完结束）：关弹窗复位即可，不摆终止态
        setProgressVisible(false);
        setIsBacktestRunning(false);
        message.info(t('backtest_terminated'));
      } else {
        const errorMsg = error instanceof Error ? error.message : t('backtest_exec_failed_generic');
        setErrorMessage(errorMsg);
        setStepStatus(prev => {
          const newStatus = { ...prev };
          if (currentStep === 0) newStatus.dataPrep = 'error';
          else if (currentStep === 1) newStatus.execution = 'error';
          else newStatus.analysis = 'error';
          return newStatus;
        });
        message.error(errorMsg);
      }
      setIsBacktestRunning(false);
      setCurrentTaskId('');
      abortControllerRef.current = null;
      stopProgressPolling();
    }
  };

  const clearInstrumentSelection = () => {
    form.setFieldsValue({ instrumentIds: [], margin_specs: {} });
    setParamsByInstrument({});
  };

  // 市场字段组只负责三元组；页面在用户改动时清理依赖字段与费率，catalog 回填不动草稿。
  const prevSelectionRef = useRef<Partial<MarketSelection>>({});
  const handleMarketSelectionChange = (
    next: Partial<MarketSelection>,
    reason: 'user' | 'catalog',
  ) => {
    const prev = prevSelectionRef.current;
    prevSelectionRef.current = next;
    if (reason !== 'user') return;

    const assetChanged = next.assetClass !== prev.assetClass;
    const classChanged = next.instrumentClass !== prev.instrumentClass;
    const venueChanged = next.venue !== prev.venue;

    const nextIsCffex =
      next.assetClass === 'futures' && next.venue === 'CFFEX' && next.instrumentClass === 'futures';
    const wasCffex =
      prev.assetClass === 'futures' && prev.venue === 'CFFEX' && prev.instrumentClass === 'futures';

    if (assetChanged) {
      clearInstrumentSelection();
      form.setFieldsValue({
        ...marketSpecificFormReset(next.assetClass ?? 'crypto'),
        capitalMode: 'per_symbol',
      });
    } else if (classChanged || venueChanged) {
      // 切换 venue/class 后旧完整 ID 可能指向另一交易所或另一品种，不做静默改写。
      clearInstrumentSelection();
      if (wasCffex !== nextIsCffex) {
        form.setFieldsValue(marketSpecificFormReset(next.assetClass ?? 'crypto'));
      }
    }

    if (nextIsCffex && (assetChanged || classChanged || venueChanged)) {
      form.setFieldsValue({ interval: '1d', capitalMode: 'per_symbol' });
    } else if (classChanged && next.instrumentClass) {
      const entry = getMarketEntry(catalog ?? undefined, 'backtest', next);
      form.setFieldsValue({ interval: entry?.intervals?.[0] ?? '15m' });
    }
  };

  /** 预检弹窗：下载缺失数据，完成后自动回测（跳过下载失败的品种）。 */
  const handlePrecheckDownload = async () => {
    const pendingData = pendingBacktestDataRef.current;
    if (!pendingData) return;

    // 预检返回完整 instrument_id；创建采集任务时在显式边界反解 raw symbol + venue。
    const missingInstrumentIds = [...new Set(precheckMissing.map(m => m.instrument_id))];
    const missingIntervals = [...new Set(precheckMissing.map(m => m.interval))];
    const missingSymbols = [...new Set(missingInstrumentIds.map(instrumentIdToRawSymbol))];
    const cfg = pendingData.backtest_config;

    if (cfg.asset_class === 'futures' && cfg.venue === 'CFFEX') {
      const startDate = String(cfg.start_time ?? '').slice(0, 10);
      const endDate = String(cfg.end_time ?? '').slice(0, 10);
      setPrecheckDownloading(true);
      setPrecheckDownloadProgress(0);
      setPrecheckDownloadMsg(t('cffex_if_download_hint'));
      try {
        const summary = await downloadCffexIfDailyBatch({
          instrumentIds: missingInstrumentIds,
          startDate,
          endDate,
          onProgress: (completed, total) => {
            setPrecheckDownloadProgress(Math.round((completed / total) * 100));
            setPrecheckDownloadMsg(t('cffex_if_download_progress', { completed, total }));
          },
        });
        setPrecheckVisible(false);
        setProgressVisible(true);
        message.success(t('cffex_if_download_done', {
          fetched: summary.rowsFetched,
          added: summary.rowsAdded,
        }));
        await executeBacktest(pendingData);
      } catch (error) {
        const detail = error instanceof Error ? error.message : t('backtest_unknown_error');
        setPrecheckDownloadMsg(t('cffex_if_download_failed', { message: detail }));
        message.error(detail);
      } finally {
        setPrecheckDownloading(false);
      }
      return;
    }

    if (cfg.asset_class === 'stock') {
      const startDate = String(cfg.start_time ?? '').slice(0, 10);
      const endDate = String(cfg.end_time ?? '').slice(0, 10);
      // 美股走独立同步下载入口（sina qfq），不复用 A 股 AKShare 通道
      const us = isUsVenue(cfg.venue);
      setPrecheckDownloading(true);
      setPrecheckDownloadMsg(t(us ? 'us_downloading' : 'cn_a_downloading'));
      try {
        let completed = 0;
        for (const instrumentId of missingInstrumentIds) {
          const params = { instrument_id: instrumentId, start_date: startDate, end_date: endDate };
          if (us) {
            await backtestApi.downloadUsDaily(params);
          } else {
            await backtestApi.downloadCnADaily(params);
          }
          completed += 1;
          setPrecheckDownloadProgress(Math.round((completed / missingInstrumentIds.length) * 100));
        }
        setPrecheckVisible(false);
        setProgressVisible(true);
        message.success(t(us ? 'us_download_done' : 'cn_a_download_done'));
        // 重新走 execute，而不是复用预检的“缺失列表”：最终完整性/公司行为由后端门禁判定。
        await executeBacktest(pendingData);
      } catch (error) {
        const detail = error instanceof Error ? error.message : t('backtest_unknown_error');
        setPrecheckDownloadMsg(t(us ? 'us_download_failed' : 'cn_a_download_failed', { message: detail }));
        message.error(detail);
      } finally {
        setPrecheckDownloading(false);
      }
      return;
    }

    setPrecheckDownloading(true);
    setPrecheckDownloadProgress(0);
    setPrecheckDownloadMsg(t('backtest_download_creating_task'));
    setPrecheckSymbolsProgress([]);
    precheckAbortRef.current = new AbortController();

    try {
      // 1. 创建下载任务
      // 采集入口只收完整 instrument_ids：Venue/市场/raw 由后端按标的目录反解
      const downloadRes: any = await dataApi.downloadData({
        instrument_ids: missingInstrumentIds,
        interval: missingIntervals,
        start: cfg.start_time,
        end: cfg.end_time,
        data_type: 'kline',
        mode: 'inc',
      });
      const taskId = downloadRes?.task_id || downloadRes?.data?.task_id;
      if (!taskId) {
        throw new Error(t('backtest_download_task_no_id'));
      }

      // 2. 轮询下载进度（每 2 秒，超时 10 分钟）
      setPrecheckDownloadMsg(t('backtest_downloading'));
      const maxWait = 10 * 60 * 1000;
      const startTime = Date.now();
      let failedSymbols: string[] = [];

      while (Date.now() - startTime < maxWait) {
        if (precheckAbortRef.current?.signal.aborted) break;
        await new Promise(r => setTimeout(r, 2000));

        const status: any = await dataApi.getTaskStatus(taskId);
        const info = status?.task_info || status;
        const st = info?.status;
        const progress = info?.progress || {};

        // 逐品种进度: 后端 symbols_progress 是 { task_key: {symbol, interval, percentage, status} }
        const symbolsProgressRaw = info?.symbols_progress || {};
        const symList = Object.values(symbolsProgressRaw).map((p: any) => ({
          symbol: p.symbol,
          interval: p.interval,
          percentage: Number(p.percentage || 0),
          status: p.status || 'running',
        }));
        setPrecheckSymbolsProgress(symList);

        // 总体进度 = 已完成品种数 / 总品种数,避免单品种 percentage 反复 0→100 造成进度条跳变
        const totalSyms = symList.length || missingSymbols.length;
        const doneSyms = symList.filter(p => p.status === 'completed').length;
        const overallPct = totalSyms > 0 ? Math.round((doneSyms / totalSyms) * 100) : (progress.percentage || 0);
        setPrecheckDownloadProgress(overallPct);

        if (st === 'completed') {
          // 下载全部成功
          break;
        }
        if (st === 'failed') {
          // 部分或全部失败，从 params 取出原始 symbols 对比进度
          const params = info?.params || {};
          const allSymbols: string[] = params.symbols || missingSymbols;
          const completed = progress.completed || 0;
          const total = progress.total || allSymbols.length;
          // 简单策略：completed < total 时，认为未完成的为失败（后端未提供精确失败清单时）
          if (completed < total) {
            failedSymbols = allSymbols.slice(completed);
          }
          break;
        }
      }

      if (precheckAbortRef.current?.signal.aborted) {
        setPrecheckDownloadMsg(t('backtest_download_cancelled'));
        return;
      }

      // 3. 剔除下载失败的品种，启动回测；下载进度是 raw，与完整 ID 精确反查比较。
      const allInstrumentIds: InstrumentId[] = cfg.instrument_ids || [];
      const failedRawSet = new Set(failedSymbols);
      const remainingInstrumentIds = failedSymbols.length > 0
        ? allInstrumentIds.filter(id => !failedRawSet.has(instrumentIdToRawSymbol(id)))
        : allInstrumentIds;

      setPrecheckVisible(false);
      setPrecheckDownloading(false);
      // 预检阶段已关闭进度弹窗，这里重新打开以展示回测进度
      setProgressVisible(true);

      if (remainingInstrumentIds.length === 0) {
        message.error(t('backtest_no_data_at_all'));
        setProgressVisible(false);
        return;
      }

      if (failedSymbols.length > 0) {
        message.warning(t('backtest_download_skipped_some', { failed: failedSymbols.length, remaining: remainingInstrumentIds.length }));
      } else {
        message.success(t('backtest_download_done_start'));
      }

      const modifiedData = {
        ...pendingData,
        backtest_config: { ...cfg, instrument_ids: remainingInstrumentIds },
      };
      await executeBacktest(modifiedData);
    } catch (e: any) {
      setPrecheckDownloadMsg(t('backtest_download_failed_detail', { message: e?.message || t('backtest_unknown_error') }));
      message.error(t('backtest_download_failed_msg', { message: e?.message || t('backtest_unknown_error') }));
    } finally {
      setPrecheckDownloading(false);
    }
  };

  const handleSubmit = async (values: BacktestFormValues) => {
    try {
      setLoading(true);
      setErrorMessage('');
      // 重置上次预检残留状态，避免弹窗被盖住或脏数据干扰
      setPrecheckVisible(false);
      setPrecheckDownloading(false);
      setPrecheckMissing([]);
      pendingBacktestDataRef.current = null;

      if (!values.timeRange || values.timeRange.length !== 2) {
        message.error(t('backtest_invalid_time_range'));
        return;
      }

      // 自选组已由 InstrumentSelect 按当前市场三元组展开为完整 ID。
      const instrumentIds: InstrumentId[] = values.instrumentIds || [];

      if (instrumentIds.length === 0) {
        message.error(t('backtest_symbols_required_msg'));
        setLoading(false);
        return;
      }
      const selection = {
        assetClass: values.assetClass,
        venue: values.venue,
        instrumentClass: values.instrumentClass,
      };
      // 目录失败后用户可能在字段组里重试成功；提交时取一次缓存，不依赖首次 hook 结果。
      const submitCatalog = catalog ?? (await fetchMarketCatalog());
      if (!isSelectionReady(submitCatalog, 'backtest', selection)) {
        message.error(t(getMarketReasonKey(getSelectionDisabledReason(submitCatalog, 'backtest', selection))));
        setLoading(false);
        return;
      }
      if (instrumentIds.some((id) => instrumentIdVenue(id) !== values.venue)) {
        message.error(t('backtest_instrument_venue_mismatch'));
        setLoading(false);
        return;
      }
      if (
        values.assetClass === 'crypto' &&
        instrumentIds.some((id) => instrumentClassForInstrumentId(id) !== values.instrumentClass)
      ) {
        message.error(t('backtest_instrument_class_mismatch'));
        setLoading(false);
        return;
      }
      if (isStock) {
        const equityError = validateEquityForm({
          instrumentIds,
          interval: values.interval,
          capitalMode: values.capitalMode || 'per_symbol',
          venue: values.venue,
        });
        if (equityError) {
          message.error(t(equityError));
          setLoading(false);
          return;
        }
      }
      if (isCffexFutures || values.assetClass === 'futures') {
        const [start, end] = values.timeRange;
        const futuresError = validateFuturesForm({
          instrumentIds,
          venue: values.venue,
          interval: values.interval,
          capitalMode: values.capitalMode,
          runner: values.runner,
          initialCash: values.initialCash,
          startTime: start?.format('YYYY-MM-DD'),
          endTime: end?.format('YYYY-MM-DD'),
          account: values,
        });
        if (futuresError) {
          message.error(t(futuresError));
          setLoading(false);
          return;
        }
      }

      // 逐 instrument_id 过滤空值、剔除空覆盖（留空=继承公共参数）。
      const cleanedByInstrument = Object.fromEntries(
        Object.entries(paramsByInstrument)
          .map(([instrumentId, raw]) => [
            instrumentId,
            Object.fromEntries(Object.entries(raw).filter(([, v]) => v !== '' && v !== null && v !== undefined)),
          ] as const)
          .filter(([, ov]) => Object.keys(ov as Record<string, unknown>).length > 0),
      ) as Record<InstrumentId, Record<string, unknown>>;

      values.params_by_instrument = cleanedByInstrument;
      saveBacktestConfig(values, instrumentIds);

      setProgressVisible(true);
      setCurrentStep(0);
      setStepStatus({ dataPrep: 'wait', execution: 'wait', analysis: 'wait' });
      setProgressData({ overall: 0 });

      const [startTime, endTime] = values.timeRange!;

      const strategyParams = values.params || {};

      // factor_timing 使用第一个所选因子作为信号因子
      if (values.strategy === 'factor_timing' && values.factorNames && values.factorNames.length > 0) {
        strategyParams.factor_name = values.factorNames[0];
      }

      const futuresAccount: FuturesAccountFormValues = {
        marginRate: values.marginRate ?? FUTURES_DEFAULT_ACCOUNT.marginRate,
        maintenanceMarginRate: values.maintenanceMarginRate ?? FUTURES_DEFAULT_ACCOUNT.maintenanceMarginRate,
        openFeeRate: values.openFeeRate ?? FUTURES_DEFAULT_ACCOUNT.openFeeRate,
        closeFeeRate: values.closeFeeRate ?? FUTURES_DEFAULT_ACCOUNT.closeFeeRate,
        closeTodayFeeRate: values.closeTodayFeeRate ?? FUTURES_DEFAULT_ACCOUNT.closeTodayFeeRate,
        deliveryFeeRate: values.deliveryFeeRate ?? FUTURES_DEFAULT_ACCOUNT.deliveryFeeRate,
      };
      const backtestData = {
        strategy_config: {
          strategy_name: values.strategy,
          params: strategyParams,
          strategy_params_by_instrument: cleanedByInstrument,
        },
        backtest_config: isCffexFutures
          ? buildFuturesCreateRequest({
              instrumentIds,
              startTime: startTime.format('YYYY-MM-DD HH:mm:ss'),
              endTime: endTime.format('YYYY-MM-DD HH:mm:ss'),
              initialCash: values.initialCash ?? 0,
              factorNames: values.factorNames,
              account: futuresAccount,
            })
          : {
              asset_class: values.assetClass,
              venue: values.venue,
              instrument_ids: instrumentIds,
              start_time: startTime.format('YYYY-MM-DD HH:mm:ss'),
              end_time: endTime.format('YYYY-MM-DD HH:mm:ss'),
              interval: values.interval,
              commission: values.commission,
              initial_cash: values.initialCash,
              factor_names: values.factorNames && values.factorNames.length > 0 ? values.factorNames : null,
              capital_mode: isStock ? 'per_symbol' : (values.capitalMode || 'per_symbol'),
              ...(isStock ? equityFormPayload(values, values.venue) : cryptoFormPayload()),
              // 只有加密永续允许杠杆配置；按本次实际提交的品种过滤，残留键自然丢弃
              margin_specs:
                isCrypto && values.instrumentClass === 'swap'
                  ? buildMarginSpecsPayload(values.margin_specs, instrumentIds)
                  : [],
            },
      };

      // 回测前数据预检：资产类别/venue 由服务端推导 candle_type，前端不再猜。
      try {
        const precheck = await backtestApi.precheckData({
          instrument_ids: instrumentIds,
          asset_class: values.assetClass,
          venue: values.venue,
          intervals: [values.interval || '15m'],
          ...(isStock || isCffexFutures
            ? {
                start_date: startTime.format('YYYY-MM-DD'),
                end_date: endTime.format('YYYY-MM-DD'),
              }
            : {}),
        });
        if (!precheck.all_available && precheck.missing.length > 0) {
          // 回测尚未启动，关闭进度弹窗，避免盖住下方的"数据缺失提醒"弹窗
          setProgressVisible(false);
          // 有缺失品种：弹窗提示，等待用户确认下载
          pendingBacktestDataRef.current = backtestData;
          // 预检 ID 分支直接回传完整身份；老响应只有 raw 时在本次提交的 ID 中精确反查。
          // 映射失败时绝不把 raw 当完整 ID 塞进弹窗，否则下载反解会抛 INVALID_INSTRUMENT_ID。
          const missing = precheck.missing.flatMap((item) => {
            const instrumentId = item.instrument_id && isInstrumentId(item.instrument_id)
              ? item.instrument_id
              : findInstrumentIdByRawSymbol(item.symbol, instrumentIds);
            if (!instrumentId) {
              console.warn('[BacktestConfig] missing item cannot map to submitted instrument_ids:', item.symbol);
              return [];
            }
            return [{ instrument_id: instrumentId as InstrumentId, interval: item.interval, expected_path: item.expected_path }];
          });
          if (missing.length > 0) {
            setPrecheckVisible(true);
            setPrecheckMissing(missing);
            setLoading(false);
            return;
          }
        }
      } catch (e) {
        // 预检失败不阻塞回测，降级走原有流程让引擎自行处理
        console.warn('[BacktestConfig] Data precheck failed, skipping:', e);
      }

      await executeBacktest(backtestData);
    } catch (error) {
      console.error('Failed to run backtest:', error);
      setErrorMessage(error instanceof Error ? error.message : t('backtest_exec_failed_generic'));
      setIsBacktestRunning(false);
      setCurrentTaskId('');
      abortControllerRef.current = null;
      message.error(error instanceof Error ? error.message : t('backtest_exec_failed_generic'));
    } finally {
      setLoading(false);
    }
  };

  const handleStopBacktest = async () => {
    // 停止轮询
    stopProgressPolling();

    // 已拿到后端任务 ID：真正调用终止接口，等待后端反馈（后端限时等待执行线程退出确认）
    if (currentTaskId) {
      // 复用同一 message key，让 loading → 结果提示原地替换，无残影
      const stopKey = 'backtest-stop';
      message.loading({ content: t('backtest_stopping'), key: stopKey, duration: 0 });
      try {
        const res = await backtestApi.stopBacktest(currentTaskId);
        const data = res?.data;
        if (res?.code !== 0) {
          // 后端拒绝终止（任务不存在/已不在运行）：恢复轮询让进度走到终态
          message.error({ content: res?.message || t('backtest_stop_failed'), key: stopKey, duration: 3 });
          startProgressPolling(currentTaskId);
          return;
        }
        // 后端反馈直接展示给用户；forced = 确认超时已强制标记终止，用警告级提示
        if (data?.status === 'forced') {
          message.warning({ content: data?.message || t('backtest_terminated'), key: stopKey, duration: 5 });
        } else {
          message.success({ content: data?.message || t('backtest_terminated'), key: stopKey, duration: 3 });
        }
      } catch (error) {
        console.error('Failed to stop backtest:', error);
        message.error({
          content: error instanceof Error ? error.message : t('backtest_stop_failed'),
          key: stopKey,
          duration: 3,
        });
        startProgressPolling(currentTaskId);
        return;
      }
    } else {
      // /run 请求尚未返回任务 ID（有的话先中断前端请求）：后端任务完成后自然落库结束
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
      }
      message.info(t('backtest_terminated'));
    }

    // 终止已受理：成功/强制终止的反馈已 toast，直接关闭进度弹窗并复位运行态
    abortControllerRef.current = null;
    setProgressVisible(false);
    setIsBacktestRunning(false);
    setCurrentTaskId('');
  };

  const handleViewProgress = () => {
    setProgressVisible(true);
  };

  return (
    <PageContainer
      title={t('backtest_config')}
      onBack={handleBack}
      subtitle={isCffexFutures
        ? t('cffex_if_subtitle', {
            marginRate: formatFeePercent(watchedMarginRate ?? FUTURES_DEFAULT_ACCOUNT.marginRate),
          })
        : isUsStock
          ? t('us_subtitle', {
              cash: formatCashGrouped(watchedInitialCash ?? 1000000),
              fee: formatFeePercent(watchedCommissionRate ?? 0),
            })
          : isStock
            ? t('cn_a_subtitle', {
                cash: formatCashGrouped(watchedInitialCash ?? 1000000),
                fee: formatFeePercent(watchedCommissionRate ?? 0.00025),
              })
            : t('bc_subtitle', {
                cash: formatCashGrouped(watchedInitialCash ?? 1000000),
                fee: formatFeePercent(watchedCommission ?? 0.001),
              })}
      actions={
        <>
          <Button
            icon={<ArrowLeftOutlined />}
            onClick={handleBack}
            style={{ height: 30, padding: '0 12px', fontSize: 12 }}
          >
            {t('back')}
          </Button>
          {isBacktestRunning && !progressVisible && (
            <Tooltip title={t('backtest_view_progress_tooltip')}>
              <Button
                icon={<EyeOutlined />}
                onClick={handleViewProgress}
                style={{ height: 30, padding: '0 12px', fontSize: 12 }}
              >
                {t('backtest_view_progress')}
              </Button>
            </Tooltip>
          )}
          {/* 提交入口移到页头（demo page-actions）：form.submit() 与 htmlType="submit" 同一校验链路 */}
          <Button
            type="primary"
            loading={loading}
            disabled={isBacktestRunning}
            onClick={() => form.submit()}
            style={{ height: 30, padding: '0 12px', fontSize: 12, fontWeight: 550 }}
          >
            {t('backtest_run')}
          </Button>
        </>
      }
    >
      <Spin spinning={loading}>
        <Form
          form={form}
          layout="vertical"
          onFinish={handleSubmit}
          className="bc-form"
          initialValues={{
            interval: '15m',
            commission: 0.001,
            initialCash: 1000000,
            timeRange: [dayjs().subtract(30, 'day'), dayjs()],
            assetClass: 'crypto',
            instrumentClass: 'spot',
            capitalMode: 'per_symbol',
          }}
        >
          <div className="bc-grid">
            {/* 卡 1 · 回测范围 */}
            <Card title={t('backtest_scope')} className="qc-card bc-card">
              <MarketSelectionFields
                feature="backtest"
                assetClassVariant="cards"
                fieldNames={{ assetClass: 'assetClass', venue: 'venue', instrumentClass: 'instrumentClass' }}
                onSelectionChange={handleMarketSelectionChange}
              />

              {isCffexFutures && (
                <div className="bt-note" style={{ marginTop: -4 }}>
                  {t('cffex_if_market_note')}
                </div>
              )}

              <Form.Item
                name="strategy"
                label={t('backtest_strategy_name')}
                rules={[{ required: true, message: t('backtest_strategy_name_required') }]}
              >
                <Select
                  placeholder={t('backtest_strategy_placeholder')}
                  style={{ width: '100%' }}
                  onChange={handleStrategyChange}
                  // options + optionRender：选中回显只用 label（纯策略名），下拉项额外渲染描述
                  options={strategies.map((s) => ({ value: s.name, label: s.name, strategy: s }))}
                  // 下拉底部常驻创建入口：找不到目标策略时就地创建，无需在页面上独占一行
                  popupRender={(menu) => (
                    <>
                      {menu}
                      <div style={{ padding: 4, borderTop: `1px solid ${token.colorBorderSecondary}` }}>
                        <Button
                          type="text"
                          block
                          icon={<PlusOutlined />}
                          // mousedown 不 preventDefault 会让 Select 收起、click 丢失（antd 官方要求）
                          onMouseDown={(e) => e.preventDefault()}
                          onClick={handleCreateStrategy}
                        >
                          {t('backtest_create_strategy')}
                        </Button>
                      </div>
                    </>
                  )}
                  optionRender={(option) => {
                    const s = option.data.strategy as Strategy;
                    return (
                      <span style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
                        <span style={{ flexShrink: 0 }}>{option.label}</span>
                        {s.tags?.includes('demo') && (
                          <Tag color="processing" style={{ marginRight: 0 }}>demo</Tag>
                        )}
                        {s.description && (
                          <QcTooltip title={s.description}><span
                            style={{
                              flex: 1,
                              minWidth: 0,
                              overflow: 'hidden',
                              textOverflow: 'ellipsis',
                              whiteSpace: 'nowrap',
                              fontSize: 12,
                              color: token.colorTextTertiary,
                            }}
                          >
                            {s.description}
                          </span></QcTooltip>
                        )}
                      </span>
                    );
                  }}
                />
              </Form.Item>

              <Form.Item
                name="instrumentIds"
                label={
                  <Flex gap="small" align="center" justify="space-between" style={{ width: '100%' }}>
                    <span>{t('backtest_instruments')}</span>
                    {isCffexFutures && (
                      <Button
                        type="link"
                        size="small"
                        icon={<DownloadOutlined />}
                        style={{ padding: 0, height: 'auto' }}
                        onClick={() => setIfDownloadOpen(true)}
                      >
                        {t('cffex_if_download_data')}
                      </Button>
                    )}
                  </Flex>
                }
                rules={[{ required: true, message: t('backtest_instruments_required') }]}
              >
                <InstrumentSelect
                  // 美股目录无 ticker 清单，tags 模式允许自由输入 ticker + 显式 venue 构造
                  mode={isUsStock ? 'tags' : 'multiple'}
                  allowPools={!isCffexFutures}
                  assetClass={watchedAssetClass ?? 'crypto'}
                  venue={watchedVenue}
                  instrumentClass={watchedInstrumentClass}
                  placeholder={
                    isUsStock
                      ? t('us_instruments_placeholder')
                      : isStock
                        ? stockSymbols.length > 0
                          ? t('cn_a_instruments_placeholder')
                          : t('backtest_stock_symbols_empty')
                        : t('backtest_instruments_placeholder')
                  }
                  style={{ width: '100%' }}
                  // 股票直接选标的 + stock 自选组；不展示加密交易对。
                  source={isStock ? { dataPools: stockPoolsForVenue, directSymbols: stockSymbols } : undefined}
                  query={!isStock && !isCffexFutures && watchedVenue ? {
                    type: watchedInstrumentClass === 'swap' ? 'future' : 'spot',
                    exchange: watchedVenue,
                  } : undefined}
                  maxTagCount={3}
                  maxTagPlaceholder={(omittedValues) => t('backtest_max_tags_more', { num: omittedValues.length })}
                  notFoundContent={isStock && stockSymbolsLoading ? <Spin size="small" /> : undefined}
                />
              </Form.Item>

              {isStock && watchedVenue && ignoredStockPoolCount > 0 && (
                <div className="bc-est-bars" style={{ marginTop: -4 }}>
                  {t('cn_a_pool_ignored', { count: ignoredStockPoolCount })}
                </div>
              )}

              {/* demo .m2col 位：时间范围一个 RangePicker 占两列，起止两个输入框即两个日期位 */}
              <Form.Item
                name="timeRange"
                label={t('backtest_time_range')}
                rules={[{ required: true, message: t('backtest_time_range_required') }]}
              >
                <RangePicker
                  format="YYYY-MM-DD"
                  placeholder={[t('backtest_start_date'), t('backtest_end_date')]}
                  style={{ width: '100%' }}
                />
              </Form.Item>

              <Form.Item
                name="interval"
                label={t('bc_kline_interval')}
                rules={[{ required: true, message: t('backtest_interval_required') }]}
              >
                {/* 可用周期来自能力描述符；A 股仅 1d，其他档位置灰而非提交后拒绝。 */}
                <Segmented
                  className="qc-mono"
                  options={INTERVAL_OPTIONS.map((option) => ({
                    ...option,
                    disabled: isCffexFutures || (allowedIntervals.length > 0 && !allowedIntervals.includes(option.value)),
                  }))}
                />
              </Form.Item>

              {/* demo 2276/2735 参数卡脚注：预计 bar 数（前端纯算术估算） */}
              {estimatedBars !== null && (
                <div className="bc-est-bars">
                  {t('backtest_estimated_bars', { bars: estimatedBars.toLocaleString() })}
                </div>
              )}
            </Card>

            {/* 卡 2 · 成本与账户 */}
            <Card title={t('backtest_cost_account')} className="qc-card bc-card">
              <div className="bc-m2col">
                {!isCffexFutures && (isStock ? (
                  <Form.Item
                    name="commissionRate"
                    label={t(isUsStock ? 'us_commission_rate' : 'cn_a_commission_rate')}
                    extra={t(isUsStock ? 'us_commission_extra' : 'cn_a_commission_extra')}
                    rules={[{ required: true, message: t(isUsStock ? 'us_commission_required' : 'cn_a_commission_required') }]}
                  >
                    <InputNumber min={0} max={1} step={0.00001} style={{ width: '100%' }} />
                  </Form.Item>
                ) : (
                  <Form.Item
                    name="commission"
                    label={t('bc_commission_side')}
                    rules={[{ required: true, message: t('backtest_commission_placeholder') }]}
                  >
                    <InputNumber
                      placeholder={t('backtest_commission_placeholder')}
                      min={0}
                      max={1}
                      step={0.0001}
                      style={{ width: '100%' }}
                    />
                  </Form.Item>
                ))}

                <Form.Item
                  name="initialCash"
                  label={isCffexFutures || (!isUsStock && isStock)
                    ? t('cn_a_initial_cash_cny')
                    : isUsStock
                      ? t('us_initial_cash_usd')
                      : t('backtest_initial_cash')}
                  rules={[{ required: true, message: t('backtest_initial_cash_placeholder') }]}
                >
                  <InputNumber
                    placeholder={t('backtest_initial_cash_placeholder')}
                    min={1000}
                    max={100000000}
                    step={1000}
                    style={{ width: '100%' }}
                  />
                </Form.Item>
              </div>

              {isCffexFutures && (
                <Space orientation="vertical" size="small" style={{ display: 'flex', width: '100%', marginBottom: 16 }}>
                  <div className="bt-subhead" style={{ marginTop: 0 }}>{t('cffex_if_fixed_assumptions')}</div>
                  <div className="bc-m2col">
                    <Form.Item
                      name="marginRate"
                      label={t('cffex_if_margin_rate')}
                      initialValue={FUTURES_DEFAULT_ACCOUNT.marginRate}
                      rules={[{ required: true, message: t('cffex_if_margin_rate_invalid') }]}
                    >
                      <InputNumber min={0.0001} max={1} step={0.01} precision={6} style={{ width: '100%' }} />
                    </Form.Item>
                    <Form.Item
                      name="maintenanceMarginRate"
                      label={t('cffex_if_maintenance_margin_rate')}
                      initialValue={FUTURES_DEFAULT_ACCOUNT.maintenanceMarginRate}
                      rules={[{ required: true, message: t('cffex_if_maintenance_rate_invalid') }]}
                    >
                      <InputNumber min={0.0001} max={1} step={0.01} precision={6} style={{ width: '100%' }} />
                    </Form.Item>
                    <Form.Item name="openFeeRate" label={t('cffex_if_open_fee_rate')} initialValue={FUTURES_DEFAULT_ACCOUNT.openFeeRate}>
                      <InputNumber min={0} max={1} step={0.000001} precision={8} style={{ width: '100%' }} />
                    </Form.Item>
                    <Form.Item name="closeFeeRate" label={t('cffex_if_close_fee_rate')} initialValue={FUTURES_DEFAULT_ACCOUNT.closeFeeRate}>
                      <InputNumber min={0} max={1} step={0.000001} precision={8} style={{ width: '100%' }} />
                    </Form.Item>
                    <Form.Item name="closeTodayFeeRate" label={t('cffex_if_close_today_fee_rate')} initialValue={FUTURES_DEFAULT_ACCOUNT.closeTodayFeeRate}>
                      <InputNumber min={0} max={1} step={0.00001} precision={8} style={{ width: '100%' }} />
                    </Form.Item>
                    <Form.Item name="deliveryFeeRate" label={t('cffex_if_delivery_fee_rate')} initialValue={FUTURES_DEFAULT_ACCOUNT.deliveryFeeRate}>
                      <InputNumber min={0} max={1} step={0.000001} precision={8} style={{ width: '100%' }} />
                    </Form.Item>
                  </div>
                  <div className="bt-note">{t('cffex_if_fixed_assumptions_hint')}</div>
                  <div className="bt-note">{t('cffex_if_fee_rate_hint')}</div>
                  <div className="bt-note">{t('cffex_if_integer_lots_note')}</div>
                  <div className="bt-note">{t('cffex_if_expiry_note')}</div>
                </Space>
              )}

              {isStock && !isUsStock && (
                <div className="bc-m2col">
                  <Form.Item name="stampDutyRate" label={t('cn_a_stamp_duty')} extra={t('cn_a_stamp_duty_extra')}>
                    <InputNumber min={0} max={1} step={0.00001} style={{ width: '100%' }} />
                  </Form.Item>
                  <Form.Item name="transferFeeRate" label={t('cn_a_transfer_fee')} extra={t('cn_a_transfer_fee_extra')}>
                    <InputNumber min={0} max={1} step={0.000001} style={{ width: '100%' }} />
                  </Form.Item>
                </div>
              )}

              {isUsStock && (
                <div className="bc-m2col">
                  <Form.Item name="regulatoryFeeRate" label={t('us_regulatory_fee')} extra={t('us_regulatory_fee_extra')} initialValue={0}>
                    <InputNumber min={0} max={1} step={0.000001} style={{ width: '100%' }} />
                  </Form.Item>
                </div>
              )}

              <Form.Item
                name="capitalMode"
                label={t('backtest_capital_mode')}
                extra={
                  isCffexFutures
                    ? t('cffex_if_account_hint')
                    : isUsStock
                      ? t('us_capital_mode_hint')
                      : isStock
                        ? t('cn_a_capital_mode_hint')
                        : isMultiSymbol
                          ? t('backtest_capital_mode_multi_hint')
                          : t('backtest_capital_mode_single_hint')
                }
              >
                {/* 股票/IF 只允许每标的独立现金池；shared 不提供，避免提交非法组合。 */}
                <Segmented
                  disabled={isCffexFutures || !isMultiSymbol || allowedCapitalModes.length < 2}
                  options={capitalOptions}
                />
              </Form.Item>

              <Form.Item
                name="factorNames"
                label={t('backtest_factors')}
                extra={
                  watchedStrategy === 'factor_timing'
                    ? t('backtest_factor_timing_hint')
                    : t('backtest_factor_optional_hint')
                }
              >
                <Select
                  mode="multiple"
                  allowClear
                  showSearch
                  optionFilterProp="label"
                  placeholder={t('backtest_factors_placeholder')}
                  options={factorOptions.map((f) => ({
                    value: f.name,
                    label: `${f.label} (${f.name})`,
                  }))}
                />
              </Form.Item>

              {/* 仅永续合约出现；Space.Compact / noStyle 的历史坑见下方注释，结构逻辑不动 */}
              {isCrypto && watchedInstrumentClass === 'swap' && supportsMargin && (
                <Form.Item
                  label={t('backtest_margin_specs')}
                  extra={t('backtest_margin_specs_extra')}
                >
                  {/* antd v6 下 space-y-* 会被 CSS-in-JS 覆盖失效，行间距必须用 Space 自己产生 */}
                  <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
                    {specInstrumentIds.length === 0 ? (
                      <span style={{ color: 'color-mix(in srgb, var(--tw-color-foreground) 50%, transparent)' }}>{t('backtest_select_symbols_first')}</span>
                    ) : (
                      // 行按品种键绑定：字段名里带 symbol，不再用下标对齐，
                      // 品种增删时自然对应，也就不会被 watch 与条件渲染互锁
                      specInstrumentIds.map((instrumentId) => (
                        <Flex key={instrumentId} gap="small" align="center">
                          <span className="qc-mono" style={{ minWidth: 180 }}>{instrumentId}</span>
                          {/* addonAfter 在 antd v6 已废弃，官方迁移方式是 Space.Compact + 禁用按钮作后缀。
                              注意 Space.Compact 必须在 Form.Item 外面：noStyle Form.Item 通过 cloneElement
                              把 value/onChange 注入直接子元素，若直接子元素是 Compact div 容器则 InputNumber 拿不到值 */}
                          <Space.Compact>
                            <Form.Item
                              name={['margin_specs', instrumentId, 'leverage']}
                              initialValue={1}
                              noStyle
                            >
                              <InputNumber min={1} max={125} step={1} style={{ width: 96 }} />
                            </Form.Item>
                            <Button disabled style={{ width: 36, paddingInline: 0 }}>
                              x
                            </Button>
                          </Space.Compact>
                          <Form.Item
                            name={['margin_specs', instrumentId, 'margin_mode']}
                            initialValue="cross"
                            noStyle
                          >
                            <Select
                              style={{ width: 110 }}
                              options={[
                                { value: 'cross', label: t('backtest_margin_cross') },
                                { value: 'isolated', label: t('backtest_margin_isolated') },
                              ]}
                            />
                          </Form.Item>
                        </Flex>
                      ))
                    )}
                  </Space>
                </Form.Item>
              )}
            </Card>
          </div>

          {/* 卡 3 · 策略参数配置（通栏）：策略选中后渲染参数表单，未选时占位 */}
          <Card
            title={t('backtest_params_config')}
            className="qc-card bc-card"
            style={{ marginTop: 12 }}
            extra={
              selectedStrategy ? (
                <span className="qc-card-sub qc-mono">
                  {t('bc_params_from', { name: selectedStrategy.name })}
                </span>
              ) : undefined
            }
          >
            {selectedStrategy?.params && selectedStrategy.params.length > 0 ? (
              <div className="bc-params-box">
                <Flex vertical gap="small">
                  <Row gutter={24}>
                    {selectedStrategy.params.map((param) => (
                      <Col span={12} key={param.name}>
                        <Form.Item
                          name={['params', param.name]}
                          label={
                            <span>
                              {param.name}
                              {param.description && (
                                <Tooltip title={param.description}>
                                  <InfoCircleOutlined style={{ marginLeft: 4, color: 'color-mix(in srgb, var(--tw-color-foreground) 50%, transparent)' }} />
                                </Tooltip>
                              )}
                            </span>
                          }
                          initialValue={param.default}
                          valuePropName={
                            (param.type === 'bool' || param.type === 'boolean') ? 'checked' : 'value'
                          }
                        >
                          {renderParamInput(param)}
                        </Form.Item>
                      </Col>
                    ))}
                  </Row>
                  {/* 按完整 instrument_id 覆盖策略参数。 */}
                  <InstrumentParamOverrides
                    schema={selectedStrategy.params}
                    instrumentIds={watchedInstrumentIds ?? []}
                    value={paramsByInstrument}
                    onChange={setParamsByInstrument}
                    baseValues={(watchedParams ?? {}) as Record<string, unknown>}
                  />
                </Flex>
              </div>
            ) : (
              <div className="bc-params-empty">
                {selectedStrategy ? t('backtest_no_configurable_params') : t('backtest_select_strategy_for_params')}
              </div>
            )}
            {/* LLM 策略回测只从录制 JSONL 回放，未命中直接失败、不降级（backend/strategy/llm_replay.py） */}
            {isLlmStrategy && (
              <div className="bt-note" style={{ marginTop: 8 }}>{t('bt_llm_replay_note')}</div>
            )}
          </Card>
        </Form>
      </Spin>

      {/* 回测前数据预检弹窗。zIndex 高于进度弹窗，避免被盖住导致用户无法操作 */}
      <Modal
        title={t('backtest_precheck_title')}
        open={precheckVisible}
        zIndex={1100}
        onCancel={() => {
          if (precheckDownloading) {
            precheckAbortRef.current?.abort();
          }
          setPrecheckVisible(false);
          setPrecheckDownloading(false);
        }}
        footer={precheckDownloading ? null : [
          <Button key="cancel" onClick={() => setPrecheckVisible(false)}>{t('cancel')}</Button>,
          <Button
            key="download"
            type="primary"
            onClick={handlePrecheckDownload}
          >
            {t('backtest_download_and_run')}
          </Button>,
        ]}
        width={560}
      >
        <Space orientation="vertical" size="middle" style={{ display: 'flex', width: '100%' }}>
          <div>
            {t('backtest_precheck_missing_before')} <b>{precheckMissing.length}</b>{t('backtest_precheck_missing_after')}
          </div>
          <div style={{ maxHeight: 240, overflowY: 'auto', border: '1px solid var(--tw-color-border-secondary)', borderRadius: 6, padding: 12 }}>
            <Space wrap size={[8, 8]}>
              {precheckMissing.map((m, i) => (
                <Tag key={`${m.instrument_id}-${m.interval}-${i}`} color="orange" style={{ fontFamily: 'monospace' }}>
                  {m.instrument_id} · {m.interval}
                </Tag>
              ))}
            </Space>
          </div>
          {precheckDownloading && (
            <>
              <Progress percent={precheckDownloadProgress} status="active" />
              <div style={{ color: 'color-mix(in srgb, var(--tw-color-foreground) 60%, transparent)', fontSize: 13 }}>{precheckDownloadMsg}</div>
              {/* 逐品种下载进度: 已完成品种绿色背景 */}
              {precheckSymbolsProgress.length > 0 && (
                <div style={{ maxHeight: 200, overflowY: 'auto', border: '1px solid var(--tw-color-border-secondary)', borderRadius: 6 }}>
                  {precheckSymbolsProgress.map((p) => {
                    const done = p.status === 'completed';
                    return (
                      <div
                        key={`${p.symbol}-${p.interval}`}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          padding: '6px 12px',
                          borderBottom: '1px solid var(--tw-color-border-secondary)',
                          background: done ? 'color-mix(in srgb, var(--tw-color-success) 8%, var(--tw-color-background))' : undefined,
                        }}
                      >
                        <span style={{ fontFamily: 'monospace', fontSize: 13 }}>
                          {p.symbol} · {p.interval}
                        </span>
                        <span style={{ fontSize: 12, color: done ? 'var(--tw-color-success)' : 'color-mix(in srgb, var(--tw-color-foreground) 50%, transparent)' }}>
                          {done ? t('backtest_download_completed') : `${p.percentage}%`}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          )}
          <div style={{ color: 'color-mix(in srgb, var(--tw-color-foreground) 50%, transparent)', fontSize: 12 }}>
            {t('backtest_precheck_hint_before')}
            <Button type="link" size="small" style={{ padding: 0 }} onClick={() => navigate('/data-management')}>
              {t('backtest_goto_data_management')}
            </Button>
            {t('backtest_precheck_hint_after')}
          </div>
        </Space>
      </Modal>

      <CffexIfDownloadModal
        open={ifDownloadOpen}
        initialInstrumentIds={watchedInstrumentIds ?? []}
        initialRange={watchedTimeRange}
        onCancel={() => setIfDownloadOpen(false)}
      />

      <BacktestProgressModal
        visible={progressVisible}
        onCancel={() => {
          setProgressVisible(false);
          // 停止轮询
          stopProgressPolling();
          if (!isBacktestRunning) {
            onRunBacktest?.();
          }
        }}
        currentStep={currentStep}
        stepStatus={stepStatus}
        progressData={progressData}
        errorMessage={errorMessage}
        onStop={handleStopBacktest}
        isRunning={isBacktestRunning}
        taskId={currentTaskId}
        strategyName={selectedStrategy?.name}
      />
    </PageContainer>
  );
};

export default BacktestConfig;
