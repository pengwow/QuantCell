import { marketApi } from '@/api/marketApi';
import type { MarketCatalog } from './types';

let catalogPromise: Promise<MarketCatalog> | null = null;

/** 模块级缓存：同一页面多个字段组只发一次请求；失败不缓存。 */
export function fetchMarketCatalog(): Promise<MarketCatalog> {
  if (!catalogPromise) {
    catalogPromise = marketApi.getCatalog().catch((error) => {
      catalogPromise = null;
      throw error;
    });
  }
  return catalogPromise;
}

export function clearMarketCatalogCache(): void {
  catalogPromise = null;
}
