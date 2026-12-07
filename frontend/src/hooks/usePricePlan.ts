/**
 * 价格计划预览 hook（编辑器 tab / 创建弹窗共用）。
 * 请求使用统一 instrument_id；缓存键包含完整身份和覆盖表。
 */
import { useEffect, useRef, useState } from 'react';
import { useDebounceFn } from 'ahooks';
import { previewPricePlan } from '../api/pricePlanApi';
import type { PricePlanPreviewResponse } from '../types/pricePlan';
import type { InstrumentId } from '@/utils/instrumentId';

export interface UsePricePlanInput {
  strategyName: string | null | undefined;
  params: Record<string, unknown>;
  refPrice: number | null | undefined;
  instrumentId?: InstrumentId | null;
  paramsByInstrument?: Record<InstrumentId, Record<string, unknown>>;
}

function extractPreviewError(err: unknown): string {
  const detail = (err as { response?: { data?: { detail?: { message?: string; code?: string } | string } } })
    .response?.data?.detail;
  if (typeof detail === 'string') return detail;
  return detail?.message ?? detail?.code ?? '价格计划预览失败';
}

export function usePricePlan({
  strategyName,
  params,
  refPrice,
  instrumentId,
  paramsByInstrument,
}: UsePricePlanInput) {
  const [data, setData] = useState<PricePlanPreviewResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);
  const cacheRef = useRef<Map<string, PricePlanPreviewResponse>>(new Map());

  const key = strategyName && refPrice
    ? `${strategyName}|${instrumentId ?? ''}|${refPrice}|${JSON.stringify(params)}|${JSON.stringify(paramsByInstrument ?? {})}`
    : null;

  const fetchPlan = async (
    cacheKey: string,
    name: string,
    strategyParams: Record<string, unknown>,
    ref: number,
    currentInstrument: InstrumentId | null | undefined,
    byInstrument: Record<InstrumentId, Record<string, unknown>> | undefined,
  ) => {
    const cached = cacheRef.current.get(cacheKey);
    if (cached) {
      setData(cached);
      setError(null);
      return;
    }
    const seq = ++seqRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await previewPricePlan({
        strategy_name: name,
        params: strategyParams,
        ref_price: ref,
        instrument_id: currentInstrument ?? undefined,
        params_by_instrument: byInstrument ?? undefined,
      });
      if (seq !== seqRef.current) return;
      if (cacheRef.current.size >= 32) cacheRef.current.clear();
      cacheRef.current.set(cacheKey, res);
      setData(res);
    } catch (err) {
      if (seq !== seqRef.current) return;
      setData(null);
      setError(extractPreviewError(err));
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  };

  const { run } = useDebounceFn(
    (
      cacheKey: string,
      name: string,
      strategyParams: Record<string, unknown>,
      ref: number,
      currentInstrument: InstrumentId | null | undefined,
      byInstrument: Record<InstrumentId, Record<string, unknown>> | undefined,
    ) => {
      void fetchPlan(cacheKey, name, strategyParams, ref, currentInstrument, byInstrument);
    },
    { wait: 260 },
  );

  useEffect(() => {
    if (!key || !strategyName || !refPrice || refPrice <= 0) {
      seqRef.current += 1;
      setData(null);
      setError(null);
      setLoading(false);
      return;
    }
    run(key, strategyName, params, refPrice, instrumentId, paramsByInstrument);
    // key 已含 params/instrument/覆盖表快照；引用变化由调用方 useMemo 保证。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, strategyName, refPrice]);

  return { data, loading, error };
}
