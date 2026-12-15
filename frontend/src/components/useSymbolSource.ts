/**
 * 标的源加载/缓存：数据池 + 裸标的。
 *
 * InstrumentSelect / RawSymbolSelect 共用；按 query（exchange 统一小写）做模块级
 * Promise 缓存，失败不缓存，下一次挂载自动重试。
 */
import { useEffect, useState } from 'react';
import { dataApi } from '@/api/dataApi';
import type { DataPoolRecord } from '@/api/dataApi';

export interface SymbolSource {
  dataPools?: DataPoolRecord[];
  directSymbols?: string[];
}

const sourceCache = new Map<string, Promise<SymbolSource>>();

export function loadSymbolSource(query: Record<string, string>): Promise<SymbolSource> {
  const key = JSON.stringify(
    query.exchange ? { ...query, exchange: query.exchange.toLowerCase() } : query,
  );
  const cached = sourceCache.get(key);
  if (cached) return cached;
  const task = dataApi
    .getCollectionSymbols(query)
    .then((res) => ({ dataPools: res?.data_pools ?? [], directSymbols: res?.direct_symbols ?? [] }))
    .catch((error) => {
      console.error('[useSymbolSource] load symbols failed:', error);
      sourceCache.delete(key);
      return { dataPools: [], directSymbols: [] };
    });
  sourceCache.set(key, task);
  return task;
}

export function useSymbolSource(options: {
  source?: SymbolSource;
  query?: Record<string, string>;
  /** 期货目录由调用方走 /data/instruments；关闭后绝不请求采集/数据池品种接口。 */
  enabled?: boolean;
}): { loaded: SymbolSource | undefined; loading: boolean } {
  const { source, query = {}, enabled = true } = options;
  const queryKey = JSON.stringify(
    query.exchange ? { ...query, exchange: query.exchange.toLowerCase() } : query,
  );
  // 外部给了 source 就直接用（调用方常在 render 里现造对象，不进 state 就不会自激）
  const [remote, setRemote] = useState<SymbolSource | undefined>(undefined);

  useEffect(() => {
    if (source || !enabled) return undefined;
    let alive = true;
    void loadSymbolSource(JSON.parse(queryKey) as Record<string, string>).then((next) => {
      if (!alive) return;
      setRemote(next);
    });
    return () => {
      alive = false;
    };
  }, [source, queryKey, enabled]);

  const loaded = source ?? (!enabled ? { dataPools: [], directSymbols: [] } : remote);
  return { loaded, loading: !source && enabled && !loaded };
}
