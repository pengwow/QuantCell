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
 */
export default function AssetTabPlaceholder({ asset, tab }: { asset: Exclude<AssetClass, 'crypto'>; tab: AssetTab }) {
  const { t } = useTranslation();
  const spec = ASSET_CLASS_BY_KEY[asset];
  const assetLabel = t(spec.labelKey);

  return (
    <QcEmpty
      icon={<CloudDownloadOutlined />}
      title={t(spec.tabTitleKeys[tab], { asset: assetLabel })}
      description={t(spec.tabDescKeys[tab], { asset: assetLabel })}
      action={
        <Flex vertical align="center" gap={10}>
          <Flex wrap gap={6} justify="center">
            {spec.kinds.map((kind) => (
              <span key={kind.id} className={`qc-chip ${statusChipClass(kind.status)}`}>
                {t(kind.labelKey)} · {t(statusKey(kind.status))}
              </span>
            ))}
          </Flex>
          <Flex wrap gap={6} justify="center">
            {spec.markets.map((market) => (
              <span key={market.id} className="qc-chip quiet">
                {t(market.labelKey)}
              </span>
            ))}
          </Flex>
        </Flex>
      }
    />
  );
}
