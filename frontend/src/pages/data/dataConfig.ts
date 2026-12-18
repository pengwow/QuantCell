import {
  buildInstrumentIdForMarket,
  InstrumentIdError,
  type InstrumentId,
} from '@/utils/instrumentId';
import { dataApi } from '@/api/dataApi';
import type { InstrumentItem, InstrumentListData } from '@/api/dataApi';

/** 数据管理页当前默认数据源/市场；后续按资产类别切换时由 descriptor 提供。 */

export const SYSTEM_CONFIG = {
  current_market_type: 'crypto',
  exchange: 'binance',
  crypto_trading_mode: 'spot',
} as const;

/** 快捷采集只发后端 DownloadCryptoRequest 允许的字段，旧 symbols/exchange 等会被 extra=forbid 拒绝。 */
export interface QuickCollectInput {
  symbols: string[];
  exchange: string;
  /** 当前系统现货/合约口径；与单行采集保持一致。 */
  tradingMode: string;
  dataType: string;
  mode: 'inc' | 'full';
  intervals: string[];
  start: string;
  end: string;
  maxWorkers?: number;
}

export type QuickCollectRequest = {
  instrument_ids: InstrumentId[];
  interval: string[];
  start: string;
  end: string;
  max_workers: number;
  mode: 'inc' | 'full';
  data_type: string;
};

/**
 * 把行情页的 raw symbol 转成完整 instrument_id。任一标的无法识别时直接抛错，
 * 由调用方提示并中止整批，避免只提交一部分标的。
 */
export function buildQuickCollectRequest(input: QuickCollectInput): QuickCollectRequest {
  // 空选择在调用方已拦截；这里兜底避免纯函数产出一个注定被后端拒绝的空 ID 请求
  if (input.symbols.length === 0) {
    throw new InstrumentIdError('INVALID_INSTRUMENT_ID');
  }
  const instrumentClass = input.tradingMode === 'spot' ? 'spot' : 'swap';
  const instrumentIds = input.symbols.map((symbol) =>
    buildInstrumentIdForMarket(symbol, 'crypto', input.exchange, instrumentClass),
  );
  return {
    instrument_ids: [...new Set(instrumentIds)],
    interval: input.intervals,
    start: input.start,
    end: input.end,
    max_workers: input.maxWorkers ?? 4,
    mode: input.mode,
    data_type: input.dataType,
  };
}

/**
 * 数据管理页的目录下拉 / 自选候选要的是全量目录。后端 limit 上限 1000，只拉一页会让
 * 股票（5000+）丢多数标的、「全部标的」计数也被截断；这里按页拼到不满一页或 10000 上限。
 */
export async function fetchAllInstruments(params: {
  asset_class: 'crypto' | 'stock' | 'futures';
  market?: 'cn_a' | 'us';
  status?: InstrumentItem['status'];
}): Promise<InstrumentListData> {
  const items: InstrumentItem[] = [];
  let total = 0;
  for (let offset = 0; offset < 10000; offset += 1000) {
    const data = await dataApi.getInstruments({ ...params, limit: 1000, offset });
    const page = data?.items ?? [];
    total = data?.total ?? total;
    items.push(...page);
    if (page.length < 1000) break;
  }
  return { items, total: total || items.length };
}
