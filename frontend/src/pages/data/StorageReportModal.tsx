import { useEffect, useState } from 'react';
import { App, Button, Modal, Typography } from 'antd';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import { ASSET_CLASS_BY_KEY, type AssetClass } from './assetCatalog';
import type { ArchiveWatermarkResponse } from '@/api/dataApi';
import { STORAGE_KIND_LABEL_KEY, formatBytes } from './storageFormat';
import { QcTooltip } from '@/components/ui/QcTooltip';

const { Text } = Typography;

/**
 * 存储用量弹窗：跨资产的归档占用（入口按钮与标题都叫「存储用量」）。
 *
 * 加密段 = 原「存储用量」卡整体搬入（同样的行标签 `· parquet`、同一套占比条、同样的体积格式），
 * 卡本身已从首屏下线；股票 / 期货没有 parquet 字节数，只说明数据在哪。
 */

/**
 * 存储用量：跨资产类别的归档占用（demo mStore 弹窗）。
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
      title={t('dm_storage_usage_title')}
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
              ) : (byAsset[asset]?.storage ?? []).length === 0 ? (
                <div className="qc-empty">{t('dm_storage_report_empty')}</div>
              ) : (
                <div className="qc-cmp">
                  {[...(byAsset[asset]?.storage ?? [])]
                    .sort((a, b) => b.bytes - a.bytes)
                    .map((row) => {
                      const totalOfAsset = byAsset[asset]?.total_bytes ?? 0;
                      const pct = totalOfAsset > 0 ? (row.bytes / totalOfAsset) * 100 : 0;
                      // 股票 K 线用「股票K线」，其余沿用加密的数据类型下拉文案
                      const label =
                        asset === 'stock'
                          ? t('dm_kind_stock_kline')
                          : STORAGE_KIND_LABEL_KEY[row.kind]
                            ? t(STORAGE_KIND_LABEL_KEY[row.kind])
                            : row.kind;
                      return (
                        <div className="qc-cmp-row" key={row.kind}>
                          <QcTooltip title={`${label} · parquet`}><span className="cl">
                            {label} · parquet
                          </span></QcTooltip>
                          <span className="bar" aria-hidden>
                            <i style={{ width: `${Math.max(pct, 1)}%` }} />
                          </span>
                          <span className="val">{formatBytes(row.bytes)}</span>
                        </div>
                      );
                    })}
                  <div className="qc-cmp-foot">{t('dm_wm_storage_note')}</div>
                </div>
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
