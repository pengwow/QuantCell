/**
 * 按统一合约身份覆盖策略参数：每个 instrument_id 一个「覆盖参数」入口。
 * 留空 = 删除该键 = 继承公共值（与提交过滤口径一致）；受控组件，value 不含空值键。
 */
import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Badge, Button, Flex, Popover, Space, Typography } from 'antd';
import type { StrategyParam } from '../../types/backtest';
import type { InstrumentId } from '@/utils/instrumentId';
import { renderStrategyParamInput } from './paramInput';

export interface InstrumentParamOverridesProps {
  schema: StrategyParam[];
  instrumentIds: InstrumentId[];
  value: Record<InstrumentId, Record<string, unknown>>;
  onChange: (v: Record<InstrumentId, Record<string, unknown>>) => void;
  baseValues: Record<string, unknown>;
  disabled?: boolean;
}

const cleanOverrides = (raw: Record<string, unknown>): Record<string, unknown> =>
  Object.fromEntries(
    Object.entries(raw).filter(([, v]) => v !== '' && v !== null && v !== undefined),
  );

export default function InstrumentParamOverrides({
  schema, instrumentIds, value, onChange, baseValues, disabled,
}: InstrumentParamOverridesProps) {
  const { t } = useTranslation();
  const [openInstrument, setOpenInstrument] = useState<InstrumentId | null>(null);

  const counts = useMemo(() => {
    const out: Record<InstrumentId, number> = {};
    for (const instrumentId of instrumentIds) {
      out[instrumentId] = Object.keys(value[instrumentId] ?? {}).length;
    }
    return out;
  }, [instrumentIds, value]);

  const updateInstrument = (instrumentId: InstrumentId, patch: Record<string, unknown>) => {
    onChange({
      ...value,
      [instrumentId]: cleanOverrides({ ...(value[instrumentId] ?? {}), ...patch }),
    });
  };

  if (!schema.length || !instrumentIds.length) return null;

  const form = (instrumentId: InstrumentId) => (
    <Space orientation="vertical" size="small" style={{ display: 'flex', width: 340 }}>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        {t('strategyParams.inherit_hint')}
      </Typography.Text>
      {schema.map((p) => (
        <Flex key={p.name} align="center" gap={8} justify="space-between">
          <Typography.Text style={{ minWidth: 110, fontSize: 12 }}>{p.name}</Typography.Text>
          <div style={{ flex: 1 }}>
            {renderStrategyParamInput(
              p,
              t,
              value[instrumentId]?.[p.name],
              (v) => updateInstrument(instrumentId, { [p.name]: v }),
              baseValues[p.name],
            )}
          </div>
        </Flex>
      ))}
    </Space>
  );

  return (
    <Flex gap="small" wrap>
      {instrumentIds.map((instrumentId) => (
        <Popover
          key={instrumentId}
          trigger="click"
          open={openInstrument === instrumentId}
          onOpenChange={(open) => setOpenInstrument(open ? instrumentId : null)}
          title={t('strategyParams.override_title', { symbol: instrumentId })}
          content={form(instrumentId)}
        >
          <Badge count={counts[instrumentId]} size="small" offset={[2, -2]}>
            <Button size="small" disabled={disabled}>
              {instrumentId} · {t('strategyParams.override_button')}
            </Button>
          </Badge>
        </Popover>
      ))}
    </Flex>
  );
}
