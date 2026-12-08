/**
 * Worker 启动确认：ref_prices 与策略覆盖均以完整 instrument_id 为键；
 * 实时行情/K线请求在边界反解 raw symbol。
 */
import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, Segmented, Space, Typography } from 'antd';
import { fetchLatestPrice } from '../../api/pricePlanApi';
import { usePricePlan } from '../../hooks/usePricePlan';
import PricePlanKlineChart from '../pricePlan/PricePlanKlineChart';
import PricePlanSection from '../pricePlan/PricePlanSection';
import { instrumentIdToRawSymbol, type InstrumentId } from '@/utils/instrumentId';
import type { InstrumentClass } from '@/market/types';

interface StartPlanConfirmProps {
  strategyName: string;
  instrumentIds: InstrumentId[];
  venue: string | null;
  instrumentClass: InstrumentClass | null;
  params: Record<string, unknown>;
  paramsByInstrument?: Record<InstrumentId, Record<string, unknown>>;
  refPricesRef: { current: Record<InstrumentId, number | null> };
}

function extractPriceError(err: unknown): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  if (typeof detail === 'string' && detail) return detail;
  if (detail && typeof detail === 'object') {
    const d = detail as { message?: string; code?: string };
    return d.message ?? d.code ?? '';
  }
  return err instanceof Error ? err.message : String(err ?? '');
}

const StartPlanConfirm: React.FC<StartPlanConfirmProps> = ({
  strategyName,
  instrumentIds,
  venue,
  instrumentClass,
  params,
  paramsByInstrument,
  refPricesRef,
}) => {
  const { t } = useTranslation();
  const [selected, setSelected] = useState<InstrumentId | null>(null);
  const current = selected != null && instrumentIds.includes(selected)
    ? selected
    : (instrumentIds[0] ?? null);

  // 行情接口沿用旧口径：exchange 小写、market_type=futures 表示永续。
  const exchange = venue ? venue.toLowerCase() : null;
  const marketType = instrumentClass === 'swap' ? 'futures' : instrumentClass === 'spot' ? 'spot' : null;
  const [prices, setPrices] = useState<Record<InstrumentId, number | null>>({});
  const [errors, setErrors] = useState<Record<InstrumentId, string>>({});
  const [loading, setLoading] = useState(false);
  const instrumentIdsKey = instrumentIds.join('|');

  useEffect(() => {
    if (!exchange || !marketType || !instrumentIdsKey) return;
    let alive = true;
    const ids = instrumentIdsKey.split('|') as InstrumentId[];
    const loadPrices = async () => {
      setLoading(true);
      setErrors({});
      const results = await Promise.allSettled(
        ids.map((instrumentId) => fetchLatestPrice({
          symbol: instrumentIdToRawSymbol(instrumentId),
          market_type: marketType,
          exchange,
        })),
      );
      if (!alive) return;
      const nextPrices: Record<InstrumentId, number | null> = {};
      const nextErrors: Record<InstrumentId, string> = {};
      results.forEach((result, index) => {
        const instrumentId = ids[index];
        if (result.status === 'fulfilled' && result.value.price > 0) {
          nextPrices[instrumentId] = result.value.price;
        } else {
          nextPrices[instrumentId] = null;
          nextErrors[instrumentId] = result.status === 'rejected'
            ? extractPriceError(result.reason)
            : '';
        }
        refPricesRef.current[instrumentId] = nextPrices[instrumentId];
      });
      setPrices(nextPrices);
      setErrors(nextErrors);
    };
    void loadPrices().finally(() => {
      if (alive) setLoading(false);
    });
    return () => { alive = false; };
  }, [instrumentIdsKey, exchange, marketType, refPricesRef]);

  const refPrice = current ? prices[current] ?? null : null;
  const { data: plan, error: planError } = usePricePlan({
    strategyName,
    params,
    refPrice,
    instrumentId: current,
    paramsByInstrument,
  });

  const firstInstrument = instrumentIds[0];
  const firstError = firstInstrument ? errors[firstInstrument] : undefined;
  const waitingPrice = refPrice == null && !loading && !firstError;

  return (
    <Space orientation="vertical" size="small" style={{ display: 'flex' }}>
      {instrumentIds.length > 1 && (
        <Segmented
          size="small"
          value={current ?? undefined}
          onChange={(value) => setSelected(String(value))}
          options={instrumentIds.map((instrumentId) => ({
            label: instrumentId,
            value: instrumentId,
          }))}
        />
      )}
      <Space size="small" wrap>
        <Typography.Text type="secondary">{t('pricePlan.worker_ref_price')}</Typography.Text>
        <Typography.Text strong>
          {refPrice != null ? refPrice : loading ? '...' : '-'}
        </Typography.Text>
        {current && <Typography.Text type="secondary">{current}</Typography.Text>}
      </Space>
      {firstError && (
        <Alert
          type="warning"
          showIcon
          message={t('pricePlan.start_price_missing_hint', { symbol: firstInstrument })}
        />
      )}
      {planError && <Alert type="warning" showIcon message={planError} />}
      {waitingPrice && <Alert type="info" showIcon message={t('pricePlan.kline_waiting_price')} />}
      <PricePlanKlineChart
        symbol={current ? instrumentIdToRawSymbol(current) : null}
        exchange={exchange}
        marketType={marketType}
        plan={plan ?? null}
        refPrice={refPrice}
        height={300}
      />
      <PricePlanSection plan={plan ?? null} compact maxHeight={140} />
    </Space>
  );
};

export default StartPlanConfirm;
