import { Flex } from 'antd';
import { CloudDownloadOutlined } from '@ant-design/icons';
import { useTranslation } from 'react-i18next';
import { QcEmpty } from '@/components/ui/DataTable';
import { ASSET_CLASS_BY_KEY, type AssetClass, type AssetTab } from './assetCatalog';

function statusChipClass(status: 'ready' | 'wip' | 'plan') {
  if (status === 'ready') return 'ok';
  return status === 'wip' ? 'warn' : 'quiet';
}

function statusKey(status: 'ready' | 'wip' | 'plan') {
  if (status === 'ready') return 'dm_asset_ready';
  return status === 'wip' ? 'dm_asset_wip' : 'dm_asset_plan';
}

/**
 * 股票 / 期货页签的诚实空态：按 demo 的四页签结构与类别能力渲染，
 * 但不填 seed 数据；数据源接入后由各自 pane 替换。
 *
 * 采集 / 质量 / 归档三页签在 demo 里各自有「规则卡 / 交易日历 + 维度口径 / 明细列模板」，
 * 这些是**口径说明**而不是数据，接入前照样能忠实展示，所以放这里而不是一律空态。
 */
export default function AssetTabPlaceholder({ asset, tab }: { asset: Exclude<AssetClass, 'crypto'>; tab: AssetTab }) {
  const { t } = useTranslation();
  const spec = ASSET_CLASS_BY_KEY[asset];
  const assetLabel = t(spec.labelKey);

  const kindChips = (
    <Flex wrap gap={6} justify="center">
      {spec.kinds.map((kind) => (
        <span key={kind.id} className={`qc-chip ${statusChipClass(kind.status)}`}>
          {t(kind.labelKey)} · {t(statusKey(kind.status))}
        </span>
      ))}
    </Flex>
  );

  const marketChips = (
    <Flex wrap gap={6} justify="center">
      {spec.markets.map((market) => (
        <span key={market.id} className="qc-chip quiet">
          {t(market.labelKey)}
        </span>
      ))}
    </Flex>
  );

  // 规则卡只在采集页签出（demo 同位置），质量 / 归档各自有自己的口径块
  const rules =
    tab === 'collection' && spec.rules && spec.rules.length > 0 ? (
      <div className="dm-rules" style={{ width: '100%', maxWidth: 720, textAlign: 'left' }}>
        {spec.rules.map((rule) => (
          <div className="dm-rule" key={rule.labelKey}>
            <div className="lb">{t(rule.labelKey)}</div>
            <div className="v">{t(rule.valueKey)}</div>
          </div>
        ))}
      </div>
    ) : null;

  const calendar =
    tab === 'quality' && spec.calendarKey ? (
      <div className="qc-kpi" style={{ width: '100%', maxWidth: 720, textAlign: 'left' }}>
        <span className="qc-card-sub">{t('dm_quality_calendar')}</span>
        <div className="qc-mono" style={{ marginTop: 4, fontSize: 12 }}>{t(spec.calendarKey)}</div>
      </div>
    ) : null;

  const qualityNotes =
    tab === 'quality' && (spec.qualityNotes ?? []).length > 0 ? (
      <table className="qc-kvtab" style={{ width: '100%', maxWidth: 720 }}>
        <tbody>
          {(spec.qualityNotes ?? []).map((note) => (
            <tr key={note.dimKey}>
              <td className="k" style={{ width: 88 }}>{t(note.dimKey)}</td>
              <td className="v">{t(note.noteKey)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    ) : null;

  const archiveSpec =
    tab === 'archive' ? (
      <Flex vertical gap={8} style={{ width: '100%', maxWidth: 720, textAlign: 'left' }}>
        {spec.archiveColumnsKey && (
          <div>
            <span className="qc-card-sub">{t('dm_archive_columns')}</span>
            <div className="qc-mono" style={{ fontSize: 12, marginTop: 4 }}>{t(spec.archiveColumnsKey)}</div>
          </div>
        )}
        {spec.archivePath && (
          <div>
            <span className="qc-card-sub">{t('dm_target_path')}</span>
            <div className="qc-mono" style={{ fontSize: 12, marginTop: 4 }}>{spec.archivePath}</div>
          </div>
        )}
      </Flex>
    ) : null;

  return (
    <QcEmpty
      icon={<CloudDownloadOutlined />}
      title={t(spec.tabTitleKeys[tab], { asset: assetLabel })}
      description={t(spec.tabDescKeys[tab], { asset: assetLabel })}
      action={
        <Flex vertical align="center" gap={12} style={{ width: '100%' }}>
          {calendar}
          {qualityNotes}
          {archiveSpec}
          {rules}
          {kindChips}
          {marketChips}
        </Flex>
      }
    />
  );
}
