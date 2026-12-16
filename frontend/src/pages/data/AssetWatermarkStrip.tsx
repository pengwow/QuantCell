import { useEffect, useState } from 'react';
import { Card } from 'antd';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { ArchiveWatermarkResponse } from '@/api/dataApi';
import type { AssetClass } from './assetCatalog';

/**
 * 非加密资产的水位卡。
 *
 * - stock：读真实 `GET /data/archive/watermark?asset_class=stock&market=...`，A 股与美股
 *   分两行 KPI（行数 / 标的数 / 交易日区间），**不把美股行数算进 A 股卡**；
 * - futures：读真实 `GET /data/archive/watermark?asset_class=futures`，每个 kind 一行 KPI；
 *   接口 `supported=false`（能力未放行）与「没采集过」分开提示，都不补 0 行。
 */
export default function AssetWatermarkStrip({ asset }: { asset: Exclude<AssetClass, 'crypto'> }) {
  const { t } = useTranslation();
  const [stockWm, setStockWm] = useState<Partial<Record<'cn_a' | 'us', ArchiveWatermarkResponse>>>({});
  const [futuresWm, setFuturesWm] = useState<ArchiveWatermarkResponse | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);

    if (asset === 'stock') {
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
    } else {
      dataApi
        .getArchiveWatermark({ asset_class: 'futures' })
        .then((res) => {
          if (!cancelled) setFuturesWm(res);
        })
        .catch((error) => {
          console.error('Load futures watermark failed:', error);
          if (!cancelled) setFuturesWm(null);
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    }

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

  const watermarks = futuresWm?.watermarks ?? [];
  const supported = futuresWm?.supported !== false;

  return (
    <Card
      className="qc-card"
      title={t('dm_asset_wm_title')}
      extra={<span className="qc-card-sub">{t('dm_futures_archive_scope')} · parquet</span>}
    >
      {loading ? (
        <div className="qc-empty">{t('loading')}</div>
      ) : !supported ? (
        <div className="qc-empty">{t('dm_asset_wm_futures_unsupported')}</div>
      ) : watermarks.length === 0 ? (
        <div className="qc-kpi-grid">
          <div className="qc-kpi">
            <div className="qc-kpi-top">
              <span className="qc-kpi-lb qc-mono">kline</span>
              <span className="qc-chip quiet">{t('dm_asset_no_data')}</span>
            </div>
            <div className="qc-kpi-num">0</div>
            <div className="qc-kpi-sub">{t('dm_asset_wm_futures_empty')}</div>
          </div>
        </div>
      ) : (
        <div className="qc-kpi-grid">
          {watermarks.map((wm) => (
            <div className="qc-kpi" key={wm.kind}>
              <div className="qc-kpi-top">
                <span className="qc-kpi-lb qc-mono">{wm.kind}</span>
                <span className="qc-chip ok">{t('dm_asset_ready')}</span>
              </div>
              <div className="qc-kpi-num">{wm.total_rows.toLocaleString()}</div>
              <div className="qc-kpi-sub">
                {wm.symbol_count} {t('dm_col_symbol')}
                {wm.earliest_date && wm.latest_date ? ` · ${wm.earliest_date} ~ ${wm.latest_date}` : ''}
              </div>
            </div>
          ))}
        </div>
      )}
      <div className="qc-footnote">
        <span>{t('dm_asset_wm_futures_footnote')}</span>
      </div>
    </Card>
  );
}
