import { Card } from 'antd';
import { useTranslation } from 'react-i18next';
import { ASSET_CLASS_BY_KEY, type AssetClass } from './assetCatalog';

/**
 * 非加密资产的水位卡：只展示「接入中 / 规划」与目标路径，不补 0 行。
 * 加密走 ArchiveWatermarkStrip（真实接口 + 存储报告），不经过这里。
 */
export default function AssetWatermarkStrip({ asset }: { asset: Exclude<AssetClass, 'crypto'> }) {
  const { t } = useTranslation();
  const spec = ASSET_CLASS_BY_KEY[asset];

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
