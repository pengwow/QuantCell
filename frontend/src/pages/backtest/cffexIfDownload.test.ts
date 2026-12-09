import { beforeEach, describe, expect, it, vi } from 'vitest';

const { downloadCffexIfDaily } = vi.hoisted(() => ({ downloadCffexIfDaily: vi.fn() }));
vi.mock('@/api', () => ({
  backtestApi: { downloadCffexIfDaily },
}));

import { downloadCffexIfDailyBatch } from './cffexIfDownload';

describe('CFFEX IF download batch', () => {
  beforeEach(() => downloadCffexIfDaily.mockReset());

  it('逐合约调用专用端点、传递日期并汇总行数与进度', async () => {
    downloadCffexIfDaily
      .mockResolvedValueOnce({ rows_fetched: 2, rows_added: 1 })
      .mockResolvedValueOnce({ rows_fetched: 3, rows_added: 2 });
    const onProgress = vi.fn();

    const summary = await downloadCffexIfDailyBatch({
      instrumentIds: ['IF2512.CFFEX', 'IF2601.CFFEX', 'IF2512.CFFEX'],
      startDate: '2025-11-01',
      endDate: '2025-12-19',
      onProgress,
    });

    expect(downloadCffexIfDaily).toHaveBeenCalledTimes(2);
    expect(downloadCffexIfDaily).toHaveBeenNthCalledWith(1, {
      instrument_id: 'IF2512.CFFEX',
      start_date: '2025-11-01',
      end_date: '2025-12-19',
    });
    expect(summary).toEqual({ completed: 2, total: 2, rowsFetched: 5, rowsAdded: 3 });
    expect(onProgress).toHaveBeenLastCalledWith(2, 2, 'IF2601.CFFEX');
  });

  it('失败时带上完整合约身份并停止后续下载，不伪报完成', async () => {
    downloadCffexIfDaily.mockRejectedValueOnce(new Error('502 upstream'));
    const onProgress = vi.fn();

    await expect(downloadCffexIfDailyBatch({
      instrumentIds: ['IF2512.CFFEX', 'IF2601.CFFEX'],
      startDate: '2025-11-01',
      endDate: '2025-12-19',
      onProgress,
    })).rejects.toThrow('IF2512.CFFEX: 502 upstream');
    expect(downloadCffexIfDaily).toHaveBeenCalledTimes(1);
    expect(onProgress).toHaveBeenLastCalledWith(0, 2, 'IF2512.CFFEX');
  });
});
