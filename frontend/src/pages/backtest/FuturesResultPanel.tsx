/** CFFEX IF 结果披露：规格、有效区间、账户/费用假设与结算/交割/强平流水。 */
import { Alert, Card, Descriptions, Flex, Space, Table, Tabs, Tag, Typography } from 'antd';
import { useTranslation } from 'react-i18next';
import type { ColumnsType } from 'antd/es/table';
import type { AnyMarketMetadata, FuturesAccountAssumptions, FuturesEventRecord, FuturesResult } from '@/types/backtest';
import {
  assumptionsFor,
  buildFuturesResultViews,
  coverageRange,
  effectiveRange,
  eventPrice,
  eventQuantity,
  eventTime,
  firstDefined,
  limitationsFor,
  occupiedCollateral,
  rateOrDash,
  requestedRange,
  valueOrDash,
} from './futuresResult';

const { Text } = Typography;
const NO_DATA = '—';

const REASON_MESSAGE_KEYS: Record<string, string> = {
  invalid_quantity: 'cffex_if_reason_invalid_quantity',
  invalid_price_tick: 'cffex_if_reason_invalid_price_tick',
  expired: 'cffex_if_reason_expired',
  last_trade_open: 'cffex_if_reason_last_trade_open',
  ruined: 'cffex_if_reason_ruined',
  insufficient_margin: 'cffex_if_reason_insufficient_margin',
  insufficient_depth: 'cffex_if_reason_insufficient_depth',
  unknown_instrument: 'cffex_if_reason_unknown_instrument',
  other: 'cffex_if_reason_other',
};

function rejectionReasonEntries(
  reasons: Record<string, number> | null | undefined,
): Array<[string, number]> {
  if (!reasons || typeof reasons !== 'object') return [];
  return Object.entries(reasons)
    .filter(([, count]) => Number.isFinite(count) && count > 0)
    .sort(([left], [right]) => left.localeCompare(right));
}

function EventTable({
  events,
  kind,
}: {
  events: FuturesEventRecord[] | null | undefined;
  kind: 'settlements' | 'deliveries' | 'liquidations';
}) {
  const { t } = useTranslation();
  const rows = Array.isArray(events)
    ? events.map((event, index) => ({
        ...event,
        __rowKey: String(event.timestamp ?? event.trading_date ?? event.date ?? index) + index,
      }))
    : [];

  const columns: ColumnsType<FuturesEventRecord & { __rowKey: string }> = [
    {
      title: t('cffex_if_event_time'),
      key: 'time',
      render: (_, row) => <span className="qc-mono">{eventTime(row)}</span>,
    },
    {
      title: t('cffex_if_event_contract'),
      dataIndex: 'instrument_id',
      key: 'instrument',
      render: (value: unknown) => valueOrDash(value),
    },
    {
      title: t('cffex_if_event_price'),
      key: 'price',
      align: 'right',
      render: (_, row) => <span className="qc-mono">{valueOrDash(eventPrice(row), 3)}</span>,
    },
    {
      title: t('cffex_if_event_quantity'),
      key: 'quantity',
      align: 'right',
      render: (_, row) => valueOrDash(eventQuantity(row), 0),
    },
    ...(kind === 'settlements'
      ? [{
          title: t('cffex_if_event_settlement_pnl'),
          key: 'settlementPnl',
          align: 'right' as const,
          render: (_: unknown, row: FuturesEventRecord) => valueOrDash(
            firstDefined(row.settlement_pnl, row.cash_delta, row.pnl),
          ),
        }]
      : []),
    {
      title: t('cffex_if_event_fee'),
      dataIndex: 'fee',
      key: 'fee',
      align: 'right',
      render: (value: unknown) => valueOrDash(value),
    },
    ...(kind === 'liquidations'
      ? [
          {
            title: t('cffex_if_event_margin'),
            key: 'collateralUsed',
            align: 'right' as const,
            render: (_: unknown, row: FuturesEventRecord) => valueOrDash(occupiedCollateral(row)),
          },
          {
            title: t('cffex_if_event_available'),
            dataIndex: 'available_margin',
            key: 'available',
            align: 'right' as const,
            render: (value: unknown) => valueOrDash(value),
          },
          {
            title: t('cffex_if_event_reason'),
            dataIndex: 'reason',
            key: 'reason',
            render: (value: unknown) => valueOrDash(value),
          },
        ]
      : []),
  ];

  return (
    <Space orientation="vertical" size="small" style={{ display: 'flex', width: '100%' }}>
      <Table
        size="small"
        rowKey="__rowKey"
        columns={columns}
        dataSource={rows}
        pagination={rows.length > 20 ? { pageSize: 20, showSizeChanger: false } : false}
        scroll={{ x: 'max-content' }}
        locale={{ emptyText: t('cffex_if_no_events') }}
        expandable={{
          expandedRowRender: (row) => (
            <pre style={{ margin: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
              {JSON.stringify(row, (_key, value) => (_key === '__rowKey' ? undefined : value), 2)}
            </pre>
          ),
          rowExpandable: (row) => Object.keys(row).some((key) => key !== '__rowKey'),
        }}
      />
      <Text type="secondary">{t('cffex_if_event_raw_hint')}</Text>
    </Space>
  );
}

export default function FuturesResultPanel({
  metadata,
  futures,
  feeModel,
  forceFutures,
  instrumentIds,
  selectedInstrument,
  requestedStart,
  requestedEnd,
  rejectionReasons,
}: {
  metadata?: AnyMarketMetadata | Record<string, AnyMarketMetadata> | null;
  futures?: FuturesResult | Record<string, FuturesResult> | null;
  feeModel?: FuturesAccountAssumptions | object | null;
  /** 旧结果没有 metadata/futures 时，由回测配置判定为 IF 并显示缺字段说明。 */
  forceFutures?: boolean;
  instrumentIds?: string[];
  selectedInstrument?: string;
  requestedStart?: string;
  requestedEnd?: string;
  /** 当前品种或组合视图的拒单原因计数；旧结果缺省为空。 */
  rejectionReasons?: Record<string, number> | null;
}) {
  const { t } = useTranslation();
  const views = buildFuturesResultViews({
    metadata,
    futures,
    forceFutures,
    instrumentIds,
    selectedInstrument,
  });
  if (views.length === 0) return null;
  const missingDetails = views.every((view) => !view.metadata && Object.keys(view.result).length === 0);
  const rejectionReasonsEntries = rejectionReasonEntries(rejectionReasons);

  return (
    <Card size="small" title={t('cffex_if_result_title')} className="qc-card">
      <Space orientation="vertical" size="middle" style={{ display: 'flex', width: '100%' }}>
        {missingDetails && <Alert type="warning" showIcon title={t('cffex_if_legacy_metadata_missing')} />}

        {views.map((view) => {
          const item = view.metadata;
          const result = view.result;
          const assumptions = assumptionsFor(result, feeModel);
          const multiplier = firstDefined(result.multiplier, assumptions.multiplier, item?.multiplier);
          const lastTradeDate = firstDefined(result.last_trade_date, item?.last_trade_date);
          const requested = requestedRange(item, result, requestedStart, requestedEnd);
          const effective = effectiveRange(item, result);
          const coverage = coverageRange(item);
          const limitations = limitationsFor(item, result);
          const events = [
            {
              key: 'settlements',
              label: t('cffex_if_settlements'),
              forceRender: true,
              children: <EventTable events={result.settlements} kind="settlements" />,
            },
            {
              key: 'deliveries',
              label: t('cffex_if_deliveries'),
              forceRender: true,
              children: <EventTable events={result.deliveries} kind="deliveries" />,
            },
            {
              key: 'liquidations',
              label: t('cffex_if_liquidations'),
              forceRender: true,
              children: <EventTable events={result.liquidations} kind="liquidations" />,
            },
          ];

          return (
            <Flex key={view.key} vertical gap="middle">
              {views.length > 1 && <Tag color="processing">{view.instrumentId || view.key}</Tag>}
              <Descriptions size="small" column={2} bordered>
                <Descriptions.Item label={t('instrument_id')}>
                  {view.instrumentId || item?.instrument_id || NO_DATA}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_result_spec')}>
                  {item?.spec_version || item?.raw_symbol || 'IF · CFFEX'}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_result_multiplier')}>
                  {valueOrDash(multiplier, 0)} CNY / point
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_result_last_trade')}>
                  {valueOrDash(lastTradeDate)}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_result_tick')}>
                  {valueOrDash(item?.price_tick, 1)}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_result_lot')}>
                  {item?.lot_size === null || item?.lot_size === undefined
                    ? NO_DATA
                    : `${valueOrDash(item.lot_size, 0)} lot`}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_result_currency')}>
                  {valueOrDash(firstDefined(result.currency, assumptions.currency, item?.currency))}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_result_source')}>
                  {[item?.source, item?.provider_version].filter(Boolean).join(' · ') || NO_DATA}
                  {typeof item?.row_count === 'number' ? ` · ${item.row_count} bars` : ''}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_result_requested_range')}>
                  {valueOrDash(requested.start)} ~ {valueOrDash(requested.end)}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_result_coverage')}>
                  {valueOrDash(coverage.start)} ~ {valueOrDash(coverage.end)}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_result_effective_range')}>
                  {valueOrDash(effective.start)} ~ {valueOrDash(effective.end)}
                </Descriptions.Item>
                {item?.truncation_reason && (
                  <Descriptions.Item label={t('cffex_if_result_truncation')} span={2}>
                    {item.truncation_reason}
                  </Descriptions.Item>
                )}
              </Descriptions>

              <Descriptions size="small" column={{ xs: 1, md: 3 }} bordered>
                <Descriptions.Item label={t('cffex_if_margin_occupied')}>
                  {valueOrDash(occupiedCollateral(result))}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_available_margin')}>
                  {valueOrDash(result.available_margin)}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_total_fees')}>
                  {valueOrDash(result.total_fees)}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_settlement_pnl')}>
                  {valueOrDash(result.settlement_pnl)}
                </Descriptions.Item>
                <Descriptions.Item label={t('cffex_if_realized_trade_pnl')}>
                  {valueOrDash(result.realized_trade_pnl)}
                </Descriptions.Item>
              </Descriptions>

              <Flex vertical gap="small">
                <Text type="secondary">
                  {t('cffex_if_fee_assumptions', {
                    marginRate: rateOrDash(assumptions.margin_rate),
                    maintenance: rateOrDash(assumptions.maintenance_margin_rate),
                    open: rateOrDash(assumptions.open_fee_rate),
                    close: rateOrDash(assumptions.close_fee_rate),
                    closeToday: rateOrDash(assumptions.close_today_fee_rate),
                    delivery: rateOrDash(assumptions.delivery_fee_rate),
                  })}
                </Text>
                <Text type="secondary">{t('cffex_if_pnl_not_additive')}</Text>
              </Flex>

              {rejectionReasonsEntries.length > 0 && (
                <Flex vertical gap="small">
                  <Text strong>{t('cffex_if_order_rejections')}</Text>
                  <Flex wrap gap="small">
                    {rejectionReasonsEntries.map(([reason, count]) => {
                      const messageKey = REASON_MESSAGE_KEYS[reason];
                      const label = messageKey ? t(messageKey) : reason;
                      return (
                        <Tag key={reason} color="warning">
                          {label} × {count}
                        </Tag>
                      );
                    })}
                  </Flex>
                  <Text type="secondary">{t('cffex_if_order_rejections_hint')}</Text>
                </Flex>
              )}

              <Tabs size="small" items={events} destroyOnHidden={false} />

              {limitations.map((limitation) => (
                <Alert key={limitation} type="info" showIcon title={limitation} />
              ))}
            </Flex>
          );
        })}
      </Space>
    </Card>
  );
}
