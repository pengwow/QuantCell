import { useCallback, useEffect, useState } from 'react';
import { clearMarketCatalogCache, fetchMarketCatalog } from './catalog';
import type { MarketCatalog } from './types';

export interface UseMarketCatalogResult {
  catalog: MarketCatalog | null;
  loading: boolean;
  error: string | null;
  reload: () => void;
}

export function useMarketCatalog(): UseMarketCatalogResult {
  const [catalog, setCatalog] = useState<MarketCatalog | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let alive = true;
    fetchMarketCatalog()
      .then((data) => {
        if (alive) setCatalog(data);
      })
      .catch((err: unknown) => {
        if (!alive) return;
        setCatalog(null);
        setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [version]);

  const reload = useCallback(() => {
    clearMarketCatalogCache();
    setLoading(true);
    setError(null);
    setVersion((value) => value + 1);
  }, []);

  return { catalog, loading, error, reload };
}
