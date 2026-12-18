import { useTranslation } from 'react-i18next';
import { ASSET_CLASSES, type AssetClass } from './assetCatalog';
import { QcTooltip } from '@/components/ui/QcTooltip';

/**
 * 数据管理 · 资产类别条。
 *
 * 一级维度切换器：选中即整页 scope 到该类别。P1 只有加密可用，股票 / 期货
 * 仍可切过去看「接入中」占位——不隐藏路线，也不给假数据。
 */
export default function AssetClassBar({
  value,
  onChange,
}: {
  value: AssetClass;
  onChange: (next: AssetClass) => void;
}) {
  const { t } = useTranslation();

  return (
    <div className="qc-asset-bar" role="group" aria-label={t('dm_asset_class')}>
      {ASSET_CLASSES.map((asset) => {
        const on = asset.key === value;
        return (
          <button
            key={asset.key}
            type="button"
            className={`qc-asset-item${on ? ' is-on' : ''}`}
            data-asset={asset.key}
            aria-pressed={on}
            onClick={() => onChange(asset.key)}
          >
            <span className="qc-asset-mark" aria-hidden="true">
              {asset.mark}
            </span>
            <span className="qc-asset-main">
              <span className="qc-asset-name">
                {t(asset.labelKey)}
                <span className={`qc-chip ${asset.chipClass}`}>{t(asset.statusKey)}</span>
              </span>
              <QcTooltip title={t(asset.subKey)}><span className="qc-asset-sub">
                {t(asset.subKey)}
              </span></QcTooltip>
            </span>
            <span className="qc-asset-meta">
              <span className={`qc-asset-dot ${asset.status}`} aria-hidden="true" />
              {t(asset.metaKey)}
            </span>
          </button>
        );
      })}
    </div>
  );
}
