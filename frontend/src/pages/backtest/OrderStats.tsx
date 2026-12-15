/** 回测订单守门统计：接受/拒绝/撤销总数 + 可选拒单原因标签。旧结果缺字段时不渲染。 */
import { Flex, Tag, Typography } from 'antd';
import { useTranslation } from 'react-i18next';
import { rejectionReasonEntries, rejectionReasonLabel } from './rejectionReasons';

const { Text } = Typography;

function countOrZero(value: unknown): number {
  const number = Number(value);
  return Number.isFinite(number) && number > 0 ? number : 0;
}

export default function OrderStats({
  accepted,
  rejected,
  cancelled,
  reasons,
  showReasons = true,
}: {
  accepted?: number | null;
  rejected?: number | null;
  cancelled?: number | null;
  reasons?: Record<string, number> | null;
  /** 期货结果面板已有原因区，避免同一页重复展示。 */
  showReasons?: boolean;
}) {
  const { t } = useTranslation();
  const counts = {
    accepted: countOrZero(accepted),
    rejected: countOrZero(rejected),
    cancelled: countOrZero(cancelled),
  };
  const total = counts.accepted + counts.rejected + counts.cancelled;
  const reasonEntries = showReasons ? rejectionReasonEntries(reasons) : [];
  if (total === 0 && reasonEntries.length === 0) return null;

  return (
    <Flex vertical gap="small">
      <div className="bt-subhead">{t('backtest_order_stats')}</div>
      {total > 0 && (
        <Flex wrap="wrap" gap={4}>
          <span className="qc-chip quiet">{t('backtest_orders_accepted', { num: counts.accepted })}</span>
          <span className={`qc-chip ${counts.rejected > 0 ? 'warn' : 'quiet'}`}>
            {t('backtest_orders_rejected', { num: counts.rejected })}
          </span>
          <span className="qc-chip quiet">{t('backtest_orders_cancelled', { num: counts.cancelled })}</span>
        </Flex>
      )}
      {reasonEntries.length > 0 && (
        <Flex vertical gap="small">
          <Text type="secondary">{t('backtest_order_rejection_reasons')}</Text>
          <Flex wrap gap="small">
            {reasonEntries.map(([reason, count]) => (
              <Tag key={reason} color="warning">
                {rejectionReasonLabel(reason, t)} × {count}
              </Tag>
            ))}
          </Flex>
        </Flex>
      )}
    </Flex>
  );
}
