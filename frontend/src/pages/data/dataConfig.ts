/** 数据管理页当前默认数据源/市场；后续按资产类别切换时由 descriptor 提供。 */
export const SYSTEM_CONFIG = {
  current_market_type: 'crypto',
  exchange: 'binance',
  crypto_trading_mode: 'spot',
} as const;
