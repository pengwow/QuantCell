import { QUANT_COLORS } from '@/utils/colors';
/**
 * 统一数据管理页面 - 多资产（crypto / stock / futures）
 *
 * 壳只做三件事：资产类别（URL ?asset=）、四页签（URL ?tab=）、标的目录 + 自选组数据。
 * 各页签的界面与交互归 panes/*：行情标的（SymbolsPane）/ 采集 / 质量 / 归档浏览。
 */
import { useState, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { useSearchParams, useLocation } from 'react-router-dom';
import { Card, Tabs, App, Button } from 'antd';
import { DatabaseOutlined } from '@ant-design/icons';

import PageContainer from '@/components/PageContainer';
import { dataApi } from '@/api/dataApi';
import type { DataPoolRecord, CryptoSymbol } from '@/api/dataApi';
import { useConfigStore } from '@/store';
import { DATA_KIND_LABEL } from '@/types/data';
import { setPageTitle } from '@/utils/pageTitle';

import ArchiveWatermarkStrip from './ArchiveWatermarkStrip';
import AssetClassBar from './AssetClassBar';
import ArchivePane from './panes/ArchivePane';
import CollectionPane, { type CollectionPaneHandle } from './panes/CollectionPane';
import QualityPane, { type QualityRequest } from './panes/QualityPane';
import FuturesArchivePane from './panes/FuturesArchivePane';
import FuturesCollectionPane from './panes/FuturesCollectionPane';
import FuturesQualityPane from './panes/FuturesQualityPane';
import FuturesSymbolsPane from './panes/FuturesSymbolsPane';
import StockArchivePane from './panes/StockArchivePane';
import StockCollectionPane from './panes/StockCollectionPane';
import StockQualityPane from './panes/StockQualityPane';
import StockSymbolsPane from './panes/StockSymbolsPane';
import SymbolsPane from './panes/SymbolsPane';
import { ASSET_CLASS_BY_KEY, parseAssetClass, type AssetClass, type AssetTab } from './assetCatalog';
import AssetWatermarkStrip from './AssetWatermarkStrip';
import StorageReportModal from './StorageReportModal';
import { SYSTEM_CONFIG } from './dataConfig';
import type { FavoriteGroup, SortField, SortOrder, SymbolData } from './dataTypes';

// 语义色在 JS 侧统一用 var(--qc-*) 字符串：跟主题运行时切换，不再依赖 QUANT_COLORS 静态快照

/**
 * 统一数据管理页面组件
 */
const DataManagementPage = () => {
  const { t } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const location = useLocation();
  const { message } = App.useApp();
  const [storageReportOpen, setStorageReportOpen] = useState(false);

  // 从路由状态恢复分页/筛选/视图等页面状态
  // note: viewType / pageSize 不在此恢复——二者已全局化，跟随系统配置（展示类型/每页条数）
  const restoredState = location.state as
    | {
        pageState?: {
          activeTab?: string;
          activeGroupId?: number;
          searchText?: string;
          quoteFilter?: string;
          sortField?: SortField;
          sortOrder?: SortOrder;
          selectedSymbols?: string[];
          currentPage?: number;
        };
      }
    | null;

  // 从 URL 参数读取 Tab 状态，优先从恢复的状态读取
  const tabFromUrl = searchParams.get('tab');
  // 白名单须与下方 Tabs items 的 key 对齐；'tasks' 是旧键名，归档前保留会
  // 让 ?tab=collection 这类直达链接被误判非法而回落到货币对 tab
  const validTab = ['symbols', 'collection', 'quality', 'archive'].includes(tabFromUrl ?? '')
    ? (tabFromUrl as string)
    : null;
  // URL 是页签的唯一事实源（前进/后退、深链都同步）；没带合法 tab 才回落到恢复状态 / 默认页
  const activeTab = validTab ?? restoredState?.pageState?.activeTab ?? 'symbols';

  // 资产类别：URL ?asset= 是唯一事实源（缺省 / 非法值回落 crypto）。
  // 用派生值而非 state，浏览器前进后退与深链天然同步；加密仍是默认类别。
  const assetClass = parseAssetClass(searchParams.get('asset'));

  // 质量检测请求由页面壳转发：行情标的的「质量」按钮只负责发起，质量页自己执行/持有结果
  const [qualityRequest, setQualityRequest] = useState<QualityRequest | null>(null);

  // 采集任务生命周期归 CollectionPane；壳里只留 ref 给行情标的的采集入口
  const collectionRef = useRef<CollectionPaneHandle>(null);

  // ==================== 自选组管理状态 ====================

  // ==================== 标的 / 自选组数据（采集 / 质量 / 行情标的共用） ====================
  const [favoriteGroups, setFavoriteGroups] = useState<FavoriteGroup[]>([]);
  const [symbols, setSymbols] = useState<SymbolData[]>([]);
  const [symbolLoading, setSymbolLoading] = useState(false);
  // 每次重拉目录 +1：行情标的 pane 据此回第一页、重拉行情（分页/行情态归该 pane）
  const [symbolsVersion, setSymbolsVersion] = useState(0);


  // 初始化加载：标的目录 + 自选组归壳（采集 / 质量页签也要用同一份标的）
  useEffect(() => {
    fetchSymbols();
    fetchFavoriteGroups();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 挂载时一次性初始化
  }, []);

  // 设置页面标题
  useEffect(() => {
    setPageTitle(t('data_management'));
  }, [t]);

  // 页面加载时输出全局配置（用于调试）
  useEffect(() => {
    const configState = useConfigStore.getState();
    console.log('[DataManagement] page loaded, global config state:', configState);
    console.log('[DataManagement] global config details:', {
      config: configState.config,
      isLoading: configState.isLoading,
      error: configState.error,
    });
    if (configState.config) {
      console.log('[DataManagement] system config keys:', Object.keys(configState.config));
      Object.entries(configState.config).forEach(([key, value]) => {
        console.log(`[DataManagement] config ${key}:`, value);
      });
    }
  }, []);

  // 获取自选组列表
  const fetchFavoriteGroups = async () => {
    try {
      const response = await dataApi.getDataPools({ type: 'crypto' });
      console.log('getDataPools response:', response);
      
      // 处理可能的不同返回格式
      let pools: DataPoolRecord[] = [];
      if (Array.isArray(response)) {
        pools = response;
      } else if (response && Array.isArray(response.data)) {
        pools = response.data;
      } else if (response && typeof response === 'object') {
        // 尝试从各种可能的字段获取数据
        pools = response.data ?? response.pools ?? response.items ?? [];
      }
      
      console.log('pools:', pools);
      
      if (pools.length > 0) {
        // 转换后端数据格式为前端格式
        const groups: FavoriteGroup[] = await Promise.all(
          pools.map(async (pool) => {
            // 获取每个组的资产
            let symbolIds: string[] = [];
            try {
              const assetsResponse = await dataApi.getDataPoolAssets(Number(pool.id));
              console.log(`assets for pool ${pool.id}:`, assetsResponse);
              if (Array.isArray(assetsResponse)) {
                symbolIds = assetsResponse;
              } else if (assetsResponse && Array.isArray(assetsResponse.assets)) {
                symbolIds = assetsResponse.assets;
              }
            } catch (e) {
              console.error(`Failed to fetch assets for pool ${pool.id}:`, e);
            }
            
            return {
              id: Number(pool.id),
              name: pool.name,
              description: pool.description,
              color: pool.color || QUANT_COLORS.info,
              symbolIds: symbolIds,
              isDefault: pool.is_default || false,
              sortOrder: Number(pool.id),
              createdAt: pool.created_at || '',
              updatedAt: pool.updated_at || '',
            };
          })
        );
        
        console.log('groups:', groups);
        
        setFavoriteGroups(groups);
      } else {
        setFavoriteGroups([]);
      }
    } catch (error) {
      message.error(t('dm_msg_fetch_groups_failed'));
      console.error('Failed to fetch watchlist groups:', error);
      setFavoriteGroups([]);
    }
  };


  // 获取货币对列表（第一步）
  const fetchSymbols = async () => {
    try {
      setSymbolLoading(true);
      const response = await dataApi.getCryptoSymbols({
        exchange: SYSTEM_CONFIG.exchange,
        // 只列现货：本页下载走 crypto_type=spot，期货/永续合约行（BTC/USDT:USDT 等）既下不了也没有对应数据
        crypto_type: 'spot',
        // 计价货币不限：列表要带着 BTC/ETH 计价对回来，工具栏「计价货币」chips 才能滤出东西
        // （后端默认口径会把列表锁死成系统配置的 USDT）
        quote: 'all',
        limit: 3000,
        offset: 0,
      });

      // 处理后端返回的 ApiResponse 格式 { code, message, data: { total, symbols } }
      const responseData = (response?.data || response) as { symbols?: CryptoSymbol[]; items?: CryptoSymbol[] };
      // 后端返回的是 symbols 字段，不是 items
      const symbolList = responseData?.symbols || responseData?.items;

      if (symbolList && Array.isArray(symbolList)) {
        const symbolsData: SymbolData[] = symbolList.map((item, index) => ({
          id: String(item.id || index),
          symbol: item.symbol,
          baseAsset: item.base ?? '',
          quoteAsset: item.quote ?? '',
          price: null, // 初始为空，显示加载动画
          priceChange24h: null,
          priceChangePercent24h: null,
          volume24h: null,
          high24h: null,
          low24h: null,
          hasData: false,
          dataQuality: 'unknown',
          qualityChecked: false,
          availableIntervals: [],
          autoUpdate: false,
          rank: index + 1,
        }));
        setSymbols(symbolsData);

        // 不再自动获取所有市场数据，改为只获取当前页数据
        // 在 symbolLoading 变为 false 后，useEffect 会触发获取
      } else {
        setSymbols([]);
      }
    } catch (error) {
      message.error(t('dm_msg_fetch_symbols_failed'));
      console.error('Failed to fetch symbol list:', error);
      setSymbols([]);
    } finally {
      setSymbolLoading(false);
      // 列表换了（刷新 / 首次载入）→ 通知行情标的 pane 回第一页并重拉行情
      setSymbolsVersion((v) => v + 1);
    }
  };


  const handleAssetChange = (next: AssetClass) => {
    if (next === assetClass) return;
    const newParams = new URLSearchParams(searchParams);
    if (next === 'crypto') newParams.delete('asset');
    else newParams.set('asset', next);
    // push（不用 replace）：资产类别是页面主状态，浏览器后退应能回到上一个类别
    setSearchParams(newParams);
  };

  // 行情标的的「质量」入口：只发请求 + 切页签，检测状态归 QualityPane
  const checkQuality = (symbol: string, interval: string) => {
    setQualityRequest({ symbol, interval, nonce: Date.now() });
    handleTabChange('quality');
  };

  // 处理 Tab 切换 - 更新 URL 参数
  const handleTabChange = (key: string) => {
    // 更新 URL 参数，保留其他参数
    const newParams = new URLSearchParams(searchParams);
    newParams.set('tab', key);
    setSearchParams(newParams);
  };

  return (
    <PageContainer
      title={t('data_management')}
      subtitle={
        assetClass === 'crypto'
          ? t('dm_subtitle', { types: Object.keys(DATA_KIND_LABEL).length, symbols: symbols.length })
          : t('dm_asset_subtitle', { asset: t(ASSET_CLASS_BY_KEY[assetClass].labelKey) })
      }
      actions={
        <Button icon={<DatabaseOutlined />} onClick={() => setStorageReportOpen(true)}>
          {t('dm_storage_usage_title')}
        </Button>
      }
    >
      {/* 资产类别是一级维度：加密走现有四页签；股票 / 期货先给「接入中」占位，P2 再接真实数据 */}
      <AssetClassBar value={assetClass} onChange={handleAssetChange} />
      {/* 口径说明条（demo .dm-scope-note）：这一屏在算什么、哪些还是规划 */}
      <div className="qc-footnote" style={{ margin: '10px 2px 0' }}>
        <span>{t(ASSET_CLASS_BY_KEY[assetClass].scopeKey)}</span>
      </div>
      {assetClass === 'crypto' && (
        <>
          {/* 首屏两块只读卡（数据源水位 + 存储用量）：四个页签下都可见，demo #view-data 1979-2047 */}
          <ArchiveWatermarkStrip />
          {/* 四页签收进一张卡壳（demo #view-data 的 .card.ws-detail）：页签条即卡头，卡身零内距，页签内容自带 14px 格线，与卡头标题落在同一 x */}
          <Card className="qc-card" style={{ marginTop: 12 }} styles={{ body: { padding: 0 } }}>
            <Tabs
              activeKey={activeTab}
              onChange={handleTabChange}
              // 28px = 页签内容 14px 内距 + 卡头 14px 内距：页签文字要落在下方卡头标题的 x 上，
              // 而不是落在卡的左缘（卡本身比卡头标题再内缩 14px）
              tabBarStyle={{ padding: '12px 28px 0' }}
              items={[
                {
                  key: 'symbols',
                  label: t('dm_symbols_title'),
                  children: (
                    <div style={{ padding: '0 14px 14px' }}>
                      <SymbolsPane
                        symbols={symbols}
                        symbolLoading={symbolLoading}
                        setSymbols={setSymbols}
                        favoriteGroups={favoriteGroups}
                        setFavoriteGroups={setFavoriteGroups}
                        reloadGroups={fetchFavoriteGroups}
                        onRefresh={fetchSymbols}
                        refreshVersion={symbolsVersion}
                        onCheckQuality={checkQuality}
                        onStartSingle={(symbol) => collectionRef.current?.startSingle(symbol)}
                        onOpenQualityTab={() => handleTabChange('quality')}
                        onBeginTask={(taskId, params, symbolList, intervals) =>
                          collectionRef.current?.beginTask(taskId, params, symbolList, intervals)
                        }
                        initial={restoredState?.pageState}
                      />
                    </div>
                  ),
                },
                {
                  key: 'collection',
                  label: t('data_collection'),
                  children: <div style={{ padding: '0 14px 14px' }}><CollectionPane ref={collectionRef} /></div>,
                },
                {
                  key: 'quality',
                  label: t('data_quality'),
                  children: <div style={{ padding: '0 14px 14px' }}><QualityPane symbols={symbols} request={qualityRequest} /></div>,
                },
                {
                  key: 'archive',
                  label: t('dm_archive_browse_title'),
                  children: <div style={{ padding: '0 14px 14px' }}><ArchivePane /></div>,
                },
              ]}
            />
          </Card>
        </>
      )}
      {assetClass !== 'crypto' && (
        <>
          <AssetWatermarkStrip asset={assetClass} />
          <Card className="qc-card" style={{ marginTop: 12 }} styles={{ body: { padding: 0 } }}>
            <Tabs
              activeKey={activeTab}
              onChange={handleTabChange}
              tabBarStyle={{ padding: '12px 28px 0' }}
              items={(['symbols', 'collection', 'quality', 'archive'] as AssetTab[]).map((tab) => ({
                key: tab,
                label: t(ASSET_CLASS_BY_KEY[assetClass].tabLabelKeys[tab]),
                children: (
                  <div style={{ padding: '0 14px 14px' }}>
                    {tab === 'symbols' && assetClass === 'stock' ? (
                      <StockSymbolsPane />
                    ) : tab === 'symbols' && assetClass === 'futures' ? (
                      <FuturesSymbolsPane />
                    ) : tab === 'collection' && assetClass === 'stock' ? (
                      <StockCollectionPane favoriteGroups={favoriteGroups} />
                    ) : tab === 'collection' && assetClass === 'futures' ? (
                      <FuturesCollectionPane />
                    ) : tab === 'quality' && assetClass === 'stock' ? (
                      <StockQualityPane />
                    ) : tab === 'quality' && assetClass === 'futures' ? (
                      <FuturesQualityPane />
                    ) : tab === 'archive' && assetClass === 'stock' ? (
                      <StockArchivePane />
                    ) : tab === 'archive' && assetClass === 'futures' ? (
                      <FuturesArchivePane />
                    ) : null}
                  </div>
                ),
              }))}
            />
          </Card>
        </>
      )}

      <StorageReportModal open={storageReportOpen} onClose={() => setStorageReportOpen(false)} />
    </PageContainer>
  );
};

export default DataManagementPage;
