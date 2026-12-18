import type { ChartPeriodItem } from '../../components/chart/ChartPeriodBar';

// /chart 页的三类资产：crypto 走实时/多周期，stock/futures 当前只支持本地日线。
export type ChartAssetClass = 'crypto' | 'stock' | 'futures';

export const CHART_ASSET_OPTIONS: { value: ChartAssetClass; labelKey: string }[] = [
  { value: 'crypto', labelKey: 'dm_asset_crypto' },
  { value: 'stock', labelKey: 'dm_asset_stock' },
  { value: 'futures', labelKey: 'dm_asset_futures' },
];

// 各资产的默认交易所：crypto 走 Binance，股票默认 A 股，期货默认中金所
export const DEFAULT_CHART_EXCHANGE: Record<ChartAssetClass, string> = {
  crypto: 'binance',
  stock: 'cn_a',
  futures: 'CFFEX',
};

export const FUTURES_VENUE_VALUES = ['CFFEX', 'SHFE', 'DCE', 'CZCE', 'INE', 'GFEX'] as const;

const FUTURES_VENUE_I18N_KEYS: Record<(typeof FUTURES_VENUE_VALUES)[number], string> = {
  CFFEX: 'dm_venue_cffex',
  SHFE: 'dm_venue_shfe',
  DCE: 'dm_venue_dce',
  CZCE: 'dm_venue_czce',
  INE: 'dm_venue_ine',
  GFEX: 'dm_venue_gfex',
};

// crypto 的选项还会按 /exchanges/supported 的返回动态填充；这里给出首屏兜底与 i18n 键
export const CHART_EXCHANGE_OPTIONS: Record<ChartAssetClass, { value: string; labelKey?: string }[]> = {
  crypto: [{ value: 'binance' }, { value: 'okx' }],
  stock: [
    { value: 'cn_a', labelKey: 'dm_market_cn_a' },
    { value: 'us', labelKey: 'dm_market_us' },
  ],
  futures: FUTURES_VENUE_VALUES.map(value => ({ value, labelKey: FUTURES_VENUE_I18N_KEYS[value] })),
};

// 未知/旧值统一回落默认，避免偏好里的脏值把 Segmented 置成无选项状态
export const normalizeChartExchange = (asset: ChartAssetClass, value?: string | null): string => {
  if (!value) return DEFAULT_CHART_EXCHANGE[asset];
  if (asset === 'stock') return value === 'us' ? 'us' : 'cn_a';
  if (asset === 'futures') {
    const upper = value.toUpperCase();
    return (FUTURES_VENUE_VALUES as readonly string[]).includes(upper) ? upper : DEFAULT_CHART_EXCHANGE.futures;
  }
  return value.toLowerCase();
};

/** 旧偏好没有 exchange 时按标的交易所后缀推断；crypto 旧数据只有 Binance。 */
export const inferChartExchange = (asset: ChartAssetClass, symbol?: string): string => {
  if (asset === 'stock') {
    const suffix = symbol?.split('.').pop()?.toUpperCase();
    return suffix === 'XNYS' || suffix === 'XNAS' ? 'us' : 'cn_a';
  }
  if (asset === 'futures') {
    const suffix = symbol?.split('.').pop()?.toUpperCase();
    return suffix && (FUTURES_VENUE_VALUES as readonly string[]).includes(suffix) ? suffix : DEFAULT_CHART_EXCHANGE.futures;
  }
  return DEFAULT_CHART_EXCHANGE.crypto;
};

/** 目录/归档条目的 venue 是否属于当前选中的交易所/市场。 */
export const chartVenueMatchesExchange = (asset: ChartAssetClass, exchange: string, venue?: string): boolean => {
  const upper = (venue ?? '').toUpperCase();
  if (!upper) return false;
  if (asset === 'stock') {
    return exchange === 'us' ? upper === 'XNYS' || upper === 'XNAS' : upper === 'XSHG' || upper === 'XSHE' || upper === 'BJSE';
  }
  return upper === exchange.toUpperCase();
};

export const parseChartAsset = (value: string | null | undefined): ChartAssetClass =>
  value === 'stock' || value === 'futures' ? value : 'crypto';

// 股票/期货日线通道当前只读 1d（后端 stock 分支会忽略 interval，前端必须只发 1d）
export const DAILY_PERIOD_ITEMS: ChartPeriodItem[] = [{ label: '1D', value: '1d' }];

/** 日线标的的显示时区：A 股/期货为交易所本地日（Asia/Shanghai），美股用纽约时区；crypto 由 UTC 原样处理。 */
export const chartTimeZone = (asset: ChartAssetClass | undefined, venue?: string): string | undefined => {
  if (asset === 'stock') {
    return venue === 'XNYS' || venue === 'XNAS' ? 'America/New_York' : 'Asia/Shanghai';
  }
  if (asset === 'futures') return 'Asia/Shanghai';
  return undefined;
};
