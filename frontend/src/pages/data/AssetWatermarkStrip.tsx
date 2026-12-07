import { useEffect, useState } from 'react';
import { Card } from 'antd';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { ArchiveWatermarkResponse } from '@/api/dataApi';
import { ASSET_CLASS_BY_KEY, type AssetClass } from './assetCatalog';

/**
 * 非加密资产的水位卡。
 *
 * - stock：读真实 `GET /data/archive/watermark?asset_class=stock`（行数 / 标的数 / 交易日区间），
 *   K 线在 SQLite 里，没有 parquet 字节数 → 脚注明说不统计磁盘占用；
 * - futures：归档根未接，只展示目标路径，不补 0 行。
 */
export default function AssetWatermarkStrip({ asset }: { asset: Exclude<AssetClass, 'crypto'> }) {
  const { t } = useTranslation();
  const spec = ASSET_CLASS_BY_KEY[asset];
  const [stockWm, setStockWm] = useState<ArchiveWatermarkResponse | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (asset !== 'stock') return;
    let cancelled = false;
    setLoading(true);
    dataApi
      .getArchiveWatermark({ asset_class: 'stock' })
      .then((res) => {
        if (!cancelled) setStockWm(res);
      })
      .catch((error) => {
        console.error('Load stock watermark failed:', error);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [asset]);

  if (asset === 'stock') {
    const watermarks = stockWm?.watermarks ?? [];
    return (
      <Card
        className="qc-card"
        title={t('dm_asset_wm_title')}
        extra={<span className="qc-card-sub">{t('dm_stock_archive_scope')} · SQLite</span>}
      >
        {loading ? (
          <div className="qc-empty">{t('loading')}</div>
        ) : watermarks.length === 0 ? (
          <div className="qc-empty">{t('dm_asset_wm_stock_empty')}</div>
        ) : (
          <div className="qc-kpi-grid">
            {watermarks.map((wm) => (
              <div className="qc-kpi" key={wm.kind}>
                <div className="qc-kpi-top">
                  <span className="qc-kpi-lb qc-mono">{t('dm_kind_stock_kline')}</span>
                  <span className="qc-chip ok">{t('dm_asset_ready')}</span>
                </div>
                <div className="qc-kpi-num">{wm.total_rows.toLocaleString()}</div>
                <div className="qc-kpi-sub">
                  {wm.symbol_count} {t('dm_kpi_symbols_unit')}
                  {wm.earliest_date && wm.latest_date ? ` · ${wm.earliest_date} ~ ${wm.latest_date}` : ''}
                </div>
              </div>
            ))}
          </div>
        )}
        <div className="qc-footnote">
          <span>{t('dm_asset_wm_stock_footnote')}</span>
        </div>
      </Card>
    );
  }

  return (
    <Card
      className="qc-card"
      title={t('dm_asset_wm_title')}
      extra={
        <span className="qc-card-sub">
          {t(spec.labelKey)} · {t('dm_asset_wip')}
        </span>
      }
    >
      <div className="qc-kpi-grid">
        {spec.watermarks.map((wm) => (
          <div className="qc-kpi" key={wm.id}>
            <div className="qc-kpi-top">
              <span className="qc-kpi-lb qc-mono">{wm.id}</span>
              <span className={`qc-chip ${wm.status === 'wip' ? 'warn' : 'quiet'}`}>
                {t(wm.status === 'wip' ? 'dm_asset_wip' : 'dm_asset_plan')}
              </span>
            </div>
            <div className="qc-kpi-sub" style={{ marginTop: 8 }}>
              {t(wm.labelKey)} · {t('dm_asset_no_data')}
            </div>
            <div className="qc-kpi-sub qc-mono" style={{ marginTop: 6, wordBreak: 'break-all' }}>
              {wm.path}
            </div>
          </div>
        ))}
      </div>
      <div className="qc-footnote">
        <span>{t('dm_asset_wm_footnote')}</span>
      </div>
    </Card>
  );
}
