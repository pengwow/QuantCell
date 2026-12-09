/** 股票结果的数据来源、费用与限制（cn_a / us 按 market 分派）；旧结果无 metadata 时不渲染。 */
import { Alert, Card, Descriptions, Flex, Space, Tag, Typography } from 'antd';
import { useTranslation } from 'react-i18next';
import type { MarketFeeModel, MarketMetadata } from '@/types/backtest';

/** 股票面板只接受股票 metadata；期货由 FuturesResultPanel 分派。 */
type EquityMetadata = MarketMetadata | Record<string, MarketMetadata>;

const { Text } = Typography;

function pct(value: number | undefined): string {
  return `${((value ?? 0) * 100).toFixed(4)}%`;
}

export default function EquityResultPanel({
  metadata,
  feeModel,
}: {
  metadata?: EquityMetadata | null;
  feeModel?: MarketFeeModel | null;
}) {
  const { t } = useTranslation();
  if (!metadata) return null;
  // 单品种对象自身有 spec_version；组合视图是 {ID: metadata}，不能用 `in` 收窄
  // （Record 的字符串索引签名也会让 instrument_id 被视为存在）。
  const single = metadata as MarketMetadata;
  const items: MarketMetadata[] = typeof single.spec_version === 'string'
    ? [single]
    : Object.values(metadata as Record<string, MarketMetadata>).filter(
        (item): item is MarketMetadata => Boolean(item?.instrument_id),
      );
  if (items.length === 0) return null;

  // 同一回测单 venue 单 market；组合视图取首项判别渲染分支
  const isUs = items[0].market === 'us';

  return (
    <Card size="small" title={t(isUs ? 'us_result_data' : 'cn_a_result_data')} className="qc-card">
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
            {/* 公司行为区块仅 cn_a 渲染；us qfq 已含拆股分红，无 corporate_actions */}
            {item.corporate_actions && (
              <Descriptions.Item label={t('cn_a_result_corp_actions')} span={2}>
                <Tag color="warning">{item.corporate_actions.status}</Tag>
                {item.corporate_actions.status === 'none_detected'
                  ? t('cn_a_corp_none_detected')
                  : item.corporate_actions.source}
              </Descriptions.Item>
            )}
          </Descriptions>
        ))}

        {feeModel && (
          <Text type="secondary">
            {t('cn_a_result_fees')}：{isUs
              ? t('us_fee_summary', {
                  commission: pct(feeModel.commission_rate),
                  regulatory: pct(feeModel.regulatory_fee_rate),
                })
              : t('cn_a_fee_summary', {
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
