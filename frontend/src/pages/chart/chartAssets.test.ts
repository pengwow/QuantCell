import { describe, expect, it } from 'vitest';
import {
  CHART_EXCHANGE_OPTIONS,
  DAILY_PERIOD_ITEMS,
  DEFAULT_CHART_EXCHANGE,
  chartTimeZone,
  chartVenueMatchesExchange,
  inferChartExchange,
  normalizeChartExchange,
  parseChartAsset,
} from './chartAssets';
import { formatBarDate } from '../../components/chart/chartConstants';

describe('chartAssets', () => {
  it('crypto 是缺省资产；stock/futures 仅由 URL 值识别', () => {
    expect(parseChartAsset(null)).toBe('crypto');
    expect(parseChartAsset('')).toBe('crypto');
    expect(parseChartAsset('crypto')).toBe('crypto');
    expect(parseChartAsset('stock')).toBe('stock');
    expect(parseChartAsset('futures')).toBe('futures');
    expect(parseChartAsset('unknown')).toBe('crypto');
  });

  it('ST/FU 只暴露 1D 周期', () => {
    expect(DAILY_PERIOD_ITEMS).toEqual([{ label: '1D', value: '1d' }]);
  });

  it('交易所默认值与选项覆盖三类资产', () => {
    expect(DEFAULT_CHART_EXCHANGE).toEqual({ crypto: 'binance', stock: 'cn_a', futures: 'CFFEX' });
    expect(CHART_EXCHANGE_OPTIONS.crypto.map(option => option.value)).toEqual(['binance', 'okx']);
    expect(CHART_EXCHANGE_OPTIONS.stock.map(option => option.value)).toEqual(['cn_a', 'us']);
    expect(CHART_EXCHANGE_OPTIONS.futures.map(option => option.value)).toEqual(['CFFEX', 'SHFE', 'DCE', 'CZCE', 'INE', 'GFEX']);
  });

  it('交易所值归一与旧偏好推断', () => {
    expect(normalizeChartExchange('stock', 'us')).toBe('us');
    expect(normalizeChartExchange('stock', 'bad')).toBe('cn_a');
    expect(normalizeChartExchange('futures', 'shfe')).toBe('SHFE');
    expect(normalizeChartExchange('futures', 'NOPE')).toBe('CFFEX');
    expect(normalizeChartExchange('crypto', 'OKX')).toBe('okx');
    expect(inferChartExchange('stock', 'AAPL.XNAS')).toBe('us');
    expect(inferChartExchange('stock', '600519.XSHG')).toBe('cn_a');
    expect(inferChartExchange('futures', 'RB2605.SHFE')).toBe('SHFE');
    expect(inferChartExchange('futures', 'IH2512.CFFEX')).toBe('CFFEX');
    expect(inferChartExchange('crypto', 'ETH/USDT')).toBe('binance');
  });

  it('目录条目 venue 必须匹配当前交易所/市场', () => {
    expect(chartVenueMatchesExchange('crypto', 'okx', 'OKX')).toBe(true);
    expect(chartVenueMatchesExchange('crypto', 'okx', 'BINANCE')).toBe(false);
    expect(chartVenueMatchesExchange('stock', 'us', 'XNAS')).toBe(true);
    expect(chartVenueMatchesExchange('stock', 'us', 'XSHG')).toBe(false);
    expect(chartVenueMatchesExchange('stock', 'cn_a', 'XSHG')).toBe(true);
    expect(chartVenueMatchesExchange('stock', 'cn_a', 'XNYS')).toBe(false);
    expect(chartVenueMatchesExchange('futures', 'SHFE', 'SHFE')).toBe(true);
    expect(chartVenueMatchesExchange('futures', 'SHFE', 'DCE')).toBe(false);
  });

  it('日线时区：A 股/期货上海，美股纽约，crypto 不覆盖（沿用 UTC）', () => {
    expect(chartTimeZone('crypto')).toBeUndefined();
    expect(chartTimeZone('stock', 'XSHG')).toBe('Asia/Shanghai');
    expect(chartTimeZone('stock', 'XNAS')).toBe('America/New_York');
    expect(chartTimeZone('stock', 'XNYS')).toBe('America/New_York');
    expect(chartTimeZone('futures', 'CFFEX')).toBe('Asia/Shanghai');
  });

  it('日线日期按交易所时区显示，不因 UTC 零点退回前一天', () => {
    // 600519 日线：2026-11-10 00:00 Asia/Shanghai = 2026-11-09 16:00 UTC
    const cnDaily = Date.UTC(2026, 10, 9, 16, 0);
    expect(formatBarDate(cnDaily, 'Asia/Shanghai')).toBe('2026-11-10');
    expect(formatBarDate(cnDaily, 'UTC')).toBe('2026-11-09');
    // IH2512 日线：2025-12-01 00:00 Asia/Shanghai
    const futuresDaily = Date.UTC(2025, 10, 30, 16, 0);
    expect(formatBarDate(futuresDaily, chartTimeZone('futures', 'CFFEX')!)).toBe('2025-12-01');
    // 美股日线：2026-11-10 00:00 America/New_York (EST) = 05:00 UTC
    const usDaily = Date.UTC(2026, 10, 10, 5, 0);
    expect(formatBarDate(usDaily, chartTimeZone('stock', 'XNYS')!)).toBe('2026-11-10');
  });
});
