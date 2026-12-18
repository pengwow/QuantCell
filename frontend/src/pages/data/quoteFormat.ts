/** Quote cell formatters for stock/futures symbol tables: missing values render as a dash, never 0. */

export const formatQuotePrice = (value?: number | null): string => {
  if (value == null || !Number.isFinite(value)) return '—';
  return value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
};

export const formatQuoteChangePercent = (value?: number | null): string => {
  if (value == null || !Number.isFinite(value)) return '—';
  return `${value >= 0 ? '+' : ''}${value.toFixed(2)}%`;
};

/** Compact number format shared by volume and turnover (CN A-share volume in shares, turnover in CNY; futures volume in lots). */
export const formatQuoteVolume = (value?: number | null): string => {
  if (value == null || !Number.isFinite(value)) return '—';
  return value.toLocaleString('zh-CN', { notation: 'compact', maximumFractionDigits: 2 });
};

export const formatQuoteOpenInterest = (value?: number | null): string => {
  if (value == null || !Number.isFinite(value)) return '—';
  return value.toLocaleString('zh-CN', { maximumFractionDigits: 0 });
};

export const quoteChangeClass = (value?: number | null): string => {
  if (value == null || !Number.isFinite(value)) return 'qc-cell-none';
  return value >= 0 ? 'qc-cell-up' : 'qc-cell-down';
};
