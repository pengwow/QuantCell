import { useEffect, useState } from 'react';
import { Card } from 'antd';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { ArchiveWatermarkResponse } from '@/api/dataApi';
import { ASSET_CLASS_BY_KEY, type AssetClass } from './assetCatalog';

/**
 * 非加密资产的水位卡。
 *
 * - stock：读真实 `GET /data/archive/watermark?asset_class=stock&market=...`，A 股与美股
 *   分两行 KPI（行数 / 标的数 / 交易日区间），**不把美股行数算进 A 股卡**；
 * - futures：归档根未接，只展示目标路径，不补 0 行。
 */
export default function AssetWatermarkStrip({ asset }: { asset: Exclude<AssetClass, 'crypto'> }) {
  const { t } = useTranslation();
  const spec = ASSET_CLASS_BY_KEY[asset];
  const [stockWm, setStockWm] = useState<Partial<Record<'cn_a' | 'us', ArchiveWatermarkResponse>>>({});
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (asset !== 'stock') return undefined;
    let cancelled = false;
    setLoading(true);
    Promise.all(
      (['cn_a', 'us'] as const).map((market) =>
        dataApi
          .getArchiveWatermark({ asset_class: 'stock', market })
          .then((res) => [market, res] as const)
          .catch((error) => {
            console.error(`Load stock watermark failed (${market}):`, error);
            return [market, undefined] as const;
          }),
      ),
    )
      .then((pairs) => {
        if (!cancelled) setStockWm(Object.fromEntries(pairs));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [asset]);

  if (asset === 'stock') {
    return (
      <Card
        className="qc-card"
        title={t('dm_asset_wm_title')}
        extra={<span className="qc-card-sub">{t('dm_stock_archive_scope')} · parquet</span>}
      >
        {loading ? (
          <div className="qc-empty">{t('loading')}</div>
        ) : (
          <div className="qc-kpi-grid">
            {(['cn_a', 'us'] as const).map((market) => {
              const wm = stockWm[market]?.watermarks?.[0];
              const marketLabel = t(market === 'us' ? 'dm_market_us' : 'dm_market_cn_a');
              if (!wm) {
                // 该市场还没采集：给一张明确的空卡，不混进另一个市场的行数里
                return (
                  <div className="qc-kpi" key={market}>
                    <div className="qc-kpi-top">
                      <span className="qc-kpi-lb qc-mono">{marketLabel}</span>
                      <span className="qc-chip quiet">{t('dm_stock_daily_missing')}</span>
                    </div>
                    <div className="qc-kpi-num">0</div>
                    <div className="qc-kpi-sub">{t('dm_asset_no_data')}</div>
                  </div>
                );
              }
              return (
                <div className="qc-kpi" key={market}>
                  <div className="qc-kpi-top">
                    <span className="qc-kpi-lb qc-mono">{marketLabel}</span>
                    <span className="qc-chip ok">{t('dm_asset_ready')}</span>
                  </div>
                  <div className="qc-kpi-num">{wm.total_rows.toLocaleString()}</div>
                  <div className="qc-kpi-sub">
                    {wm.symbol_count} {t('dm_col_symbol')}
                    {wm.earliest_date && wm.latest_date ? ` · ${wm.earliest_date} ~ ${wm.latest_date}` : ''}
                  </div>
                </div>
              );
            })}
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
