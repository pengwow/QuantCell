import { useMemo } from 'react';
import type { ReactNode } from 'react';

export interface ArchiveColumn {
  title: string;
  dataIndex: string;
  key: string;
  width?: number;
  ellipsis?: boolean;
  align?: 'left' | 'right' | 'center';
  render: (v: unknown) => ReactNode;
}

const TIME_KEYS = new Set(['timestamp', 'time', 'open_time', 'close_time', 'first_update_id', 'last_update_id']);

/**
 * 归档明细列：按行字段动态生成（归档 7 种 kind 字段各不相同）。
 * 加密 parquet 行与 A 股 SQLite 行共用，列宽 / 对齐 / mono 口径只维护这一份。
 */
export function useArchiveColumns(rows: Array<Record<string, unknown>>): ArchiveColumn[] {
  return useMemo(() => {
    if (rows.length === 0) return [];
    const keys = Object.keys(rows[0] ?? {});
    return keys.map((k) => {
      const sample = rows.slice(0, 5).map((r) => r[k]);
      const isNumeric = sample.every((v) => v === null || typeof v === 'number');
      let width = 120;
      if (TIME_KEYS.has(k) || k === 'symbol') width = 150;
      else if (isNumeric) width = 130;
      else if (k === 'side' || k === 'is_buyer_maker') width = 90;
      return {
        title: k,
        dataIndex: k,
        key: k,
        width,
        ellipsis: true,
        align: (isNumeric ? 'right' : 'left') as 'left' | 'right',
        render: (v: unknown) => {
          if (v === null || v === undefined || v === '') return <span className="qc-cell-none">—</span>;
          if (typeof v === 'boolean') return <span>{v ? 'true' : 'false'}</span>;
          if (isNumeric || TIME_KEYS.has(k)) {
            return <span className="qc-mono">{typeof v === 'number' ? v.toLocaleString() : String(v)}</span>;
          }
          return <span className="qc-cell-id">{String(v)}</span>;
        },
      };
    });
  }, [rows]);
}
