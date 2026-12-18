import { useEffect, useState } from 'react';
import { App as AntdApp, Descriptions, Drawer, Space, Spin, Table } from 'antd';
import type { TableProps } from 'antd';
import dayjs from 'dayjs';
import { modelApi, type ModelDetail, type ModelFeatureSpec, type UnifiedModelRow } from '@/api/modelApi';
import { useTranslation } from 'react-i18next';

// walk_forward aggregate 嵌套对象展平为带前缀键后逐行展示(自 ModelRegistry.tsx 原样迁入)
const flattenKv = (obj: Record<string, unknown>, prefix = ''): Record<string, string> =>
  Object.fromEntries(
    Object.entries(obj).map(([key, value]) =>
      value != null && typeof value === 'object' && !Array.isArray(value)
        ? [prefix + key, JSON.stringify(value)]
        : [prefix + key, value == null ? '-' : String(value)],
    ),
  );

// 「训练元数据」只列采集/训练口径；features / observation_stats 等大字段已在规格与特征表里展示。
// 数值/文案保留接口原键（与 metrics / walk_forward 段同口径），不做臆测翻译。
const TRAINING_META_KEYS = [
  'instrument_id',
  'symbol',
  'interval',
  'candle_type',
  'data_type',
  'reward_type',
  'reward_terms',
  'transaction_cost',
  'total_timesteps',
  'elapsed_seconds',
  'obs_mode',
  'obs_window',
  'obs_features',
] as const;

// 与 UnifiedModelTable 的 StatusChip 同口径（外层展开与抽屉里的状态必须一致）
function rowStatusText(row: UnifiedModelRow, t: (key: string) => string): string {
  if (row.registered && row.size_mb == null) return t('umt_status_missing');
  if (!row.registered) return t('umt_status_unregistered');
  return row.stage || 'staging';
}

interface ModelDetailDrawerProps {
  row: UnifiedModelRow | null;
  onClose: () => void;
}

export default function ModelDetailDrawer({ row, onClose }: ModelDetailDrawerProps) {
  const { message } = AntdApp.useApp();
  const { t } = useTranslation();
  const [detail, setDetail] = useState<ModelDetail | null>(null);
  const [loading, setLoading] = useState(false);

  // 观测与特征规格 feature 列定义(自 ModelRegistry.tsx 原样迁入;字段名以 modelApi.ModelFeatureSpec 为准);列标题走进词条,故移入组件内
  const featureColumns: TableProps<ModelFeatureSpec>['columns'] = [
    { title: t('mdd_col_name'), dataIndex: 'name', key: 'name', ellipsis: true },
    { title: t('mdd_col_source'), dataIndex: 'source_display', key: 'source_display', ellipsis: true },
    { title: t('mdd_col_norm'), dataIndex: 'normalizer', key: 'normalizer', width: 110, render: (v: string | null) => v || '-' },
    {
      title: 'Clip',
      dataIndex: 'clip_range',
      key: 'clip_range',
      width: 130,
      render: (v: number[] | null) => (v ? `[${v[0]}, ${v[1]}]` : '-'),
    },
  ];

  useEffect(() => {
    if (!row || !row.registered || !row.model_id) {
      setDetail(null);
      return;
    }
    setLoading(true);
    modelApi
      .getModelDetail(row.model_id)
      .then(setDetail)
      .catch(() => message.error(t('mdd_msg_load_failed')))
      .finally(() => setLoading(false));
  }, [row, message]);

  // 概览与列表行内展开面板字段一一对齐（外层有的，抽屉里必须有；时间/路径等不下省略）
  const modelId = row ? row.model_id ?? detail?.name ?? null : null;
  const algorithm = row && row.algorithm && row.algorithm !== '-'
    ? row.algorithm.toUpperCase()
    : detail?.algorithm && detail.algorithm !== '-'
      ? detail.algorithm.toUpperCase()
      : null;
  const version = row?.version || detail?.version || null;
  const oosValue = row?.oos?.sharpe_ratio ?? row?.metrics?.sharpe_ratio ?? row?.metrics?.sharpe;
  const createdText = row?.created
    ? dayjs(row.created * 1000).format('YYYY-MM-DD HH:mm:ss')
    : detail?.trained_at
      ? dayjs(detail.trained_at).format('YYYY-MM-DD HH:mm:ss')
      : null;
  const sizeText = row?.size_mb != null
    ? `${row.size_mb} MB`
    : detail?.artifact_size_bytes != null
      ? `${(detail.artifact_size_bytes / 1024 / 1024).toFixed(2)} MB`
      : null;
  const summaryItems = row
    ? [
        ...(modelId ? [{ key: 'model_id', label: t('umt_exp_model_id'), children: <span className="qc-mono">{modelId}</span> }] : []),
        { key: 'file_name', label: t('mdd_label_file_name'), children: row.file_name },
        ...(algorithm ? [{ key: 'algorithm', label: t('mdd_label_algo'), children: algorithm }] : []),
        ...(version ? [{ key: 'version', label: t('mdd_field_version'), children: version }] : []),
        { key: 'status', label: t('umt_col_status'), children: rowStatusText(row, t) },
        {
          key: 'oos_sharpe',
          label: t('umt_exp_oos_sharpe'),
          children: oosValue == null ? '—' : Number(oosValue).toFixed(2),
        },
        ...(createdText ? [{ key: 'created', label: t('mdd_label_created'), children: createdText }] : []),
        ...(sizeText ? [{ key: 'size', label: t('mdd_label_size'), children: sizeText }] : []),
        ...(row.path ? [{ key: 'path', label: t('mdd_label_path'), children: <span className="qc-mono">{row.path}</span> }] : []),
      ]
    : [];
  const metricsKv = detail ? flattenKv(detail.metrics) : {};
  const specKv = detail
    ? flattenKv({ spec_version: detail.spec_version, window_size: detail.window_size, trained_at: detail.trained_at })
    : {};
  const trainingKv = detail
    ? flattenKv(
        Object.fromEntries(
          TRAINING_META_KEYS
            .filter((key) => detail.metadata?.[key] != null)
            .map((key) => [key, detail.metadata[key]]),
        ),
      )
    : {};
  const fileKv = detail
    ? flattenKv({
        artifact_size_bytes: detail.artifact_size_bytes,
        artifact_hash: detail.artifact_hash,
        storage_uri: detail.storage_uri,
      })
    : {};

  return (
    // antd v6 Drawer 的 width 已弃用,size 同样支持数值宽度
    <Drawer
      title={row ? t('mdd_title_named', { name: row.file_name }) : t('mdd_title')}
      open={!!row}
      onClose={onClose}
      size={520}
      destroyOnHidden
    >
      {!row || (row.registered && loading) ? (
        <Spin />
      ) : row.registered && detail ? (
        <Space orientation="vertical" size="large" style={{ display: 'flex' }}>
          <Descriptions title={t('mdd_sec_basic')} column={1} size="small" bordered items={summaryItems} />
          {detail.walk_forward && Object.keys(detail.walk_forward).length > 0 && (
            <Descriptions
              title={t('mdd_sec_walk_forward')}
              column={1}
              size="small"
              bordered
              items={Object.entries(flattenKv(detail.walk_forward as Record<string, unknown>)).map(([k, v]) => ({ key: k, label: k, children: v }))}
            />
          )}
          {Object.keys(metricsKv).length > 0 && (
            <Descriptions title={t('mdd_sec_metrics')} column={1} size="small" bordered items={Object.entries(metricsKv).map(([k, v]) => ({ key: k, label: k, children: v }))} />
          )}
          <Descriptions title={t('mdd_sec_spec')} column={1} size="small" bordered items={Object.entries(specKv).map(([k, v]) => ({ key: k, label: k, children: v }))} />
          {Object.keys(trainingKv).length > 0 && (
            <Descriptions title={t('mdd_sec_training')} column={1} size="small" bordered items={Object.entries(trainingKv).map(([k, v]) => ({ key: k, label: k, children: v }))} />
          )}
          {detail.features && detail.features.length > 0 && (
            <>
              <span className="qc-chip quiet qc-mono">{t('mdd_feature_count', { n: detail.features.length })}</span>
              <Table<ModelFeatureSpec>
                size="small"
                rowKey="name"
                columns={featureColumns}
                dataSource={detail.features}
                pagination={{ pageSize: 8, showSizeChanger: false }}
              />
            </>
          )}
          <Descriptions title={t('mdd_sec_files')} column={1} size="small" bordered items={Object.entries(fileKv).map(([k, v]) => ({ key: k, label: k, children: v }))} />
        </Space>
      ) : (
        <Descriptions
          title={t('mdd_sec_basic')}
          column={1}
          size="small"
          bordered
          items={summaryItems}
        />
      )}
    </Drawer>
  );
}
