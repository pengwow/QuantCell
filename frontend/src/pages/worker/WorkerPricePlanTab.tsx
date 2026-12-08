/**
 * Worker 详情「价格计划」tab：按完整 instrument_id 读取固化计划与运行态。
 * K 线行情仍使用 raw symbol，因此只在图表请求边界反解。
 */
import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, Card, Empty, Segmented, Space, Spin, Tag, Typography } from 'antd';
import { getWorkerPlan } from '../../api/pricePlanApi';
import type { WorkerPlanResponse } from '../../types/pricePlan';
import PricePlanSection from '../../components/pricePlan/PricePlanSection';
import PricePlanKlineChart from '../../components/pricePlan/PricePlanKlineChart';
import { instrumentIdToRawSymbol, type InstrumentId } from '@/utils/instrumentId';
import type { InstrumentClass } from '@/market/types';

export default function WorkerPricePlanTab({
  workerId,
  venue,
  instrumentClass,
}: {
  workerId: number;
  venue?: string | null;
  instrumentClass?: InstrumentClass | null;
}) {
  const { t } = useTranslation();
  // 图表仍走旧行情口径：exchange 小写、market_type=futures 表示永续。
  const exchange = venue ? venue.toLowerCase() : undefined;
  const marketType = instrumentClass === 'swap' ? 'futures' : instrumentClass === 'spot' ? 'spot' : undefined;
  const [resp, setResp] = useState<WorkerPlanResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<InstrumentId | null>(null);

  const currentInstrument = useMemo<InstrumentId | null>(() => {
    const list = resp?.instrument_ids ?? [];
    if (selected && list.some((item) => item.instrument_id === selected)) return selected;
    return list[0]?.instrument_id ?? resp?.instrument_id ?? null;
  }, [resp, selected]);

  useEffect(() => {
    let alive = true;
    getWorkerPlan(workerId, currentInstrument ?? undefined)
      .then((result) => {
        if (!alive) return;
        setResp(result);
        setError(null);
      })
      .catch((e) => {
        if (alive) setError(e instanceof Error ? e.message : String(e));
      });
    return () => { alive = false; };
  }, [workerId, currentInstrument]);

  useEffect(() => {
    if (!workerId) return;
    const timer = window.setInterval(() => {
      getWorkerPlan(workerId, currentInstrument ?? undefined)
        .then((result) => setResp(result))
        .catch(() => {});
    }, 10_000);
    return () => window.clearInterval(timer);
  }, [workerId, currentInstrument]);

  if (error) return <Alert type="error" message={error} />;
  if (!resp) return <Spin />;

  const instrumentStates = resp.instrument_ids ?? [];
  const isFixed = resp.state === 'fixed' && !!resp.plan;

  return (
    <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
      {instrumentStates.length > 0 && (
        <Segmented
          size="small"
          value={currentInstrument ?? undefined}
          onChange={(value) => setSelected(String(value))}
          options={instrumentStates.map((item) => ({
            label: item.instrument_id + (item.state === 'pending' ? t('pricePlan.pending_symbol') : ''),
            value: item.instrument_id,
          }))}
        />
      )}
      {!isFixed && <Empty description={t('pricePlan.detail_empty_pending')} />}
      {isFixed && (
        <Card size="small" title={t('pricePlan.detail_progress_title')}>
          <Space orientation="vertical" size="small" style={{ display: 'flex' }}>
            <Space size="small" wrap>
              <Tag color="green">{t('pricePlan.detail_state_fixed')}</Tag>
              <Typography.Text>
                {t('pricePlan.detail_ref_price', { price: resp.ref_price?.toFixed(4) ?? '—' })}
              </Typography.Text>
              <Typography.Text>
                {t('pricePlan.detail_triggered_count', {
                  n: resp.triggered_count ?? 0,
                  total: resp.plan?.levels.length ?? 0,
                })}
              </Typography.Text>
            </Space>
            {resp.next_trigger && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {t('pricePlan.detail_next_trigger', {
                  label: resp.next_trigger.label ?? resp.next_trigger.price.toFixed(4),
                  dist: resp.next_trigger.distance_pct.toFixed(2),
                })}
              </Typography.Text>
            )}
          </Space>
        </Card>
      )}
      {isFixed && (
        <PricePlanKlineChart
          symbol={currentInstrument ? instrumentIdToRawSymbol(currentInstrument) : null}
          exchange={exchange}
          marketType={marketType}
          plan={resp.plan ?? null}
          refPrice={resp.ref_price ?? null}
          triggeredIndexes={resp.triggered_indexes}
          currentPrice={resp.last_price ?? null}
        />
      )}
      {isFixed && (
        <PricePlanSection plan={resp.plan ?? null} triggeredIndexes={resp.triggered_indexes} />
      )}
    </Space>
  );
}

export function PlanSummaryChips({ workerId }: { workerId: number }) {
  const { t } = useTranslation();
  const [state, setState] = useState<WorkerPlanResponse | null>(null);

  useEffect(() => {
    let alive = true;
    getWorkerPlan(workerId)
      .then((result) => { if (alive) setState(result); })
      .catch(() => {});
    return () => { alive = false; };
  }, [workerId]);

  if (!state?.plan) return null;
  const total = state.plan.levels.length;
  const triggered = state.triggered_count ?? 0;
  const pct = total ? Math.round((triggered / total) * 100) : 0;
  return (
    <Space size={4} wrap>
      <Tag color={state.state === 'fixed' ? 'green' : 'orange'} style={{ fontSize: 11 }}>
        {state.state === 'fixed' ? t('pricePlan.chips_state_fixed') : t('pricePlan.chips_state_pending')}
      </Tag>
      <Tag style={{ fontSize: 11 }}>{t('pricePlan.chips_triggered', { n: triggered, total, p: pct })}</Tag>
    </Space>
  );
}
