/** 数据管理页共享的标的视图类型（行情标的 / 质量 / 采集共用）。 */
export interface SymbolData {
  id: string;
  symbol: string;
  baseAsset: string;
  quoteAsset: string;
  price: number | null;
  priceChange24h: number | null;
  priceChangePercent24h: number | null;
  volume24h: number | null;
  high24h: number | null;
  low24h: number | null;
  hasData: boolean;
  lastUpdateTime?: string;
  dataQuality?: 'good' | 'warning' | 'none' | 'unknown';
  /** 归档覆盖是否已落定（含查询失败）；false 时数据状态列显示转圈而不是先猜一个值 */
  qualityChecked?: boolean;
  availableIntervals: string[];
  autoUpdate: boolean;
  marketCap?: number;
  rank?: number;
}

/** 行情标的表排序字段（列表视图列头 / 分页恢复共用）。 */
export type SortField = 'symbol' | 'price' | 'change' | 'volume' | 'marketCap' | 'rank';
export type SortOrder = 'asc' | 'desc';

export interface FavoriteGroup {
  id: number;
  name: string;
  description?: string;
  color: string;
  symbolIds: string[];
  isDefault?: boolean;
  sortOrder: number;
  createdAt: string;
  updatedAt: string;
}
