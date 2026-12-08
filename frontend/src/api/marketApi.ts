import { apiRequest } from './index';
import type { MarketCatalog } from '../market/types';

export const marketApi = {
  getCatalog: (): Promise<MarketCatalog> => apiRequest.get('/markets/catalog'),
};
