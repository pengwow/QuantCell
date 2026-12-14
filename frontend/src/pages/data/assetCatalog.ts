/**
 * 数据管理 · 资产类别 descriptor
 *
 * 页面的一级维度是资产类别，不是「市场类型」下拉。这里放 demo 已经定稿的
 * 类别元数据：venues / markets / kinds / 水位卡 / 各页签空态文案。
 * 数据源接入后，pane 只消费这份 descriptor，不再写 `if (asset === 'stock')`。
 */
export type AssetClass = 'crypto' | 'stock' | 'futures';
export type AssetTab = 'symbols' | 'collection' | 'quality' | 'archive';
export type Availability = 'ready' | 'wip' | 'plan';

export interface AssetKindSpec {
  id: string;
  labelKey: string;
  status: Availability;
}

export interface AssetWatermarkSpec {
  id: string;
  labelKey: string;
  status: Availability;
  /** 目标归档路径模板（规划卡展示，不显示 0 行） */
  path: string;
}

/** 采集规则卡：标签 + 取值（demo .dm-rule 三张） */
export interface AssetRuleSpec {
  labelKey: string;
  valueKey: string;
}

/** 质量页按类别的口径行（维度 + 说明）；接入前只读展示 */
export interface AssetQualityNote {
  dimKey: string;
  noteKey: string;
}

export interface AssetClassSpec {
  key: AssetClass;
  /** 类别名 i18n key */
  labelKey: string;
  /** 单色字母块（30px），不参与语义色 */
  mark: string;
  /** ready = 已接入；wip = 接入中 */
  status: 'ready' | 'wip';
  statusKey: string;
  /** `.qc-chip` 语义类 */
  chipClass: 'ok' | 'warn';
  /** 副行：交易所 / 能力范围 */
  subKey: string;
  /** 采集规则（采集窗口 / 增量水位 / 数据源），采集页签的三张卡 */
  rules?: AssetRuleSpec[];
  /** 资产条下方的口径说明（demo .dm-scope-note） */
  scopeKey: string;
  /** 交易日历口径（质量页的日历条） */
  calendarKey?: string;
  /** 7 维质量的口径说明（股票停牌=合法空档 / 期货换月缺口…） */
  qualityNotes?: AssetQualityNote[];
  /** 历史行情浏览的明细列模板（接入前只读展示） */
  archiveColumnsKey?: string;
  /** 归档路径模板 */
  archivePath?: string;
  /** 右侧交易状态（实时 / 盘中 / 日盘） */
  metaKey: string;
  venues: string[];
  markets: { id: string; labelKey: string }[];
  kinds: AssetKindSpec[];
  watermarks: AssetWatermarkSpec[];
  tabLabelKeys: Record<AssetTab, string>;
  tabTitleKeys: Record<AssetTab, string>;
  tabDescKeys: Record<AssetTab, string>;
}

const TAB_LABEL_KEYS: Record<AssetTab, string> = {
  symbols: 'dm_symbols_title',
  collection: 'data_collection',
  quality: 'data_quality',
  archive: 'dm_archive_browse_title',
};

const CRYPTO_KINDS: AssetKindSpec[] = [
  { id: 'kline', labelKey: 'dm_opt_kline', status: 'ready' },
  { id: 'aggTrades', labelKey: 'dm_opt_aggtrades', status: 'ready' },
  { id: 'trades', labelKey: 'dm_opt_trades', status: 'ready' },
  { id: 'bookDepth', labelKey: 'dm_opt_bookdepth', status: 'ready' },
  { id: 'bookTicker', labelKey: 'dm_opt_bookticker', status: 'ready' },
  { id: 'markPriceKlines', labelKey: 'dm_opt_mark', status: 'ready' },
  { id: 'indexPriceKlines', labelKey: 'dm_opt_index', status: 'ready' },
  { id: 'premiumIndexKlines', labelKey: 'dm_opt_premium', status: 'ready' },
  { id: 'fundingRate', labelKey: 'dm_opt_funding', status: 'ready' },
  { id: 'openInterest', labelKey: 'dm_opt_oi', status: 'ready' },
];

const STOCK_KINDS: AssetKindSpec[] = [
  { id: 'stockKline', labelKey: 'dm_kind_stock_kline', status: 'wip' },
  { id: 'adjFactor', labelKey: 'dm_kind_adj_factor', status: 'plan' },
  { id: 'corporateAction', labelKey: 'dm_kind_corporate_action', status: 'plan' },
  { id: 'fundamentals', labelKey: 'dm_kind_fundamentals', status: 'plan' },
  { id: 'stockTrades', labelKey: 'dm_kind_stock_trades', status: 'plan' },
  { id: 'stockBookDepth', labelKey: 'dm_kind_stock_bookdepth', status: 'plan' },
];

const FUTURES_KINDS: AssetKindSpec[] = [
  { id: 'futuresKline', labelKey: 'dm_kind_futures_kline', status: 'wip' },
  { id: 'mainContinuous', labelKey: 'dm_kind_main_continuous', status: 'plan' },
  { id: 'contractSpec', labelKey: 'dm_kind_contract_spec', status: 'plan' },
  { id: 'futuresOpenInterest', labelKey: 'dm_kind_futures_oi', status: 'plan' },
  { id: 'basis', labelKey: 'dm_kind_basis', status: 'plan' },
  { id: 'warehouseReceipt', labelKey: 'dm_kind_warehouse_receipt', status: 'plan' },
];

export const ASSET_CLASSES: AssetClassSpec[] = [
  {
    key: 'crypto',
    labelKey: 'dm_asset_crypto',
    mark: 'CR',
    status: 'ready',
    statusKey: 'dm_asset_ready',
    chipClass: 'ok',
    subKey: 'dm_asset_crypto_sub',
    scopeKey: 'dm_scope_crypto',
    metaKey: 'dm_asset_crypto_trading',
    venues: ['BINANCE', 'OKX'],
    markets: [
      { id: 'spot', labelKey: 'dm_mkt_spot' },
      { id: 'um', labelKey: 'dm_mkt_um' },
      { id: 'cm', labelKey: 'dm_mkt_cm' },
    ],
    kinds: CRYPTO_KINDS,
    rules: [
      { labelKey: 'dm_rule_window', valueKey: 'dm_rule_crypto_window' },
      { labelKey: 'dm_rule_watermark', valueKey: 'dm_rule_crypto_watermark' },
      { labelKey: 'dm_rule_source', valueKey: 'dm_rule_crypto_source' },
    ],
    watermarks: [
      { id: 'kline', labelKey: 'dm_opt_kline', status: 'ready', path: 'crypto/{market}/klines/{interval}/{symbol}.parquet' },
      { id: 'fundingRate', labelKey: 'dm_opt_funding', status: 'ready', path: 'fundingRate/{market}/{symbol}/*.parquet' },
      { id: 'markPriceKlines', labelKey: 'dm_opt_mark', status: 'ready', path: 'crypto/{market}/klines/{interval}/{symbol}.parquet' },
      { id: 'aggTrades', labelKey: 'dm_opt_aggtrades', status: 'ready', path: 'archive/aggTrades/{market}/{symbol}/*.zip' },
    ],
    tabLabelKeys: TAB_LABEL_KEYS,
    tabTitleKeys: {
      symbols: 'dm_symbols_title',
      collection: 'data_collection',
      quality: 'data_quality',
      archive: 'dm_archive_browse_title',
    },
    tabDescKeys: {
      symbols: 'dm_asset_symbols_desc',
      collection: 'dm_asset_collection_desc',
      quality: 'dm_asset_quality_desc',
      archive: 'dm_asset_archive_desc',
    },
  },
  {
    key: 'stock',
    labelKey: 'dm_asset_stock',
    mark: 'ST',
    status: 'wip',
    // 目录已真实可用（能搜能翻页），只有采集没接；标成「接入中」会让人以为整页没通
    statusKey: 'dm_asset_catalog_ready',
    chipClass: 'warn',
    subKey: 'dm_asset_stock_sub',
    scopeKey: 'dm_scope_stock',
    calendarKey: 'dm_calendar_stock',
    qualityNotes: [
      { dimKey: 'dm_qdim_continuity', noteKey: 'dm_qnote_stock_continuity' },
      { dimKey: 'dm_qdim_consistency', noteKey: 'dm_qnote_stock_consistency' },
      { dimKey: 'dm_qdim_validity', noteKey: 'dm_qnote_stock_validity' },
    ],
    archiveColumnsKey: 'dm_archive_cols_stock',
    archivePath: 'stock/{venue}/klines/1d/{code}.parquet',
    metaKey: 'dm_asset_stock_trading',
    venues: ['XSHG', 'XSHE', 'BJSE', 'XNYS', 'XNAS'],
    markets: [
      { id: 'main', labelKey: 'dm_board_main' },
      { id: 'gem', labelKey: 'dm_board_gem' },
      { id: 'star', labelKey: 'dm_board_star' },
      { id: 'bse', labelKey: 'dm_board_bse' },
      { id: 'us', labelKey: 'dm_market_us' },
    ],
    kinds: STOCK_KINDS,
    rules: [
      { labelKey: 'dm_rule_window', valueKey: 'dm_rule_stock_window' },
      { labelKey: 'dm_rule_watermark', valueKey: 'dm_rule_stock_watermark' },
      { labelKey: 'dm_rule_source', valueKey: 'dm_rule_stock_source' },
    ],
    watermarks: [
      { id: 'stockKline', labelKey: 'dm_kind_stock_kline', status: 'wip', path: 'stock/{venue}/klines/{interval}/{code}.parquet' },
      { id: 'adjFactor', labelKey: 'dm_kind_adj_factor', status: 'plan', path: 'stock/{venue}/adj_factor/{code}.parquet' },
      { id: 'corporateAction', labelKey: 'dm_kind_corporate_action', status: 'plan', path: 'stock/{venue}/corporate_actions/{code}.parquet' },
      { id: 'fundamentals', labelKey: 'dm_kind_fundamentals', status: 'plan', path: 'stock/{venue}/fundamentals/{code}.json' },
    ],
    tabLabelKeys: TAB_LABEL_KEYS,
    tabTitleKeys: {
      symbols: 'dm_asset_symbols_pending',
      collection: 'dm_asset_collection_pending',
      quality: 'dm_asset_quality_pending',
      archive: 'dm_asset_archive_pending',
    },
    tabDescKeys: {
      symbols: 'dm_asset_symbols_desc',
      collection: 'dm_asset_collection_desc',
      quality: 'dm_asset_quality_desc',
      archive: 'dm_asset_archive_desc',
    },
  },
  {
    key: 'futures',
    labelKey: 'dm_asset_futures',
    mark: 'FU',
    status: 'wip',
    statusKey: 'dm_asset_catalog_ready',
    chipClass: 'warn',
    subKey: 'dm_asset_futures_sub',
    scopeKey: 'dm_scope_futures',
    calendarKey: 'dm_calendar_futures',
    qualityNotes: [
      { dimKey: 'dm_qdim_continuity', noteKey: 'dm_qnote_futures_continuity' },
      { dimKey: 'dm_qdim_consistency', noteKey: 'dm_qnote_futures_consistency' },
      { dimKey: 'dm_qdim_validity', noteKey: 'dm_qnote_futures_validity' },
    ],
    archiveColumnsKey: 'dm_archive_cols_futures',
    archivePath: 'futures/{venue}/klines/1d/{contract}.parquet',
    metaKey: 'dm_asset_futures_trading',
    venues: ['CFFEX', 'SHFE', 'DCE', 'CZCE', 'INE', 'GFEX'],
    markets: [
      { id: 'index', labelKey: 'dm_product_index' },
      { id: 'commodity', labelKey: 'dm_product_commodity' },
      { id: 'bond', labelKey: 'dm_product_bond' },
    ],
    kinds: FUTURES_KINDS,
    rules: [
      { labelKey: 'dm_rule_window', valueKey: 'dm_rule_futures_window' },
      { labelKey: 'dm_rule_watermark', valueKey: 'dm_rule_futures_watermark' },
      { labelKey: 'dm_rule_source', valueKey: 'dm_rule_futures_source' },
    ],
    watermarks: [
      { id: 'futuresKline', labelKey: 'dm_kind_futures_kline', status: 'wip', path: 'futures/{venue}/klines/{interval}/{contract}.parquet' },
      { id: 'futuresOpenInterest', labelKey: 'dm_kind_futures_oi', status: 'plan', path: 'futures/{venue}/oi/{contract}.parquet' },
      { id: 'contractSpec', labelKey: 'dm_kind_contract_spec', status: 'plan', path: 'futures/{venue}/contract_spec/{contract}.json' },
      { id: 'mainContinuous', labelKey: 'dm_kind_main_continuous', status: 'plan', path: 'futures/{venue}/main/{product}.parquet' },
    ],
    tabLabelKeys: TAB_LABEL_KEYS,
    tabTitleKeys: {
      symbols: 'dm_asset_symbols_pending',
      collection: 'dm_asset_collection_pending',
      quality: 'dm_asset_quality_pending',
      archive: 'dm_asset_archive_pending',
    },
    tabDescKeys: {
      symbols: 'dm_asset_symbols_desc',
      collection: 'dm_asset_collection_desc',
      quality: 'dm_asset_quality_desc',
      archive: 'dm_asset_archive_desc',
    },
  },
];

export const ASSET_CLASS_BY_KEY: Record<AssetClass, AssetClassSpec> = Object.fromEntries(
  ASSET_CLASSES.map((a) => [a.key, a]),
) as Record<AssetClass, AssetClassSpec>;

/** URL `?asset=` 白名单：缺省 / 非法值一律回落 crypto（加密零回归） */
export function parseAssetClass(value: string | null | undefined): AssetClass {
  return value === 'stock' || value === 'futures' ? value : 'crypto';
}
