import { backtestApi } from '@/api';

export interface CffexIfDownloadSummary {
  completed: number;
  total: number;
  rowsFetched: number;
  rowsAdded: number;
}

/** 唯一的 IF 下载实现：回测缺失预检和独立下载弹窗都调用这里。 */
export async function downloadCffexIfDailyBatch(params: {
  instrumentIds: string[];
  startDate: string;
  endDate: string;
  onProgress?: (completed: number, total: number, currentInstrumentId: string) => void;
}): Promise<CffexIfDownloadSummary> {
  const ids = [...new Set(params.instrumentIds.filter(Boolean))];
  let rowsFetched = 0;
  let rowsAdded = 0;

  for (let index = 0; index < ids.length; index += 1) {
    const instrumentId = ids[index];
    params.onProgress?.(index, ids.length, instrumentId);
    try {
      const result = await backtestApi.downloadCffexIfDaily({
        instrument_id: instrumentId,
        start_date: params.startDate,
        end_date: params.endDate,
      });
      rowsFetched += Number(result?.rows_fetched) || 0;
      rowsAdded += Number(result?.rows_added) || 0;
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      throw new Error(`${instrumentId}: ${detail}`);
    }
    params.onProgress?.(index + 1, ids.length, instrumentId);
  }

  return { completed: ids.length, total: ids.length, rowsFetched, rowsAdded };
}
