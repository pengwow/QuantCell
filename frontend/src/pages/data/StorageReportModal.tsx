import { useEffect, useState } from 'react';
import { App, Button, Modal, Typography } from 'antd';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import { ASSET_CLASS_BY_KEY, type AssetClass } from './assetCatalog';
import type { ArchiveStorageItem, ArchiveWatermarkResponse } from '@/api/dataApi';

const { Text } = Typography;

function formatBytes(bytes?: number | null) {
  if (!bytes) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(value >= 10 || index === 0 ? 0 : 1)} ${units[index]}`;
}

/**
 * 存储报告：跨资产类别的归档占用（demo mStore 弹窗）。
 *
 * 数据只取 `GET /data/archive/watermark` 的 storage 段（真实 parquet 体积），
 * 非加密类别目前没有归档，按「未接入」明说，不摆 0 行假数据。
 */
export default function StorageReportModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const [byAsset, setByAsset] = useState<Partial<Record<AssetClass, ArchiveWatermarkResponse>>>({});
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    // 三个类别各问一次：接口用 supported 区分「没数据」与「归档根未接」，不靠前端猜
    Promise.all(
      (['crypto', 'stock', 'futures'] as AssetClass[]).map(async (asset) => {
        const res = await dataApi.getArchiveWatermark({ asset_class: asset });
        return [asset, res] as const;
      }),
    )
      .then((pairs) => {
        if (!cancelled) setByAsset(Object.fromEntries(pairs));
      })
      .catch((error) => {
        if (cancelled) return;
        message.error(t('dm_storage_report_failed'));
        console.error('Load storage report failed:', error);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, message, t]);

  const totalBytes = (['crypto', 'stock', 'futures'] as AssetClass[]).reduce(
    (sum, asset) => sum + (byAsset[asset]?.total_bytes ?? 0),
    0,
  );

  return (
    <Modal
      open={open}
      onCancel={onClose}
      title={t('dm_storage_report_title')}
      width={680}
      footer={<Button onClick={onClose}>{t('dm_close')}</Button>}
    >
      <Text type="secondary" style={{ display: 'block', marginBottom: 12 }}>
        {t('dm_storage_report_hint')}
      </Text>

      <div className="qc-kpi" style={{ marginBottom: 12 }}>
        <span className="qc-card-sub">{t('dm_storage_total')}</span>
        <span className="qc-mono" style={{ fontSize: 18, marginLeft: 8 }}>
          {formatBytes(totalBytes)}
        </span>
      </div>

      {(['crypto', 'stock', 'futures'] as AssetClass[]).map((asset) => {
        const spec = ASSET_CLASS_BY_KEY[asset];
        return (
          <div key={asset} style={{ marginBottom: 12 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
              <span className="qc-chip quiet qc-mono">{spec.mark}</span>
              <span style={{ fontWeight: 550 }}>{t(spec.labelKey)}</span>
              {/* futures 归档根未接；stock 有行数但没有可统计的 parquet 体积 */}
              {!(byAsset[asset]?.supported ?? false) && asset !== 'crypto' && (
                <span className="qc-card-sub">{t('dm_storage_class_not_wired')}</span>
              )}
            </div>
            {(byAsset[asset]?.supported ?? asset === 'crypto') &&
              (loading ? (
                <div className="qc-empty">{t('loading')}</div>
              ) : byAsset[asset]?.storage_supported === false ? (
                <div className="qc-empty">{t('dm_storage_sqlite_hint')}</div>
              ) : (byAsset[asset]?.storage ?? []).length === 0 ? (
                <div className="qc-empty">{t('dm_storage_report_empty')}</div>
              ) : (
                <table className="qc-kvtab">
                  <tbody>
                    {(byAsset[asset]?.storage ?? []).map((row: ArchiveStorageItem) => (
                      <tr key={row.kind}>
                        <td className="k">{t(`dm_opt_${row.kind}`) === `dm_opt_${row.kind}` ? row.kind : t(`dm_opt_${row.kind}`)}</td>
                        <td className="v qc-mono" style={{ textAlign: 'right' }}>{formatBytes(row.bytes)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ))}
          </div>
        );
      })}

      <div className="qc-footnote" style={{ marginTop: 12 }}>
        <span>{t('dm_storage_report_footnote')}</span>
      </div>
    </Modal>
  );
}
