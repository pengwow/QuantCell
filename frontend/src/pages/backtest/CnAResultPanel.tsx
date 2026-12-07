/** A 股结果的数据来源、费用与限制；旧结果无 metadata 时不渲染。 */
import { Alert, Card, Descriptions, Flex, Space, Tag, Typography } from 'antd';
import { useTranslation } from 'react-i18next';
import type { CnAFeeModel, CnAMetadata } from '@/types/backtest';

const { Text } = Typography;

function pct(value: number | undefined): string {
  return `${((value ?? 0) * 100).toFixed(4)}%`;
}

export default function CnAResultPanel({
  metadata,
  feeModel,
}: {
  metadata?: CnAMetadata | Record<string, CnAMetadata> | null;
  feeModel?: CnAFeeModel | null;
}) {
  const { t } = useTranslation();
  if (!metadata) return null;
  // 单品种对象自身有 spec_version；组合视图是 {ID: metadata}，不能用 `in` 收窄
  // （Record 的字符串索引签名也会让 instrument_id 被视为存在）。
  const single = metadata as CnAMetadata;
  const items: CnAMetadata[] = typeof single.spec_version === 'string'
    ? [single]
    : Object.values(metadata as Record<string, CnAMetadata>).filter(
        (item): item is CnAMetadata => Boolean(item?.instrument_id),
      );
  if (items.length === 0) return null;

  return (
    <Card size="small" title={t('cn_a_result_data')} className="qc-card">
      <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
        {items.map((item) => (
          <Descriptions key={item.instrument_id} size="small" column={2} bordered>
            <Descriptions.Item label={t('instrument_id')}>{item.instrument_id}</Descriptions.Item>
            <Descriptions.Item label={t('cn_a_result_spec')}>{item.spec_version}</Descriptions.Item>
            <Descriptions.Item label={t('cn_a_result_source')}>
              {item.source} · {item.provider_version || '—'} · {item.row_count} bars
            </Descriptions.Item>
            <Descriptions.Item label={t('cn_a_result_adjust')}>
              {item.adjust} · {item.start_date} ~ {item.end_date}
            </Descriptions.Item>
            <Descriptions.Item label={t('cn_a_result_corp_actions')} span={2}>
              <Tag color="warning">{item.corporate_actions.status}</Tag>
              {item.corporate_actions.status === 'none_detected'
                ? t('cn_a_corp_none_detected')
                : item.corporate_actions.source}
            </Descriptions.Item>
          </Descriptions>
        ))}

        {feeModel && (
          <Text type="secondary">
            {t('cn_a_result_fees')}：{t('cn_a_fee_summary', {
              commission: pct(feeModel.commission_rate),
              stamp: pct(feeModel.stamp_duty_rate),
              transfer: pct(feeModel.transfer_fee_rate),
            })}
          </Text>
        )}

        <Flex vertical gap="small">
          {items.flatMap((item) => item.limitations).filter((value, index, all) => all.indexOf(value) === index)
            .map((limitation) => (
              <Alert key={limitation} type="info" showIcon title={limitation} />
            ))}
        </Flex>
      </Space>
    </Card>
  );
}
