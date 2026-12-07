/**
 * 价格计划自动预览（Worker 创建弹窗）。
 * 策略覆盖使用 instrument_id；行情/K线请求在边界反解 raw symbol。
 */
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, Button, Card, Space, Tag } from 'antd';
import PricePlanSection from './PricePlanSection';
import PricePlanKlineChart from './PricePlanKlineChart';
import { usePricePlan } from '../../hooks/usePricePlan';
import { useSymbolPrice } from '../../hooks/useSymbolPrice';
import { instrumentIdToRawSymbol, type InstrumentId } from '@/utils/instrumentId';
import type { InstrumentClass } from '@/market/types';

interface PricePlanAutoPreviewProps {
  strategyName: string;
  instrumentIds: InstrumentId[];
  venue: string | null | undefined;
  instrumentClass: InstrumentClass | null | undefined;
  params?: Record<string, unknown>;
  paramsByInstrument?: Record<InstrumentId, Record<string, unknown>>;
}

const PricePlanAutoPreview: React.FC<PricePlanAutoPreviewProps> = ({
  strategyName,
  instrumentIds,
  venue,
  instrumentClass,
  params,
  paramsByInstrument,
}) => {
  const { t } = useTranslation();
  const [active, setActive] = useState<InstrumentId | null>(null);
  const current = active != null && instrumentIds.includes(active)
    ? active
    : (instrumentIds[0] ?? null);

  // 行情端点仍是 raw symbol；venue 由当前完整身份显式提供。
  // 行情接口沿用旧口径：exchange 小写、market_type=futures 表示永续。
  const exchange = venue ? venue.toLowerCase() : undefined;
  const marketType = instrumentClass === 'swap' ? 'futures' : instrumentClass === 'spot' ? 'spot' : undefined;
  const rawSymbol = current ? instrumentIdToRawSymbol(current) : null;
  const {
    data: price,
    error: priceError,
    refetch,
  } = useSymbolPrice({ symbol: rawSymbol, marketType, exchange });

  const refPrice = price?.price ?? null;
  const { data: plan, error: planError } = usePricePlan({
    strategyName,
    params: params ?? {},
    refPrice,
    instrumentId: current,
    paramsByInstrument,
  });

  return (
    <Card size="small" title={t('pricePlan.create_self_check_title')} style={{ marginTop: 16 }}>
      <Space orientation="vertical" size="small" style={{ display: 'flex' }}>
        {!current && <Alert type="info" showIcon message={t('pricePlan.auto_need_symbol')} />}
        {instrumentIds.length > 1 && (
          <Space size={4} wrap>
            {instrumentIds.map((instrumentId) => (
              <Tag.CheckableTag
                key={instrumentId}
                checked={instrumentId === current}
                onChange={() => setActive(instrumentId)}
              >
                {instrumentId}
              </Tag.CheckableTag>
            ))}
          </Space>
        )}
        {priceError && (
          <Alert
            type="warning"
            showIcon
            message={t('pricePlan.auto_fetch_failed', { message: priceError })}
            action={<Button size="small" onClick={refetch}>{t('pricePlan.auto_retry')}</Button>}
          />
        )}
        <PricePlanKlineChart
          symbol={rawSymbol}
          exchange={exchange}
          marketType={marketType}
          plan={plan ?? null}
          refPrice={refPrice}
          height={260}
        />
        {!priceError && planError && <Alert type="warning" showIcon message={planError} />}
        <PricePlanSection plan={plan ?? null} compact maxHeight={120} />
      </Space>
    </Card>
  );
};

export default PricePlanAutoPreview;
