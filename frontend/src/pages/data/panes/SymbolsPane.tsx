import { QUANT_COLORS } from '@/utils/colors';
/**
 * 统一数据管理页面 - 多自选组管理优化版
 * 整合数据池、数据采集、数据质量三个核心功能模块
 * 支持多自选组管理（创建、命名、编辑、删除）
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';
// 车道 T 设计收口：色值一律 var(--qc-*) / color-mix(in srgb, var(--qc-*) N%, transparent)。
// 保留例外：
// - 布局尺寸（width/maxHeight/position 等非间距/颜色值）不在本车道范围；
// - 自选组颜色选择器候选值（'#722ed1' 等）是**会写库的离散标识色数据**（pin 色 / 图例用），
//   非 UI 主题色 —— 这类值属于业务数据，换成主题变量会在切主题时改变已存数据；
// - 原 '#1890ff' initialValue 已对齐为 QUANT_COLORS.info（= 蓝色选项）；“青色”选项与“蓝色”同值属既有数据问题，未在本轮修改。
import { useTranslation } from 'react-i18next';
import {
  Card,
  Button,
  Input,
  Select,
  Space,
  Switch,
  Divider,
  Typography,
  Row,
  Menu,
  Dropdown,
  Modal,
  Tooltip,
  Popconfirm,
  Segmented,
  Transfer,
  Spin,
  Pagination,
  App,
  Flex,
} from 'antd';
import {
  StarOutlined,
  StarFilled,
  CheckCircleOutlined,
  ReloadOutlined,
  SyncOutlined,
  BarChartOutlined,
  DatabaseOutlined,
  CloudDownloadOutlined,
  PlusOutlined,
  DeleteOutlined,
  FolderOutlined,
  SettingOutlined,
  ImportOutlined,
  LoadingOutlined,
} from '@ant-design/icons';
import type { InputRef, MenuProps, TableProps } from 'antd';

import dayjs from 'dayjs';
import DataTable from '@/components/ui/DataTable';
import PageToolbar from '@/components/ui/PageToolbar';
import { ExpandableCardGrid } from '@/components/ui/ExpandableCardGrid';
import { dataApi } from '@/api/dataApi';
import type { SymbolCoverageResponse } from '@/api/dataApi';


import { PAGE_SIZE_OPTIONS } from '@/constants/pagination';
import type { DataKind } from '@/types/data';
import { DATA_KIND_LABEL, FUTURES_ONLY_KINDS } from '@/types/data';

import { SYSTEM_CONFIG, buildQuickCollectRequest, type QuickCollectRequest } from '../dataConfig';
import type { FavoriteGroup, SortField, SortOrder, SymbolData } from '../dataTypes';
import { useDataKindOptions } from '../dataKinds';
import { useGlobalPageSize } from '@/hooks/useGlobalPageSize';
import { useViewType } from '@/hooks/useViewType';
import { QcTooltip } from '@/components/ui/QcTooltip';

const { Text } = Typography;

// 语义色在 JS 侧统一用 var(--qc-*) 字符串：跟主题运行时切换，不再依赖 QUANT_COLORS 静态快照

// （QUANT_COLORS 仅保留给会写库的离散标识色：自选组候选色）。

// 自选列表「紫色」标识：会写库的品种离散标识色，与品牌语义无关，
// 故不映射状态/品牌 token；候选后续并入 theme 的离散身份调色板（同 chartSeries 定位）。
const WATCHLIST_COLOR_PURPLE = '#722ed1';
// 「青色」候选：此前误复用 info 蓝（与「蓝色」同值 → 选青色实际存蓝、选项值重复）。
// 单独给一个可区分的青，和紫色一样是写库的离散标识色。
const WATCHLIST_COLOR_CYAN = '#13c2c2';

// 归档三态判定：以「最新 bar 距今天数」近似判断是否仍在更新。
// ponytail: naive heuristic——只反映归档新鲜度（覆盖接口无 bar 连续性信息），
// bar 级缺口交给数据质量页签的 7 维扫描；7 天阈值兼容节假日停更 + 手动补采间隔。
const ARCHIVE_STALE_DAYS = 7;
const classifyArchiveState = (barRows?: number, latestDate?: string | null): 'good' | 'warning' | 'none' => {
  if (!barRows) return 'none';
  if (!latestDate) return 'warning';
  const days = (Date.now() - new Date(`${latestDate}T00:00:00Z`).getTime()) / 86_400_000;
  return days <= ARCHIVE_STALE_DAYS ? 'good' : 'warning';
};


// 市场行情点（/data/crypto/market-data 返回的单条行情）
interface MarketDataPoint {
  symbol?: string;
  price?: number;
  price_change_24h?: number;
  price_change_percent_24h?: number;
  volume_24h?: number;
  high_24h?: number;
  low_24h?: number;
  [key: string]: unknown;
}

type SymbolsInitial = {
  activeGroupId?: number;
  searchText?: string;
  quoteFilter?: string;
  sortField?: SortField;
  sortOrder?: SortOrder;
  selectedSymbols?: string[];
  currentPage?: number;
};

export interface SymbolsPaneProps {
  symbols: SymbolData[];
  symbolLoading: boolean;
  /** 行情价由本 pane 拉取后并回标的表，故需要壳的 setter（采集 / 质量页签共用同一份标的） */
  setSymbols: Dispatch<SetStateAction<SymbolData[]>>;
  favoriteGroups: FavoriteGroup[];
  setFavoriteGroups: Dispatch<SetStateAction<FavoriteGroup[]>>;
  /** 自选组增删改后回壳刷新（壳持有列表，兼给采集页签） */
  reloadGroups: () => Promise<void>;
  /** 工具栏「刷新」= 壳重新拉标的目录 */
  onRefresh: () => void | Promise<void>;
  /** 壳每次重拉目录 +1，本 pane 据此回第一页并重拉行情 */
  refreshVersion: number;
  /** 标的简况「质量」：只发起请求 + 切页签，检测状态归质量页签 */
  onCheckQuality: (symbol: string, interval: string) => void;
  /** 行内「采集」：单标的小任务，交给采集页签维护任务 */
  onStartSingle: (symbol: string) => void | Promise<void>;
  /** 标的简况「质量」= 只切到质量页签（不带检测请求） */
  onOpenQualityTab: () => void;
  /** 批量采集拿到 task_id 后转交采集页签 */
  onBeginTask: (taskId: string, params: Record<string, unknown>, symbolList: string[], intervals: string[]) => void;
  initial?: SymbolsInitial;
}

/**
 * 行情标的 pane（crypto）：自选组侧栏 + 工具栏 + 列表/卡片 + 底部批量采集卡。
 *
 * 标的数据本身归页面壳（采集 / 质量页签共用），本组件只管展示态：
 * 搜索 / 筛选 / 排序 / 选择 / 展开 / 分页 / 行情价。行情价并回 setSymbols 后三页签同源。
 */
export default function SymbolsPane({
  symbols,
  symbolLoading,
  setSymbols,
  favoriteGroups,
  setFavoriteGroups,
  reloadGroups,
  onRefresh,
  refreshVersion,
  onCheckQuality,
  onStartSingle,
  onOpenQualityTab,
  onBeginTask,
  initial,
}: SymbolsPaneProps) {
  const { t } = useTranslation();
  const { message } = App.useApp();

  const [activeGroupId, setActiveGroupId] = useState<number>(initial?.activeGroupId || 0);
  // 管理自选组弹窗（demo #mWl 同形制：行内重命名 / 色块 / 计数 / 批量添加 / 删除 + 底部新建行）
  const [isGroupManagerOpen, setIsGroupManagerOpen] = useState(false);
  const [newGroupName, setNewGroupName] = useState('');
  const [newGroupColor, setNewGroupColor] = useState<string>(QUANT_COLORS.info);
  const newGroupInputRef = useRef<InputRef>(null);
  // 「新建自选组」入口打开弹窗后把焦点放到新建名称框（demo 同行为）
  const focusNewGroupRef = useRef(false);

  // ==================== 批量添加自选状态 ====================
  const [isBatchAddModalOpen, setIsBatchAddModalOpen] = useState(false);
  const [batchAddTargetGroup, setBatchAddTargetGroup] = useState<FavoriteGroup | null>(null);
  const [transferTargetKeys, setTransferTargetKeys] = useState<string[]>([]);
  const [transferSelectedKeys, setTransferSelectedKeys] = useState<string[]>([]);


  const [searchText, setSearchText] = useState(initial?.searchText || '');
  const [syncing, setSyncing] = useState(false);
  const [quoteFilter, setQuoteFilter] = useState<string>(initial?.quoteFilter || 'all');
  // 本地数据筛选（demo 工具栏的 4 个 chips）：good=数据齐（本地有且 7 天内更新），
  // issue=未更新，nodata=暂无/未知（本地无历史数据或尚未检测出结果）
  const [qualityFilter, setQualityFilter] = useState<'all' | 'good' | 'issue' | 'nodata'>('all');
  // 三处「数据类型」下拉共用同一组分组选项：行情标的页批量采集卡 / 数据采集页签 /
  // 历史行情浏览归档检索。文案与分组以数据采集页签为准（dm_opt_*）；历史行情浏览
  // 此前各自用 DATA_KIND_LABEL 短文案导致两页下拉不一致，现收敛为单一事实源
  const dataTypeOptions = useDataKindOptions();
  // 行情标的页签底部「批量数据采集」卡：只选数据类型与模式，区间/周期/并发走「数据采集」页签
  const [quickDataType, setQuickDataType] = useState<DataKind>('kline');
  const [quickMode, setQuickMode] = useState<'inc' | 'full'>('inc');
  // 视图类型：跟随系统设置「默认展示类型」，页面不提供切换
  const viewType = useViewType();
  const [sortField, setSortField] = useState<SortField>(initial?.sortField || 'rank');
  const [sortOrder, setSortOrder] = useState<SortOrder>(initial?.sortOrder || 'asc');
  const [selectedSymbols, setSelectedSymbols] = useState<string[]>(initial?.selectedSymbols || []);
  // 行内展开的标的 key：列表 expandedRowKeys 与卡片 renderExpanded 共用（单键、初始空 = 首载不展开）
  const [expandedSymbolKey, setExpandedSymbolKey] = useState<string>('');

  // 标的简况的「累计 bar / 采集口径」：展开哪个标的才拉哪个（GET /data/archive/symbol-coverage），
  // 拉过就缓存（同一 symbol 反复展开不再请求）；失败不重试刷屏，行回落「—」
  const [symbolCoverage, setSymbolCoverage] = useState<Record<string, SymbolCoverageResponse>>({});
  const coverageFetchedRef = useRef<Set<string>>(new Set());

  // 市场数据加载状态
  const [marketDataLoading, setMarketDataLoading] = useState<Record<string, boolean>>({});

  // 分页状态：currentPage 仍从路由状态恢复；pageSize 跟随全局配置（条数切换器即全站开关）
  const [currentPage, setCurrentPage] = useState(initial?.currentPage || 1);
  const [pageSize, setPageSize] = useGlobalPageSize();

  // 全局条数变化（设置页/其他页面改动）实时同步并回到第一页，避免越界
  useEffect(() => {
    setCurrentPage(1);
  }, [pageSize]);

  // 筛选 / 排序 / 翻页 / 条数 / 视图任一变化 → 收起展开面板（面板只属于当前页的那个标的）
  useEffect(() => {
    setExpandedSymbolKey('');
  }, [searchText, quoteFilter, activeGroupId, sortField, sortOrder, currentPage, pageSize, viewType]);

  // Esc 收起：行内按钮点击后焦点可能不在行上，故用文档级监听（单键展开，开销可忽略）
  useEffect(() => {
    if (!expandedSymbolKey) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setExpandedSymbolKey('');
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [expandedSymbolKey]);

  // 展开标的时就地拉该标的的归档覆盖（市场固定 spot：本页只列现货标的）
  useEffect(() => {
    const symbol = expandedSymbolKey;
    if (!symbol || coverageFetchedRef.current.has(symbol)) return;
    coverageFetchedRef.current.add(symbol);
    let cancelled = false;
    dataApi
      .getSymbolCoverage(symbol, 'spot')
      .then((res) => {
        if (cancelled) return;
        setSymbolCoverage((prev) => ({ ...prev, [symbol]: res }));
      })
      .catch((error) => {
        // 覆盖只是补充信息：失败保持「—」，不回滚面板
        coverageFetchedRef.current.delete(symbol);
        console.warn('Failed to load symbol coverage:', error);
      });
    return () => {
      cancelled = true;
    };
  }, [expandedSymbolKey]);

  // 是否已经获取过市场数据的标志
  const [hasFetchedMarketData, setHasFetchedMarketData] = useState(false);

  // 行情请求的 AbortController：发起新请求前取消旧请求，避免旧请求占用连接、拖慢页面加载
  const marketDataAbortRef = useRef<AbortController | null>(null);

  // 当前激活的自选组
  const activeGroup = useMemo(() => 
    favoriteGroups.find(g => g.id === activeGroupId),
    [favoriteGroups, activeGroupId]
  );

  // 过滤和排序后的货币对
  const filteredSymbols = useMemo(() => {
    let result = [...symbols];

    // 搜索过滤
    if (searchText) {
      const lowerSearch = searchText.toLowerCase();
      result = result.filter(
        (s) =>
          s.symbol.toLowerCase().includes(lowerSearch) ||
          s.baseAsset.toLowerCase().includes(lowerSearch)
      );
    }

    // 计价货币过滤
    if (quoteFilter !== 'all') {
      result = result.filter((s) => s.quoteAsset === quoteFilter);
    }

    // 自选组过滤
    if (activeGroup) {
      result = result.filter((s) => activeGroup.symbolIds.includes(s.symbol));
    }

    // 本地数据过滤：按归档覆盖三态（good=数据齐 / warning=未更新 / none+unknown=暂无或未知）
    if (qualityFilter !== 'all') {
      result = result.filter((s) => {
        const q = s.dataQuality ?? 'unknown';
        if (qualityFilter === 'nodata') return q === 'none' || q === 'unknown';
        if (qualityFilter === 'good') return q === 'good';
        return q === 'warning';
      });
    }

    // 排序
    result.sort((a, b) => {
      let aVal: number | string = '';
      let bVal: number | string = '';
      
      switch (sortField) {
        case 'symbol':
          aVal = a.symbol;
          bVal = b.symbol;
          break;
        case 'price':
          aVal = a.price || 0;
          bVal = b.price || 0;
          break;
        case 'change':
          aVal = a.priceChangePercent24h || 0;
          bVal = b.priceChangePercent24h || 0;
          break;
        case 'volume':
          aVal = a.volume24h || 0;
          bVal = b.volume24h || 0;
          break;
        case 'marketCap':
          aVal = a.marketCap || 0;
          bVal = b.marketCap || 0;
          break;
        case 'rank':
          aVal = a.rank || 999;
          bVal = b.rank || 999;
          break;
      }

      if (typeof aVal === 'string') {
        return sortOrder === 'asc' 
          ? aVal.localeCompare(bVal as string)
          : (bVal as string).localeCompare(aVal);
      }
      return sortOrder === 'asc' ? (aVal as number) - (bVal as number) : (bVal as number) - (aVal as number);
    });

    return result;
  }, [symbols, searchText, quoteFilter, qualityFilter, activeGroup, sortField, sortOrder]);

  // 当货币对列表加载完成或分页变化时，获取当前页的市场数据
  useEffect(() => {
    // 避免在加载中或没有数据时调用
    if (symbolLoading || filteredSymbols.length === 0) return;

    // 如果已经获取过市场数据，且只是分页变化，直接返回（由分页 onChange 处理）
    if (hasFetchedMarketData) return;

    // 使用防抖，延迟 300ms 执行
    const timer = setTimeout(() => {
      fetchCurrentPageMarketData(currentPage, pageSize);
      setHasFetchedMarketData(true);
    }, 300);

    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 组件函数每渲染重建，补 deps 会重复执行
  }, [symbolLoading, filteredSymbols.length, hasFetchedMarketData]);

  const fetchMarketData = async (symbolList: string[]) => {
    if (!symbolList || symbolList.length === 0) return;

    // 取消上一次未完成的行情请求，避免旧请求占用连接、拖慢后续请求
    marketDataAbortRef.current?.abort();
    const controller = new AbortController();
    marketDataAbortRef.current = controller;

    // 设置所有symbol为加载中
    const loadingMap: Record<string, boolean> = {};
    symbolList.forEach(symbol => {
      loadingMap[symbol] = true;
    });
    setMarketDataLoading(loadingMap);

    try {
      // 分批获取，每批最多100个
      const batchSize = 100;
      const newMarketDataMap: Record<string, MarketDataPoint> = {};

      for (let i = 0; i < symbolList.length; i += batchSize) {
        const batch = symbolList.slice(i, i + batchSize);
        const response = await dataApi.getMarketData({
          symbols: batch,
          exchange: SYSTEM_CONFIG.exchange,
        }, controller.signal);

        // 处理后端返回的 ApiResponse 格式 { code, message, data: [...] }
        const rawData = Array.isArray(response) ? response : response?.data;
        const marketDataList = Array.isArray(rawData) ? rawData : [];
        if (marketDataList.length > 0) {
          marketDataList.forEach((data) => {
            newMarketDataMap[String(data.symbol)] = data as MarketDataPoint;
          });
        }
      }

      // 更新symbols数据
      setSymbols(prev => prev.map(symbol => {
        const marketData = newMarketDataMap[symbol.symbol];
        if (marketData) {
          return {
            ...symbol,
            price: marketData.price ?? null,
            priceChange24h: marketData.price_change_24h ?? null,
            priceChangePercent24h: marketData.price_change_percent_24h ?? null,
            volume24h: marketData.volume_24h ?? null,
            high24h: marketData.high_24h ?? null,
            low24h: marketData.low_24h ?? null,
            hasData: true,
          };
        }
        return symbol;
      }));
    } catch (error) {
      // 主动取消不算错误，静默处理
      if (controller.signal.aborted) return;
      message.error(t('dm_msg_fetch_market_failed'));
      console.error('Failed to fetch market data:', error);
    } finally {
      // 仅当自己仍是最新请求时才清理状态，避免误清后发起请求的加载态
      if (marketDataAbortRef.current === controller) {
        marketDataAbortRef.current = null;
        setMarketDataLoading({});
      }
    }
  };

  // 获取当前页的市场数据
  const fetchCurrentPageMarketData = async (page: number, size: number) => {
    if (!filteredSymbols || filteredSymbols.length === 0) return;

    // 计算当前页的货币对
    const startIndex = (page - 1) * size;
    const endIndex = startIndex + size;
    const currentPageSymbols = filteredSymbols.slice(startIndex, endIndex);

    // 只获取当前页的市场数据
    await fetchMarketData(currentPageSymbols.map(s => s.symbol));
  };

  // ==================== 本地数据批量检测 ====================
  // 「本地数据」列的真实状态来自 symbol-coverage（较慢的归档元数据接口）：名册与
  // 行情快照先照常渲染，本 effect 只对当前页、未检测过的标的分批拉覆盖，逐标的
  // 回填行状态（局部转圈 → 数据齐/未更新/暂无）。检测结果与标的简况展开面板
  // 共享 coverageFetchedRef / symbolCoverage 缓存，展开时不再重复请求。
  //
  // 竞态修复：早期版本在 effect cleanup 里丢弃进行中的结果，而「已查过」标记不
  // 回滚 → 检测中途翻页/筛选会让被打断的标的永久卡「检测中」（刷新页面才恢复）。
  // 现取消丢弃逻辑：两处 setState 均为按 symbol 匹配的函数式更新，晚到的响应

  const pageSymbolKey = filteredSymbols
    .slice((currentPage - 1) * pageSize, currentPage * pageSize)
    .map((s) => s.symbol)
    .join(',');
  useEffect(() => {
    if (!pageSymbolKey) return;
    const pending = pageSymbolKey.split(',').filter((sym) => !coverageFetchedRef.current.has(sym));
    if (pending.length === 0) return;
    const runBatches = async () => {
      // ponytail: 每批 10 个、批间串行，压低对归档元数据的瞬时压力；快速翻页会残留
      // 少量幂等小 GET，结果按 symbol 落入缓存/行状态，跨页回填无害，翻车再升级 AbortController
      for (let i = 0; i < pending.length; i += 10) {
        await Promise.all(pending.slice(i, i + 10).map(async (sym) => {
          coverageFetchedRef.current.add(sym);
          try {
            const coverage = await dataApi.getSymbolCoverage(sym, 'spot');
            setSymbolCoverage((prev) => ({ ...prev, [sym]: coverage }));
            const dq = classifyArchiveState(coverage.bar_rows, coverage.latest_date);
            setSymbols((prev) => prev.map((s) => (s.symbol === sym ? { ...s, dataQuality: dq, qualityChecked: true } : s)));
          } catch (error) {
            coverageFetchedRef.current.delete(sym);
            console.warn('archive coverage check failed:', sym, error);
            // 失败也落定：显示「未知」chip，不自动重试（翻页重进会重新检测）
            setSymbols((prev) => prev.map((s) => (s.symbol === sym ? { ...s, qualityChecked: true } : s)));
          }
        }));
      }
    };
    runBatches();
  }, [pageSymbolKey, setSymbols]);


  const updateGroupAssetCount = (groupId: number, delta: number) => {
    setFavoriteGroups(prev => prev.map(group => {
      if (group.id === groupId) {
        const newCount = group.symbolIds.length + delta;
        return {
          ...group,
          symbolIds: newCount > 0 
            ? [...group.symbolIds, ''] // 临时占位，实际数据会在刷新后更新
            : [],
        };
      }
      return group;
    }));
  };

  const handlePageChange = (page: number, size?: number) => {
    setCurrentPage(page);
    if (size) setPageSize(size);
    // 重置标志位，允许获取新页数据
    setHasFetchedMarketData(false);
  };

  // ==================== 自选组管理方法 ====================
  
  // 组色候选（与 demo 管理弹窗 6 色一致；写库的离散标识色，不映射品牌 token）
  const GROUP_COLOR_OPTIONS = [
    { value: QUANT_COLORS.info, label: t('dm_color_blue') },
    { value: QUANT_COLORS.positive, label: t('dm_color_green') },
    { value: QUANT_COLORS.warning, label: t('dm_color_yellow') },
    { value: QUANT_COLORS.negative, label: t('dm_color_red') },
    { value: WATCHLIST_COLOR_PURPLE, label: t('dm_color_purple') },
    { value: WATCHLIST_COLOR_CYAN, label: t('dm_color_cyan') },
  ];

  // 历史组的 color 可能是旧值（如 '#1890ff'，不在 6 色里）：显示时归到蓝色，
  // 与 demo wlColorOf 的「总有一个选中色」同口径；点该色会把旧值规范化写回
  const groupSwatchColor = (color: string) =>
    GROUP_COLOR_OPTIONS.some((o) => o.value === color) ? color : QUANT_COLORS.info;

  // 打开管理弹窗；fromSidebar = 侧栏「新建自选组」入口，打开后聚焦新建名称框
  const openGroupManager = (fromSidebar = false) => {
    focusNewGroupRef.current = fromSidebar;
    setNewGroupName('');
    setNewGroupColor(QUANT_COLORS.info);
    setIsGroupManagerOpen(true);
  };

  // 行内重命名（blur / Enter 提交）：空名或未变化直接回滚显示，不打扰用户
  const handleRenameGroup = async (group: FavoriteGroup, rawName: string) => {
    const name = rawName.trim();
    if (!name || name === group.name) return;
    try {
      await dataApi.updateDataPool(group.id, {
        name,
        // 描述 / 颜色原样回传：后端 PUT 是整行覆盖，漏字段会被清空
        description: group.description,
        color: group.color,
      });
      message.success(t('dm_msg_group_renamed', { name }));
      await reloadGroups();
    } catch (error) {
      message.error(t('dm_msg_update_failed'));
      console.error('Failed to rename watchlist group:', error);
    }
  };

  // 点色块即时更新组色（demo：侧栏色点 / 卡顶色边 / ★ 同步）
  const handleUpdateGroupColor = async (group: FavoriteGroup, color: string) => {
    if (color === group.color) return;
    try {
      await dataApi.updateDataPool(group.id, {
        name: group.name,
        description: group.description,
        color,
      });
      await reloadGroups();
    } catch (error) {
      message.error(t('dm_msg_update_failed'));
      console.error('Failed to update watchlist group color:', error);
    }
  };

  // 底部新建行：名称 + 取色 → 建组；空名 / 重名在前端先挡（demo 同口径）
  const handleCreateGroup = async () => {
    const name = newGroupName.trim();
    if (!name) {
      message.warning(t('dm_msg_group_name_required'));
      return;
    }
    if (favoriteGroups.some((g) => g.name === name)) {
      message.warning(t('dm_msg_group_name_dup'));
      return;
    }
    try {
      const response = await dataApi.createDataPool({
        name,
        type: 'crypto',
        description: '',
        color: newGroupColor,
        tags: [],
      });
      if (response && response.pool_id) {
        setNewGroupName('');
        message.success(t('dm_msg_group_created'));
        await reloadGroups();
      } else {
        message.error(t('dm_msg_create_failed'));
      }
    } catch (error) {
      message.error(t('dm_msg_save_failed'));
      console.error('Failed to create watchlist group:', error);
    }
  };

  // 删除自选组
  const handleDeleteGroup = async (groupId: number, e?: React.MouseEvent) => {
    e?.stopPropagation();
    const group = favoriteGroups.find(g => g.id === groupId);
    if (group?.isDefault) {
      message.warning(t('dm_msg_default_group_cannot_delete'));
      return;
    }
    try {
      // 响应拦截器已解包：非 0 code 会走 reject 抛错，走到这里即成功
      await dataApi.deleteDataPool(groupId);
      message.success(t('dm_msg_group_deleted'));
      await reloadGroups(); // 刷新列表
      if (activeGroupId === groupId) {
        // 删除当前激活的组时，切换到第一个组
        const remainingGroups = favoriteGroups.filter(g => g.id !== groupId);
        if (remainingGroups.length > 0) {
          setActiveGroupId(remainingGroups[0].id);
        }
      }
    } catch (error) {
      message.error(t('dm_msg_group_delete_failed'));
      console.error('Failed to delete watchlist group:', error);
    }
  };

  // 添加货币对到自选组
  const handleAddToGroup = async (symbolId: string, groupId: number) => {
    try {
      // 获取当前组的资产列表
      const group = favoriteGroups.find(g => g.id === groupId);
      if (!group) return;

      // 合并新旧货币对，去重
      const existingAssets = group.symbolIds || [];
      const newAssets = [...new Set([...existingAssets, symbolId])];

      // 发送完整的货币对列表到后端（全量更新）
      await dataApi.addDataPoolAssets(groupId, {
        assets: newAssets,
        asset_type: 'crypto',
      });
      message.success(t('dm_msg_added_to_group'));
      // 更新本地自选组数据，不等待刷新
      updateGroupAssetCount(groupId, 1);
      await reloadGroups(); // 刷新列表
    } catch (error) {
      message.error(t('dm_msg_add_to_group_failed'));
      console.error('Failed to add to watchlist group:', error);
    }
  };

  // 从自选组移除
  const handleRemoveFromGroup = async (symbolId: string, groupId: number) => {
    try {
      // 获取当前组的资产列表
      const group = favoriteGroups.find(g => g.id === groupId);
      if (!group) return;

      // 过滤掉要移除的资产
      const newAssets = group.symbolIds.filter(id => id !== symbolId);

      // 使用addDataPoolAssets同步整个资产列表（后端会替换原有资产）
      // API拦截器在code===0时直接返回data，所以这里不需要检查code
      await dataApi.addDataPoolAssets(groupId, {
        assets: newAssets,
        asset_type: 'crypto',
      });
      message.success(t('dm_msg_removed_from_group'));
      // 更新本地自选组数据，不等待刷新
      updateGroupAssetCount(groupId, -1);
      await reloadGroups(); // 刷新列表
    } catch (error) {
      message.error(t('dm_msg_remove_from_group_failed'));
      console.error('Failed to remove from watchlist group:', error);
    }
  };

  // ==================== 批量添加自选方法 ====================

  // 打开批量添加弹窗
  const handleOpenBatchAdd = (group: FavoriteGroup, e?: React.MouseEvent) => {
    e?.stopPropagation();
    setBatchAddTargetGroup(group);
    setTransferTargetKeys([...group.symbolIds]);
    setTransferSelectedKeys([]);
    setIsBatchAddModalOpen(true);
  };

  // 关闭批量添加弹窗
  const handleCloseBatchAdd = () => {
    setIsBatchAddModalOpen(false);
    setBatchAddTargetGroup(null);
    setTransferTargetKeys([]);
    setTransferSelectedKeys([]);
  };

  // 确认批量添加
  const handleConfirmBatchAdd = async () => {
    if (!batchAddTargetGroup) return;

    try {
      // API拦截器在code===0时直接返回data，所以这里不需要检查code
      await dataApi.addDataPoolAssets(batchAddTargetGroup.id, {
        assets: transferTargetKeys,
        asset_type: 'crypto',
      });

      const addedCount = transferTargetKeys.filter(key => !batchAddTargetGroup.symbolIds.includes(key)).length;
      const removedCount = batchAddTargetGroup.symbolIds.filter(key => !transferTargetKeys.includes(key)).length;

      if (addedCount > 0 && removedCount > 0) {
        message.success(t('dm_msg_batch_mixed', { added: addedCount, removed: removedCount }));
      } else if (addedCount > 0) {
        message.success(t('dm_msg_batch_added', { n: addedCount }));
      } else if (removedCount > 0) {
        message.success(t('dm_msg_batch_removed', { n: removedCount }));
      } else {
        message.info(t('dm_msg_no_changes'));
      }

      // 更新本地自选组数据，不等待刷新
      const delta = addedCount - removedCount;
      if (delta !== 0) {
        updateGroupAssetCount(batchAddTargetGroup.id, delta);
      }
      await reloadGroups(); // 刷新列表
    } catch (error) {
      message.error(t('dm_msg_batch_add_failed'));
      console.error('Failed to batch-add symbols:', error);
    }

    handleCloseBatchAdd();
  };

  // 穿梭框数据变化
  const handleTransferChange = (nextTargetKeys: React.Key[]) => {
    setTransferTargetKeys(nextTargetKeys.map(key => String(key)));
  };

  // 穿梭框选择变化
  const handleTransferSelectChange = (sourceSelectedKeys: React.Key[], targetSelectedKeys: React.Key[]) => {
    setTransferSelectedKeys([...sourceSelectedKeys, ...targetSelectedKeys].map(key => String(key)));
  };

  // ==================== 其他方法 ====================

  // 拉取采集任务列表（服务端分页）
  // mode: 'reset'  —— 覆盖当前页（筛选变化 / 手动刷新 / 翻页 / 首屏）
  //       'refresh-page1' —— 仅刷新 page1，与已有列表按 task_id 合并状态（5s 自动刷新用）
  // 获取本地数据状态标签（口径 = 本地历史数据的覆盖与新鲜度）
  // §6.2 chip 化状态标签（ok/warn/down/quiet 四态）；语义 = 归档覆盖真实状态
  const getQualityTag = (quality?: string) => {
    switch (quality) {
      case 'good':
        return <span className="qc-chip ok">{t('dm_quality_good')}</span>;
      case 'warning':
        return <span className="qc-chip warn">{t('dm_quality_warning')}</span>;
      case 'none':
        return <span className="qc-chip quiet">{t('dm_quality_none')}</span>;
      default:
        return <span className="qc-chip quiet">{t('dm_quality_unknown')}</span>;
    }
  };

  // 数据状态列统一渲染：覆盖未落定（接口在途/尚未轮到）先转圈，落定后才给结论 chip
  const renderQualityCell = (s: SymbolData) =>
    s.qualityChecked ? getQualityTag(s.dataQuality) : (
      <span className="qc-chip quiet">
        <LoadingOutlined spin style={{ marginRight: 4 }} />
        {t('dm_quality_checking')}
      </span>
    );

  // 获取价格变化颜色（JS 侧语义色走 var(--qc-*)，跟主题切换）
  const getPriceChangeColor = (change: number) => change >= 0 ? 'var(--qc-success)' : 'var(--qc-error)';

  // 格式化成交量
  const formatVolume = (volume: number) => {
    if (volume >= 1e9) {
      return `${(volume / 1e9).toFixed(2)}B`;
    } else if (volume >= 1e6) {
      return `${(volume / 1e6).toFixed(2)}M`;
    } else if (volume >= 1e3) {
      return `${(volume / 1e3).toFixed(2)}K`;
    }
    return volume.toFixed(2);
  };

  // 自选组下拉菜单
  const getGroupMenuItems = (symbolId: string): MenuProps['items'] => {
    return [
      {
        key: 'header',
        label: <Text type="secondary" className="text-xs">{t('dm_add_to_group_header')}</Text>,
        disabled: true,
      },
      ...favoriteGroups.map(group => ({
        key: group.id,
        label: (
          <Space>
            <div className="h-2 w-2 rounded-full" style={{ backgroundColor: group.color }} />
            <span>{group.name}</span>
            {group.symbolIds.includes(symbolId) && <CheckCircleOutlined style={{ color: 'var(--qc-success)' }} />}
          </Space>
        ),
        onClick: () => {
          if (group.symbolIds.includes(symbolId)) {
            handleRemoveFromGroup(symbolId, group.id);
          } else {
            handleAddToGroup(symbolId, group.id);
          }
        },
      })),
    ];
  };

  // ==================== 渲染方法 ====================

  // ---- 采集任务表（demo「同步任务」卡排版：任务(含开始时间·范围次行)/状态/备注/操作） ----

  // 状态 → §6.2 chip（运行中带 pulse 圆点；等待中/取消中性）
  const renderGroupSidebar = () => (
    <div className="favorite-groups-sidebar w-full">
      <Card
        size="small"
        className="qc-card"
        title={
          <Space>
            <FolderOutlined />
            <span>{t('favorite_group')}</span>
          </Space>
        }
        extra={
          <Tooltip title={t('manage_watchlist')}>
            <Button
              type="text"
              size="small"
              icon={<SettingOutlined />}
              onClick={() => openGroupManager()}
            />
          </Tooltip>
        }
        styles={{ body: { padding: '8px 0' } }}
      >
        <Menu
          mode="inline"
          selectedKeys={[String(activeGroupId)]}
          onClick={({ key }) => {
            if (key === 'all') {
              setActiveGroupId(0);
            } else {
              setActiveGroupId(Number(key));
            }
          }}
          style={{ border: 'none' }}
          items={[
            {
              key: 'all',
              icon: <DatabaseOutlined />,
              label: (
                <Space className="w-full justify-between">
                  <span>{t('all')}</span>
                  <span className="qc-count-chip qc-mono">{symbols.length}</span>
                </Space>
              ),
            },
            ...favoriteGroups.map(group => ({
              key: String(group.id),
              icon: <FolderOutlined style={{ color: group.color }} />,
              label: (
                <Space className="w-full justify-between">
                  <span>{group.name}</span>
                  <span className="qc-count-chip qc-mono">{group.symbolIds.length}</span>
                </Space>
              ),
            })),
          ]}
        />
        
        <Divider style={{ margin: 'var(--spacing-qc-2) 0' }} />
        
        <Button
          type="dashed"
          block
          icon={<PlusOutlined />}
          onClick={() => openGroupManager(true)}
          className="mx-4"
          style={{ width: 'calc(100% - 32px)' }}
        >
          {t('create_watchlist')}
        </Button>
      </Card>
    </div>
  );

  // 渲染组管理弹窗（demo #mWl 对齐：每行 = 重命名输入 + 6 色块 + 计数 + 批量添加 + 删除；
  // 底部 = 新建名称 + 取色 + 关闭 / 新建组。删掉旧的「卡片列表抽屉 + 独立编辑弹窗」两套入口）
  const renderGroupManager = () => (
    <Modal
      className="qc-modal"
      open={isGroupManagerOpen}
      onCancel={() => setIsGroupManagerOpen(false)}
      afterOpenChange={(open) => {
        if (open && focusNewGroupRef.current) {
          focusNewGroupRef.current = false;
          newGroupInputRef.current?.focus();
        }
      }}
      title={
        <Space size={8}>
          <span>{t('manage_watchlist')}</span>
          <span className="qc-chip quiet">{t('default_group_undeletable')}</span>
        </Space>
      }
      footer={
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <Input
            ref={newGroupInputRef}
            value={newGroupName}
            onChange={(e) => setNewGroupName(e.target.value)}
            onPressEnter={handleCreateGroup}
            placeholder={t('dm_group_new_name_ph')}
            style={{ flex: 1, minWidth: 130, marginRight: 'auto' }}
            aria-label={t('dm_group_new_name_ph')}
          />
          <div className="dm-cpick" role="group" aria-label={t('color_tag')}>
            {/* 白勾与色块同源内联：色块恒为高饱和实色（组色候选，不映射品牌 token、与主题无关），
             *  勾固定白才亮暗两模式可读——theme.test 只允许 palettes.ts 持颜色字面量，组件样式随 background 同源内联 */}
            {GROUP_COLOR_OPTIONS.map((c) => (
              <QcTooltip key={c.value} title={c.label}><button
                type="button"
                className={`dm-csw${newGroupColor === c.value ? ' on' : ''}`}
                style={{ background: c.value, color: '#fff' }}
                aria-label={c.label}
                aria-pressed={newGroupColor === c.value}
                onClick={() => setNewGroupColor(c.value)}
              >
                <span aria-hidden="true">✓</span>
              </button></QcTooltip>
            ))}
          </div>
          <Button onClick={() => setIsGroupManagerOpen(false)}>{t('dm_close')}</Button>
          <Button type="primary" onClick={handleCreateGroup}>
            {t('dm_group_create')}
          </Button>
        </div>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        {[...favoriteGroups]
          .sort((a, b) => a.sortOrder - b.sortOrder)
          .map((group) => (
            <div
              key={group.id}
              style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}
            >
              <Input
                // key 绑组名：外部刷新后输入框取新值（行内编辑期间不被覆盖）
                key={`${group.id}-${group.name}`}
                defaultValue={group.name}
                aria-label={t('watchlist_name')}
                style={{ flex: 1, minWidth: 118 }}
                onPressEnter={(e) => e.currentTarget.blur()}
                onBlur={(e) => handleRenameGroup(group, e.target.value)}
              />
              <div className="dm-cpick" role="group" aria-label={t('color_tag')}>
                {GROUP_COLOR_OPTIONS.map((c) => (
                  <QcTooltip key={c.value} title={c.label}><button
                    type="button"
                    className={`dm-csw${groupSwatchColor(group.color) === c.value ? ' on' : ''}`}
                    style={{ background: c.value, color: '#fff' }}
                    aria-label={c.label}
                    aria-pressed={groupSwatchColor(group.color) === c.value}
                    onClick={() => handleUpdateGroupColor(group, c.value)}
                  >
                    <span aria-hidden="true">✓</span>
                  </button></QcTooltip>
                ))}
              </div>
              <span className="qc-count-chip qc-mono">
                {t('dm_group_symbols_n', { n: group.symbolIds.length })}
              </span>
              <QcTooltip title={t('dm_batch_add_title', { name: group.name })}>
                <Button
                  size="small"
                  icon={<ImportOutlined />}
                  onClick={(e) => handleOpenBatchAdd(group, e)}
                >
                  {t('dm_batch_add')}
                </Button>
              </QcTooltip>
              <QcTooltip title={group.isDefault ? t('default_group_undeletable') : t('dm_delete_group')}>
                <span style={{ display: 'inline-block' }}>
                  <Popconfirm
                    title={t('dm_confirm_delete_group')}
                    description={t('delete_description')}
                    onConfirm={(e) => handleDeleteGroup(group.id, e)}
                    disabled={group.isDefault}
                  >
                    <Button
                      size="small"
                      danger
                      icon={<DeleteOutlined />}
                      disabled={group.isDefault}
                    >
                      {t('dm_delete_group')}
                    </Button>
                  </Popconfirm>
                </span>
              </QcTooltip>
            </div>
          ))}
      </div>
      <p className="qc-footnote" style={{ marginTop: 12 }}>
        <span>{t('dm_group_manager_hint')}</span>
      </p>
    </Modal>
  );

  // 渲染批量添加穿梭框弹窗
  const renderBatchAddModal = () => {
    // 准备穿梭框数据
    const transferData = symbols.map(symbol => ({
      key: symbol.symbol,
      title: symbol.symbol,
      description: `${symbol.baseAsset}/${symbol.quoteAsset} · ${symbol.price ? '$' + symbol.price.toLocaleString() : '-'}`,
      disabled: false,
    }));

    return (
      <Modal
        className="qc-modal"
        title={
          <Space>
            <ImportOutlined />
            <span>{t('dm_batch_add_title', { name: batchAddTargetGroup?.name ?? '' })}</span>
          </Space>
        }
        open={isBatchAddModalOpen}
        onOk={handleConfirmBatchAdd}
        onCancel={handleCloseBatchAdd}
        width={800}
        okText={t('dm_ok_add')}
        cancelText={t('cancel')}
        destroyOnHidden
      >
        <div className="mb-4">
          <Text type="secondary">
            {t('dm_transfer_summary', { n: transferTargetKeys.length, total: symbols.length })}
          </Text>
        </div>
        <Transfer
          dataSource={transferData}
          titles={[t('dm_transfer_available'), t('dm_transfer_selected')]}
          targetKeys={transferTargetKeys}
          selectedKeys={transferSelectedKeys}
          onChange={handleTransferChange}
          onSelectChange={handleTransferSelectChange}
          render={item => (
            <div className="flex flex-col">
              <Text strong>{item.title}</Text>
              <Text type="secondary" className="text-xs">{item.description}</Text>
            </div>
          )}
          // antd v6：listStyle 已弃用，改 styles.section
          styles={{ section: { width: 360, height: 400 } }}
          showSearch
          filterOption={(inputValue, item) =>
            item.title!.toLowerCase().includes(inputValue.toLowerCase()) ||
            item.description!.toLowerCase().includes(inputValue.toLowerCase())
          }
          locale={{
            searchPlaceholder: t('search_symbol'),
            itemUnit: t('dm_item_unit'),
            itemsUnit: t('dm_items_unit'),
            notFoundContent: t('no_data'),
          }}
        />
      </Modal>
    );
  };

  // 渲染数据清理弹窗
  // 渲染货币对工具栏 - 参考策略回测页面风格
  // 行情标的页签底部「批量数据采集」：已选标的 × 数据类型 × 模式直接入队。
  // 与「数据采集」页签表单共用同一后端入口，区间/周期/并发取默认值（详细参数走那边）
  const handleQuickBatchCollect = async () => {
    if (selectedSymbols.length === 0) {
      message.warning(t('dm_msg_select_symbols_first'));
      return;
    }
    const KLINE_TYPES = new Set(['kline', 'markPriceKlines', 'indexPriceKlines', 'premiumIndexKlines']);
    const market = SYSTEM_CONFIG.crypto_trading_mode || 'spot';
    if (FUTURES_ONLY_KINDS.includes(quickDataType) && market === 'spot') {
      message.warning(t('dm_msg_futures_only', { type: DATA_KIND_LABEL[quickDataType] ?? quickDataType }));
      return;
    }
    const interval = KLINE_TYPES.has(quickDataType) ? ['15m', '1h', '1d'] : [];
    let requestPayload: QuickCollectRequest;
    try {
      requestPayload = buildQuickCollectRequest({
        symbols: selectedSymbols,
        exchange: SYSTEM_CONFIG.exchange,
        tradingMode: market,
        dataType: quickDataType,
        mode: quickMode,
        intervals: interval,
        start: dayjs().subtract(1, 'month').format('YYYY-MM-DD'),
        end: dayjs().format('YYYY-MM-DD'),
      });
    } catch (error) {
      // 任一标的无法映射到当前市场的完整 ID：整批中止，不发送部分请求
      message.error(t('dm_msg_invalid_instrument_id'));
      console.error('Failed to resolve instrument ids for quick collection:', error);
      return;
    }
    try {
      const response = await dataApi.downloadData(requestPayload);
      if (response.task_id) {
        // 仅用于任务行乐观展示：真实请求体不接受 markets/venues 等冗余字段
        const displayParams = {
          ...requestPayload,
          markets: [market === 'spot' ? 'spot' : 'future'],
          venues: [SYSTEM_CONFIG.exchange.toUpperCase()],
        };
        onBeginTask(response.task_id, displayParams, requestPayload.instrument_ids, interval);
        message.success(t('dm_msg_task_started', { type: quickDataType, market }));
      }
    } catch (error) {
      message.error(t('start_batch_collection_failed'));
      console.error('Failed to start quick batch collection:', error);
    }
  };

  // 清空选择
  const clearSelection = () => {
    setSelectedSymbols([]);
  };

  // 标的简况卡底「采集」：把该标的**并入**当前选中集（不清空用户已有勾选），
  // 然后把底部「批量数据采集」卡滚到视口中央 —— 真正的下发动作在卡里（已选 × 类型 × 模式）
  const handleSymbolCollect = (symbol: string) => {
    setSelectedSymbols((prev) => (prev.includes(symbol) ? prev : [...prev, symbol]));
    requestAnimationFrame(() => {
      document.getElementById('dm-quick-collect')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
  };

  const renderSymbolToolbar = () => (
    <div className="mb-4">
      {/* §6.6 工具栏：搜索 + 计价货币 ichip + 排序 + 右侧刷新 */}
      <PageToolbar
        search={{
          value: searchText,
          onChange: setSearchText,
          placeholder: t('search_symbol'),
          ariaLabel: t('search_symbol'),
        }}
        filters={
          <>
            {/* 质量 chips（demo #symChips）：与搜索 / 计价货币是交集；两组 chips 都含「全部」，各加一个 10.5px 组名前缀避免撞在一起 */}
            <span className="qc-card-sub">{t('data_quality')}</span>
            <div role="group" aria-label={t('data_quality')} style={{ display: 'contents' }}>
              {([
                { value: 'all', label: t('all') },
                { value: 'good', label: t('dm_filter_quality_good') },
                { value: 'issue', label: t('dm_filter_quality_issue') },
                { value: 'nodata', label: t('dm_filter_quality_nodata') },
              ] as const).map((chip) => (
                <button
                  key={chip.value}
                  type="button"
                  className={`qc-ichip${qualityFilter === chip.value ? ' qc-ichip-on' : ''}`}
                  aria-pressed={qualityFilter === chip.value}
                  onClick={() => setQualityFilter(chip.value)}
                >
                  {chip.label}
                </button>
              ))}
            </div>
            <span className="qc-card-sub">{t('quote_currency')}</span>
            <div role="group" aria-label={t('quote_currency')} style={{ display: 'contents' }}>
              {(['all', 'USDT', 'BTC', 'ETH'] as const).map((q) => (
                <button
                  key={q}
                  type="button"
                  className={`qc-ichip${quoteFilter === q ? ' qc-ichip-on' : ''}`}
                  onClick={() => setQuoteFilter(q)}
                >
                  {q === 'all' ? t('all') : q}
                </button>
              ))}
            </div>
            <Select
              aria-label={t('dm_sort')}
              value={`${sortField}-${sortOrder}`}
              onChange={(value) => {
                const [field, order] = value.split('-');
                setSortField(field as SortField);
                setSortOrder(order as SortOrder);
              }}
              style={{ width: 170 }}
              options={[
                { value: 'rank-asc', label: t('sort_by_rank') },
                { value: 'symbol-asc', label: t('sort_by_name_asc') },
                { value: 'symbol-desc', label: t('sort_by_name_desc') },
                { value: 'price-desc', label: t('sort_by_price_desc') },
                { value: 'price-asc', label: t('sort_by_price_asc') },
                { value: 'change-desc', label: t('sort_by_change_desc') },
                { value: 'change-asc', label: t('sort_by_change_asc') },
                { value: 'volume-desc', label: t('sort_by_volume_desc') },
              ]}
            />
          </>
        }
        count={(() => {
          // 与 DataTable 分页口径一致；空表按「0 / 共 0」显示
          const total = filteredSymbols.length;
          if (total === 0) return t('shown_range', { start: 0, end: 0, total: 0 });
          const page = Math.min(Math.max(1, currentPage), Math.max(1, Math.ceil(total / pageSize)));
          return t('shown_range', {
            start: (page - 1) * pageSize + 1,
            end: Math.min(page * pageSize, total),
            total,
          });
        })()}
        actions={
          <Space size="small">
            <Button
              icon={<SyncOutlined />}
              onClick={() => {
                setSyncing(true);
                dataApi
                  .syncInstruments('crypto')
                  .then(() => {
                    message.success(t('dm_sync_done'));
                    return onRefresh();
                  })
                  .catch(() => message.error(t('dm_sync_failed')))
                  .finally(() => setSyncing(false));
              }}
              loading={syncing}
            >
              {t('dm_sync_instruments')}
            </Button>
            <Button
              icon={<ReloadOutlined />}
              onClick={onRefresh}
              loading={symbolLoading}
            >
              {t('refresh')}
            </Button>
          </Space>
        }
      />

    </div>
  );

  // 检查货币对是否在任何自选组中
  const isSymbolInAnyGroup = (symbolId: string) => {
    return favoriteGroups.some(group => group.symbolIds.includes(symbolId));
  };

  // 获取货币对所在的第一个自选组（用于显示星星颜色）
  const getSymbolFirstGroup = (symbolId: string) => {
    return favoriteGroups.find(group => group.symbolIds.includes(symbolId));
  };

  // 行情标的详情面板：列表 expandedRowRender 与卡片 renderExpanded 共用同一份 JSX（逐字一致）。
  // 形制对齐 demo `XP_BUILD.sym`：卡头「标的简况 + symbol + rank + 状态 chip + 右侧 24h 涨跌」，
  // 六行 kv 表（价格 / 24h 成交量 / 市场 / 所属自选组 / 累计 bar / 采集口径），卡底「采集 / 质量」。
  // 累计 bar 与采集口径来自 GET /data/archive/symbol-coverage（按符号缓存，展开才拉）
  const renderSymbolDetail = (s: SymbolData) => {
    const change = s.priceChangePercent24h;
    const isLoading = marketDataLoading[s.symbol];
    // 所属自选组（可多组）：面板直接列全，未加入任何组时给弱提示
    const symbolGroups = favoriteGroups.filter(group => group.symbolIds.includes(s.symbol));
    const coverage = symbolCoverage[s.symbol];
    // 0 行 = 真的没采过 bar；未回来 = 还不知道 —— 两种都落「—」，不写 0 冒充
    const barRows = coverage && coverage.bar_rows > 0 ? coverage.bar_rows.toLocaleString() : '—';
    const collectSpec = coverage && coverage.intervals.length > 0
      ? `${coverage.intervals.join(' · ')} · ${t('dm_wm_latest')} ${coverage.latest_date ?? '—'}`
      : '—';
    const row = (key: string, label: string, value: React.ReactNode, mono = true) => (
      <tr key={key}>
        <td className="k">{label}</td>
        <td className={`v${mono ? ' qc-mono' : ''}`}>{value}</td>
      </tr>
    );
    return (
      <div className="qc-exp-panel" onClick={(e) => e.stopPropagation()}>
        <Flex align="center" gap={6} wrap style={{ minWidth: 0 }}>
          <span style={{ fontSize: 13, fontWeight: 650 }}>{t('dm_symbol_profile')}</span>
          <span className="qc-mono" style={{ fontSize: 12, color: 'var(--qc-text-secondary)' }}>{s.symbol}</span>
          {s.rank ? <span className="qc-chip quiet qc-mono">#{s.rank}</span> : null}
          {renderQualityCell(s)}
          {/* 表内展开时面板宽 = 表格宽（1200 > 可视 958），靠右对齐会把涨跌推出可视区，故跟随流内排 */}
          <span className="qc-cell-time qc-mono">
            {t('change_24h')}{' '}
            {isLoading ? <Spin size="small" /> : change == null ? '—' : (
              <span style={{ color: getPriceChangeColor(change) }}>
                {change >= 0 ? '+' : ''}{change.toFixed(2)}%
              </span>
            )}
          </span>
        </Flex>
        <table className="qc-kvtab" style={{ marginTop: 8 }}>
          <tbody>
            {row('price', t('dm_symbol_price'),
              isLoading ? <Spin size="small" /> : s.price ? `$${s.price.toLocaleString()}` : '—')}
            {row('volume', t('volume_24h'),
              isLoading ? <Spin size="small" /> : s.volume24h ? formatVolume(s.volume24h) : '—')}
            {/* 本页只列现货标的：市场是恒定真值，不是编造的分类 */}
            {row('market', t('dm_symbol_market'), t('spot'), false)}
            {row('groups', t('dm_symbol_groups'), symbolGroups.length === 0 ? (
              <span style={{ fontWeight: 500, color: 'var(--qc-text-quaternary)' }}>{t('dm_symbol_no_group')}</span>
            ) : (
              <span style={{ display: 'inline-flex', flexWrap: 'wrap', gap: '5px 6px', alignItems: 'center' }}>
                {symbolGroups.map(group => (
                  <span
                    key={group.id}
                    className="qc-chip quiet"
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: 5,
                      fontSize: 11,
                      fontWeight: 500,
                    }}
                  >
                    <span
                      aria-hidden
                      style={{
                        width: 6,
                        height: 6,
                        flex: '0 0 6px',
                        borderRadius: 3,
                        background: group.color || WATCHLIST_COLOR_PURPLE,
                      }}
                    />
                    {group.name}
                  </span>
                ))}
              </span>
            ), false)}
            {row('bars', t('dm_symbol_cum_bars'), barRows)}
            {row('spec', t('dm_symbol_collect_spec'), collectSpec)}
          </tbody>
        </table>
        <Flex align="center" gap={8} wrap style={{ marginTop: 11 }}>
          <Button type="primary" size="small" onClick={() => handleSymbolCollect(s.symbol)}>
            {t('collect')}
          </Button>
          <Button size="small" onClick={() => onOpenQualityTab()}>
            {t('quality')}
          </Button>
          <span className="qc-card-sub" style={{ marginInlineStart: 4 }}>{t('dm_symbol_actions_hint')}</span>
        </Flex>
      </div>
    );
  };

  // 列表视图列定义（§6.5：标的双列 mono / 数值右侧 mono / 空值「—」/ 操作 24px）
  const symbolColumns: TableProps<SymbolData>['columns'] = [
    {
      title: '',
      key: 'inGroup',
      width: 44,
      render: (_: unknown, record: SymbolData) => {
        // 在"全部"视图时，检查是否在任何自选组中
        // 在特定自选组视图时，只检查是否在当前组中
        const isInActiveGroup = activeGroup
          ? activeGroup.symbolIds.includes(record.symbol)
          : isSymbolInAnyGroup(record.symbol);
        // 获取要显示的组（用于星星颜色）
        const displayGroup = activeGroup || getSymbolFirstGroup(record.symbol);

        return (
          <Dropdown
            menu={{ items: getGroupMenuItems(record.symbol) }}
            trigger={['click']}
          >
            <button
              type="button"
              className="qc-mini-btn qc-icon-only"
              aria-label={t('favorite_group')}
              onClick={(e) => e.stopPropagation()}
            >
              {isInActiveGroup
                ? <StarFilled style={{ color: displayGroup?.color || 'var(--qc-warning)' }} />
                : <StarOutlined />}
            </button>
          </Dropdown>
        );
      },
    },
    {
      title: t('symbol'),
      dataIndex: 'symbol',
      key: 'symbol',
      // 196：最宽 symbol「1000CHEEMS/USDT」(15 字符 mono) + 三角 + #rank chip 仍不折行；
      // 旧值 200 被 antd 按比例摊余宽撑到 226（右侧空出一条），才是「标的列过宽」的真因
      width: 196,
      render: (text: string, record: SymbolData) => (
        <span className="qc-row-chips">
          {/* 行首三角自绘（antd 展开列已关；旋转由 .qc-cell-caret.is-open 负责） */}
          <svg
            className={`qc-cell-caret${record.symbol === expandedSymbolKey ? ' is-open' : ''}`}
            viewBox="0 0 12 12"
            aria-hidden="true"
          >
            <path d="M3.2 2.2 9 6l-5.8 3.8z" fill="currentColor" />
          </svg>
          <span className="qc-cell-id">{text}</span>
          {record.rank && <span className="qc-chip quiet qc-mono">#{record.rank}</span>}
          {record.hasData && <span className="qc-chip ok"><span className="qc-pdot" />{t('dm_live')}</span>}
        </span>
      ),
    },
    {
      title: t('latest_price'),
      dataIndex: 'price',
      key: 'price',
      width: 104,
      align: 'right' as const,
      render: (price: number | null, record: SymbolData) => {
        if (marketDataLoading[record.symbol]) {
          return <Spin size="small" />;
        }
        return price
          ? <span className="qc-mono">${price.toLocaleString()}</span>
          : <span className="qc-cell-none">—</span>;
      },
    },
    {
      title: t('change_24h'),
      key: 'change',
      width: 78,
      align: 'right' as const,
      render: (_: unknown, record: SymbolData) => {
        if (marketDataLoading[record.symbol]) {
          return <Spin size="small" />;
        }
        if (record.priceChangePercent24h === null) return <span className="qc-cell-none">—</span>;
        const cls = record.priceChangePercent24h >= 0 ? 'qc-cell-up' : 'qc-cell-down';
        return (
          <span className={`qc-mono ${cls}`}>
            {record.priceChangePercent24h >= 0 ? '+' : ''}
            {record.priceChangePercent24h.toFixed(2)}%
          </span>
        );
      },
    },
    {
      title: t('volume_24h'),
      dataIndex: 'volume24h',
      key: 'volume24h',
      width: 84,
      align: 'right' as const,
      render: (volume: number | null, record: SymbolData) => {
        if (marketDataLoading[record.symbol]) {
          return <Spin size="small" />;
        }
        return volume
          ? <span className="qc-mono">{formatVolume(volume)}</span>
          : <span className="qc-cell-none">—</span>;
      },
    },
    {
      title: t('market_cap'),
      dataIndex: 'marketCap',
      key: 'marketCap',
      width: 96,
      align: 'right' as const,
      render: (cap?: number) => cap
        ? <span className="qc-mono">${(cap / 1000000000).toFixed(2)}B</span>
        : <span className="qc-cell-none">—</span>,
    },
    {
      title: t('data_status'),
      key: 'dataStatus',
      // 本地数据 chip + 更新时间两件套（实测最宽「数据齐 + 11-22 04:00」≈128）
      width: 132,
      render: (_: unknown, record: SymbolData) => (
        <span className="qc-row-chips">
          {renderQualityCell(record)}
          {record.lastUpdateTime && (
            <span className="qc-cell-time qc-mono">{record.lastUpdateTime}</span>
          )}
        </span>
      ),
    },
    {
      title: t('auto_update'),
      key: 'autoUpdate',
      width: 80,
      render: (_: unknown, record: SymbolData) => (
        <Switch
          size="small"
          checked={record.autoUpdate}
          onClick={(_checked, e) => e.stopPropagation()}
          onChange={(checked) => {
            setSymbols(prev =>
              prev.map(s => s.symbol === record.symbol ? { ...s, autoUpdate: checked } : s)
            );
          }}
        />
      ),
    },
    {
      title: t('action'),
      key: 'action',
      width: 80,
      fixed: 'right',
      render: (_: unknown, record: SymbolData) => (
        <div className="qc-row-actions">
          {!record.hasData ? (
            <Tooltip title={t('collect')}>
              <button
                type="button"
                className="qc-mini-btn qc-icon-only"
                aria-label={t('collect')}
                onClick={(e) => {
                  e.stopPropagation();
                  onStartSingle(record.symbol);
                }}
              >
                <CloudDownloadOutlined />
              </button>
            </Tooltip>
          ) : (
            <>
              <Tooltip title={t('quality')}>
                <button
                  type="button"
                  className="qc-mini-btn qc-icon-only"
                  aria-label={t('quality')}
                  onClick={(e) => {
                    e.stopPropagation();
                    onCheckQuality(record.symbol, '1h');
                  }}
                >
                  <BarChartOutlined />
                </button>
              </Tooltip>
              <Tooltip title={t('update')}>
                <button
                  type="button"
                  className="qc-mini-btn qc-icon-only"
                  aria-label={t('update')}
                  onClick={(e) => {
                  e.stopPropagation();
                  onStartSingle(record.symbol);
                }}
                >
                  <ReloadOutlined />
                </button>
              </Tooltip>
            </>
          )}
        </div>
      ),
    },
  ];

  // 渲染列表视图（DataTable：qc-table 密度 + 空态 + §6.7 自绘分页）
  const renderListView = () => (
    <DataTable<SymbolData>
      columns={symbolColumns}
      dataSource={filteredSymbols}
      rowKey="symbol"
      loading={symbolLoading}
      // 列宽合计 926（含勾选列 36）：= 表格最小宽度。1500 宽下主列可视 ≈958，多出的 30px
      // 均摊给各列（不再全部堆到「标的」），不出横向滚动；1280/1024 才在表格内部滚
      scroll={{ x: 926 }}
      rowSelection={{
        selectedRowKeys: selectedSymbols,
        onChange: (keys) => setSelectedSymbols(keys as string[]),
      }}
      pagination={{
        current: currentPage,
        pageSize: pageSize,
        total: filteredSymbols.length,
        showSizeChanger: true,
        pageSizeOptions: PAGE_SIZE_OPTIONS,
        onChange: handlePageChange,
      }}
      emptyTitle={t('no_data')}
      emptyDescription={searchText.trim() ? t('dm_search_no_match', { q: searchText.trim() }) : undefined}
      // 行内展开（一次一行）：点行走 antd expandRowByClick，展开态视觉由行首三角 .qc-cell-caret.is-open 表达；
      // 卡片视图复用同一 expandedSymbolKey 与同一块面板（见 renderCardView）
      expandable={{
        expandedRowKeys: expandedSymbolKey ? [expandedSymbolKey] : [],
        expandedRowRender: (record) => renderSymbolDetail(record),
        expandRowByClick: true,
        showExpandColumn: false,
        onExpand: (expanded, record) => setExpandedSymbolKey(expanded ? record.symbol : ''),
      }}
      onRow={(record) => ({
        tabIndex: 0,
        'aria-expanded': record.symbol === expandedSymbolKey,
        style: { cursor: 'pointer' },
        onKeyDown: (e) => {
          // 只认行自身获得焦点时（行内按钮/开关上的按键归控件）
          if (e.target !== e.currentTarget) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            setExpandedSymbolKey((prev) => (prev === record.symbol ? '' : record.symbol));
          }
        },
      })}
    />
  );

  // 渲染卡片视图
  const renderCardView = () => {
    // 计算当前页的货币对
    const startIndex = (currentPage - 1) * pageSize;
    const endIndex = startIndex + pageSize;
    const currentPageSymbols = filteredSymbols.slice(startIndex, endIndex);

    return (
      <>
        {/* 卡片与列表共用同一块详情面板：面板由 ExpandableCardGrid 插到被点卡片所在视觉行之后（跨全宽） */}
        <ExpandableCardGrid<SymbolData>
          items={currentPageSymbols}
          getKey={(s) => s.symbol}
          expandedKey={expandedSymbolKey || null}
          gutter={[16, 16]}
          renderCard={(symbol) => {
            // 在"全部"视图时，检查是否在任何自选组中
            // 在特定自选组视图时，只检查是否在当前组中
            const isInActiveGroup = activeGroup
              ? activeGroup.symbolIds.includes(symbol.symbol)
              : isSymbolInAnyGroup(symbol.symbol);
            // 获取要显示的组（用于星星颜色和边框）
            const displayGroup = activeGroup || getSymbolFirstGroup(symbol.symbol);
            const isLoading = marketDataLoading[symbol.symbol];
            const isOpen = expandedSymbolKey === symbol.symbol;
            return (
              <Card
                size="small"
                className={`qc-card${isOpen ? ' qc-card-selected' : ''}`}
                title={
                  <Space>
                    <Text strong>{symbol.symbol}</Text>
                    {symbol.rank && <span className="qc-count-chip qc-mono">#{symbol.rank}</span>}
                  </Space>
                }
                extra={
                  <Dropdown menu={{ items: getGroupMenuItems(symbol.symbol) }} trigger={['click']}>
                    <Button
                      type="text"
                      size="small"
                      icon={isInActiveGroup ? <StarFilled style={{ color: displayGroup?.color || 'var(--qc-warning)' }} /> : <StarOutlined />}
                      onClick={(e) => e.stopPropagation()}
                    />
                  </Dropdown>
                }
                style={{
                  borderTop: `3px solid ${isInActiveGroup ? displayGroup?.color : 'transparent'}`,
                  cursor: 'pointer',
                }}
                onClick={() => setExpandedSymbolKey((prev) => (prev === symbol.symbol ? '' : symbol.symbol))}
              >
                <Space orientation="vertical" className="w-full">
                  <Row justify="space-between">
                    <Text type="secondary">{t('dm_card_price')}</Text>
                    {isLoading ? <Spin size="small" /> : (
                      <Text strong className="text-base">
                        {symbol.price ? `$${symbol.price.toLocaleString()}` : '-'}
                      </Text>
                    )}
                  </Row>
                  <Row justify="space-between">
                    <Text type="secondary">{t('change_24h')}</Text>
                    {isLoading ? <Spin size="small" /> : (
                      <Text style={{ color: getPriceChangeColor(symbol.priceChangePercent24h || 0) }}>
                        {symbol.priceChangePercent24h !== null ? (
                          <>
                            {symbol.priceChangePercent24h >= 0 ? '+' : ''}
                            {symbol.priceChangePercent24h.toFixed(2)}%
                          </>
                        ) : '-'}
                      </Text>
                    )}
                  </Row>
                  <Row justify="space-between">
                    <Text type="secondary">{t('dm_volume')}</Text>
                    {isLoading ? <Spin size="small" /> : (
                      <Text>{symbol.volume24h ? formatVolume(symbol.volume24h) : '-'}</Text>
                    )}
                  </Row>
                  <Divider style={{ margin: 'var(--spacing-qc-2) 0' }} />
                  <Row justify="space-between" align="middle">
                    {renderQualityCell(symbol)}
                    <Space>
                      {!symbol.hasData ? (
                        <Button
                          type="primary"
                          size="small"
                          icon={<CloudDownloadOutlined />}
                          onClick={(e) => {
                            e.stopPropagation();
                            onStartSingle(symbol.symbol);
                          }}
                        >
                          {t('collect')}
                        </Button>
                      ) : (
                        <Button
                          size="small"
                          icon={<BarChartOutlined />}
                          onClick={(e) => {
                            e.stopPropagation();
                            onCheckQuality(symbol.symbol, '1h');
                          }}
                        >
                          {t('quality')}
                        </Button>
                      )}
                    </Space>
                  </Row>
                </Space>
              </Card>
            );
          }}
          renderExpanded={(symbol) => renderSymbolDetail(symbol)}
        />
        <Row justify="center" className="mt-4">
          <Pagination
            current={currentPage}
            pageSize={pageSize}
            total={filteredSymbols.length}
            showSizeChanger
            pageSizeOptions={PAGE_SIZE_OPTIONS}
            showTotal={(total) => t('dm_total_n', { n: total })}
            onChange={handlePageChange}
          />
        </Row>
      </>
    );
  };

  // 渲染货币对列表 - 响应式布局：小屏幕自选组在上，列表在下
  // 行情标的页签底部「批量数据采集」卡（demo #dm-symbols 第二块卡）：
  // 只暴露「已选标的 × 数据类型 × 模式」，提交后任务落到「数据采集」页签
  const renderQuickBatchCollect = () => (
    <Card
      id="dm-quick-collect"
      className="qc-card"
      style={{ marginTop: 12 }}
      title={t('dm_bulk_collect_title')}
      extra={<span className="qc-card-sub qc-mono">{t('dm_quick_collect_hint')}</span>}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <span className="qc-card-sub">{t('dm_selected_symbols')}</span>
        <span className="qc-chip quiet qc-mono">{t('dm_selected_count', { n: selectedSymbols.length })}</span>
        {selectedSymbols.length > 0 && (
          <Button type="link" size="small" onClick={clearSelection} style={{ padding: 0, height: 'auto', fontSize: 11 }}>
            {t('clear_selection')}
          </Button>
        )}
        <Select
          aria-label={t('dm_form_datatype')}
          value={quickDataType}
          onChange={(value) => setQuickDataType(value as DataKind)}
          style={{ width: 240 }}
          showSearch
          optionFilterProp="label"
          options={dataTypeOptions}
          popupMatchSelectWidth={false}
        />
        <Segmented
          className="qc-seg"
          value={quickMode}
          onChange={(value) => setQuickMode(value as 'inc' | 'full')}
          options={[
            { label: t('dm_mode_inc'), value: 'inc' },
            { label: t('dm_mode_full'), value: 'full' },
          ]}
        />
        <Button
          type="primary"
          icon={<CloudDownloadOutlined />}
          disabled={selectedSymbols.length === 0}
          onClick={handleQuickBatchCollect}
        >
          {t('dm_start_collect')}
        </Button>
      </div>
      <div className="qc-footnote">
        <span>{t('dm_quick_collect_footnote')}</span>
      </div>
    </Card>
  );

  const renderSymbolList = () => (
    <>
      {/* demo .dm-layout：自选组固定 210px + 主列自适应（<lg 整列堆叠） */}
      <div className="dm-split">
        <aside className="dm-split-side" aria-label={t('favorite_group')}>
          {renderGroupSidebar()}
        </aside>
        <div className="dm-split-main">
          {renderSymbolToolbar()}
          <Card
            className="qc-card"
            title={t('dm_symbols_title')}
            extra={<span className="qc-card-sub qc-mono">{t('dm_symbols_card_hint')}</span>}
          >
            {viewType === 'list' ? renderListView() : renderCardView()}
            <div className="qc-footnote">
              <span>{t('dm_symbols_footnote')}</span>
            </div>
          </Card>
        </div>
      </div>
      {renderQuickBatchCollect()}
    </>
  );


  // 壳重拉目录后：回第一页 + 重新拉行情（refreshVersion 由壳在 fetch 后自增）
  useEffect(() => {
    setCurrentPage(1);
    setHasFetchedMarketData(false);
  }, [refreshVersion]);

  // 卸载时取消未完成的行情请求（原在壳的挂载 effect 里，随行情逻辑下移）
  useEffect(() => () => marketDataAbortRef.current?.abort(), []);

  return (
    <>
      {renderSymbolList()}
      {renderGroupManager()}
      {renderBatchAddModal()}
    </>
  );
}
