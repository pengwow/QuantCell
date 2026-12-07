/**
 * 存储用量展示口径：kind → 数据类型下拉同源 i18n 标签 + 体积格式。
 *
 * 原来这套逻辑在「存储用量」卡里；卡下线后数据整体搬进右上角「存储报告」弹窗，
 * 标签与体积格式必须与卡内保持一致（左侧名字、右侧大小都不改口径）。
 */
export const STORAGE_KIND_LABEL_KEY: Record<string, string> = {
  kline: 'dm_opt_kline',
  markPriceKlines: 'dm_opt_mark',
  indexPriceKlines: 'dm_opt_index',
  premiumIndexKlines: 'dm_opt_premium',
  aggTrades: 'dm_opt_aggtrades',
  trades: 'dm_opt_trades',
  bookDepth: 'dm_opt_bookdepth',
  bookTicker: 'dm_opt_bookticker',
  fundingRate: 'dm_opt_funding',
  openInterest: 'dm_opt_oi',
};

/** 体积：GB/TB 为主（demo 口径），小目录落到 KB/MB；0 显示 `0 B`（不拿「—」冒充） */
export function formatBytes(bytes?: number | null): string {
  if (!Number.isFinite(bytes ?? NaN) || (bytes ?? 0) <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes as number;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${index === 0 || value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[index]}`;
}
