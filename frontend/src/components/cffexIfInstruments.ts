/** CFFEX 股指期货（IF/IH/IC/IM）历史合约目录：专用 /data/instruments，不用 crypto 数据池/采集品种接口。 */
import { dataApi } from '@/api/dataApi';
import type { InstrumentItem } from '@/api/dataApi';
import { buildCffexIfInstrumentId } from '@/utils/instrumentId';

export const CFFEX_IF_PAGE_SIZE = 1000;

export interface CffexIfCatalogResult {
  directSymbols: string[];
  items: InstrumentItem[];
}

function isIfItem(item: InstrumentItem): boolean {
  try {
    return buildCffexIfInstrumentId(item.instrument_id, 'CFFEX') === item.instrument_id.toUpperCase();
  } catch {
    return false;
  }
}

/** 拉取全部分页，不传 status，因此 active / suspended / delisted 都保留；仅过滤 IF/IH/IC/IM。 */
export async function loadCffexIfInstruments(): Promise<CffexIfCatalogResult> {
  const items: InstrumentItem[] = [];
  const seen = new Set<string>();
  let offset = 0;
  let total = 0;

  do {
    const page = await dataApi.getInstruments({
      asset_class: 'futures',
      venue: 'CFFEX',
      limit: CFFEX_IF_PAGE_SIZE,
      offset,
    });
    total = Number(page.total) || 0;
    const batch = Array.isArray(page.items) ? page.items : [];
    for (const item of batch) {
      if (!isIfItem(item) || seen.has(item.instrument_id)) continue;
      seen.add(item.instrument_id);
      items.push(item);
    }
    offset += batch.length;
    if (batch.length === 0) break;
  } while (offset < total);

  items.sort((left, right) => left.instrument_id.localeCompare(right.instrument_id));
  return {
    items,
    directSymbols: items.map((item) => item.raw_symbol || item.instrument_id.slice(0, item.instrument_id.lastIndexOf('.'))),
  };
}
