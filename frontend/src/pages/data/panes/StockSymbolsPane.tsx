import { useCallback, useEffect, useRef, useState } from 'react';
import { App, Button, Card, Dropdown, Pagination, Segmented, Select, Space } from 'antd';
import type { MenuProps } from 'antd';
import { CheckCircleOutlined, CloudDownloadOutlined, ReloadOutlined, StarFilled, StarOutlined, SyncOutlined } from '@ant-design/icons';
import type { TableProps } from 'antd';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { InstrumentItem, InstrumentQuote, StockCoverageItem } from '@/api/dataApi';
import type { Task } from '@/types/data';
import DataTable from '@/components/ui/DataTable';
import { ExpandableCardGrid } from '@/components/ui/ExpandableCardGrid';
import { useViewType } from '@/hooks/useViewType';
import { useGlobalPageSize } from '@/hooks/useGlobalPageSize';
import { PAGE_SIZE_OPTIONS } from '@/constants/pagination';
import PageToolbar from '@/components/ui/PageToolbar';
import { STOCK_BOARD_LABEL_KEY, STOCK_BOARDS } from '@/constants/instruments';
import FavoriteGroupPanel, { useFavoriteGroups } from '../FavoriteGroupPanel';
import { fetchAllInstruments } from '../dataConfig';
import { formatQuoteChangePercent, formatQuotePrice, formatQuoteVolume, quoteChangeClass } from '../quoteFormat';


function statusChipClass(status: InstrumentItem['status']) {
  if (status === 'active') return 'ok';
  return status === 'suspended' ? 'warn' : 'quiet';
}

/**
 * 股票标的目录：真实读 `/data/instruments?asset_class=stock&market=...`。
 *
 * A 股（cn_a）与美股（us）互不混排，顶部市场分段切换；美股额外显示「日线」覆盖率
 * （`/data/stock/coverage`，按页批量）并支持行内采集 / 采集未采集。
 * A 股追加来自新浪全市场快照的最新价 / 涨跌幅 / 成交额（后端缓存约 60 秒，缺值显示 —）；
 * 美股暂无报价源，只展示目录字段与真实 parquet 状态，不编造行情价。
 */
export default function StockSymbolsPane() {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const [items, setItems] = useState<InstrumentItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [market, setMarket] = useState<'cn_a' | 'us'>('cn_a');
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [venue, setVenue] = useState<string>('all');
  const [board, setBoard] = useState<string>('all');
  const [status, setStatus] = useState<InstrumentItem['status'] | 'all'>('all');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useGlobalPageSize();
  const [candidates, setCandidates] = useState<string[]>([]);
  const [candidatesTotal, setCandidatesTotal] = useState(0);
  const [expandedKey, setExpandedKey] = useState<string | null>(null);
  // 日线覆盖率：instrument_id → footer 统计（美股视图用，A 股不查）
  const [coverage, setCoverage] = useState<Record<string, StockCoverageItem>>({});
  // A 股当前页报价：instrument_id → 最新价 / 涨跌幅 / 成交额（美股不查，无数据源也不编造）
  const [quotes, setQuotes] = useState<Record<string, InstrumentQuote>>({});
  const [quotesAsOf, setQuotesAsOf] = useState<string | null>(null);
  // 正在跑的美股采集任务：运行期间页内未采集标的显示「采集中」，并按 5s 静默刷新
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const [rowCollecting, setRowCollecting] = useState<string | null>(null);
  const [bulkCollecting, setBulkCollecting] = useState(false);
  const viewType = useViewType();
  const requestId = useRef(0);

  // 自选组按资产类别隔离（data_pools.type = stock）
  const { groups, activeGroupId, setActiveGroupId, reload: reloadGroups } = useFavoriteGroups('stock');
  const activeGroup = groups.find((group) => group.id === activeGroupId);

  // 批量添加的候选 = 当前市场目录里全部 instrument_id（组内成员存的也是 instrument_id）
  const loadCandidates = useCallback(async () => {
    try {
      const data = await fetchAllInstruments({ asset_class: 'stock', market });
      setCandidates(data.items.map((item) => item.instrument_id));
      setCandidatesTotal(data.total);
    } catch (error) {
      console.warn('Load stock candidates failed:', error);
    }
  }, [market]);

  useEffect(() => {
    void loadCandidates();
  }, [loadCandidates, groups.length]);

  // 搜索防抖：输入 250ms 后才发请求；回车/清空立即生效
  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(search.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  // 覆盖率只查当前页（≤ pageSize 个），失败不阻塞目录展示
  const loadCoverage = useCallback(
    async (pageItems: InstrumentItem[]) => {
      if (market !== 'us' || pageItems.length === 0) {
        setCoverage({});
        return;
      }
      try {
        const data = await dataApi.getStockCoverage(
          'us',
          pageItems.map((item) => item.instrument_id),
        );
        setCoverage(Object.fromEntries((data?.items ?? []).map((item) => [item.instrument_id, item])));
      } catch (error) {
        console.warn('Load us coverage failed:', error);
      }
    },
    [market],
  );

  // 报价只查当前页，独立于目录：失败只清空报价（列显示 —），不阻塞目录展示
  const loadQuotes = useCallback(
    async (pageItems: InstrumentItem[], requestKey: number) => {
      if (market !== 'cn_a' || pageItems.length === 0) {
        setQuotes({});
        setQuotesAsOf(null);
        return;
      }
      try {
        const data = await dataApi.getStockQuotes('cn_a', pageItems.map((item) => item.instrument_id));
        if (requestKey !== requestId.current) return;
        setQuotes(Object.fromEntries((data?.items ?? []).map((quote) => [quote.instrument_id, quote])));
        setQuotesAsOf(data?.as_of ?? null);
      } catch (error) {
        if (requestKey !== requestId.current) return;
        setQuotes({});
        setQuotesAsOf(null);
        console.warn('Load stock quotes failed:', error);
      }
    },
    [market],
  );

  const fetchInstruments = useCallback(async () => {
    const id = ++requestId.current;
    try {
      setLoading(true);
      // 选中自选组 = 服务端按 instrument_id 白名单过滤（不是只筛当前页）
      if (activeGroup && activeGroup.symbolIds.length === 0) {
        setItems([]);
        setTotal(0);
        setCoverage({});
        setQuotes({});
        setQuotesAsOf(null);
        return;
      }
      const data = await dataApi.getInstruments({
        asset_class: 'stock',
        market,
        venue: venue === 'all' ? undefined : venue,
        board: board === 'all' ? undefined : board,
        status: status === 'all' ? undefined : status,
        q: query || undefined,
        instrument_ids: activeGroup ? activeGroup.symbolIds.join(',') : undefined,
        limit: pageSize,
        offset: (page - 1) * pageSize,
      });
      // 快速切筛选时只认最后一次请求，避免旧响应覆盖新结果
      if (id !== requestId.current) return;
      const pageItems = data?.items ?? [];
      setItems(pageItems);
      setTotal(data?.total ?? 0);
      void loadCoverage(pageItems);
      if (market === 'cn_a') void loadQuotes(pageItems, id);
      else {
        setQuotes({});
        setQuotesAsOf(null);
      }
    } catch (error) {
      if (id !== requestId.current) return;
      setItems([]);
      setTotal(0);
      setCoverage({});
      setQuotes({});
      setQuotesAsOf(null);
      message.error(t('dm_stock_load_failed'));
      console.error('Load stock instruments failed:', error);
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [activeGroup, board, loadCoverage, loadQuotes, market, message, page, pageSize, query, status, t, venue]);

  useEffect(() => {
    void fetchInstruments();
  }, [fetchInstruments]);

  const [syncing, setSyncing] = useState(false);

  // 目录同步：按当前市场拉（美股走 Nasdaq Trader 目录，与 A 股源无关）
  const handleSync = async () => {
    setSyncing(true);
    try {
      await dataApi.syncInstruments('stock', market);
      message.success(t('dm_sync_done'));
      await fetchInstruments();
    } catch {
      message.error(t('dm_sync_failed'));
    } finally {
      setSyncing(false);
    }
  };

  // 发起美股采集任务（单只 / 全部未采集），任务在后台逐标的跑，页面按 5s 刷新覆盖率
  const startCollect = async (payload: Record<string, unknown>) => {
    const response = await dataApi.downloadData(payload);
    if (response?.task_id) {
      setActiveTaskId(response.task_id);
      message.success(t('dm_stock_collect_started'));
    } else {
      message.error(t('dm_stock_collect_failed'));
    }
  };

  const collectOne = async (instrumentId: string) => {
    setRowCollecting(instrumentId);
    try {
      await startCollect({ instrument_ids: [instrumentId], data_type: 'kline', interval: ['1d'] });
    } catch (error) {
      message.error(error instanceof Error ? error.message : t('dm_stock_collect_failed'));
    } finally {
      setRowCollecting(null);
    }
  };

  const collectMissing = async () => {
    setBulkCollecting(true);
    try {
      // 未采集清单由后端按目录差集展开，前端不自己算数量
      await startCollect({ scope: 'market', market: 'us', only_missing: true, data_type: 'kline', interval: ['1d'] });
    } catch (error) {
      message.error(error instanceof Error ? error.message : t('dm_stock_collect_failed'));
    } finally {
      setBulkCollecting(false);
    }
  };

  // 采集任务运行中：静默重查当前页覆盖率，任务终态即停
  const fetchRef = useRef(fetchInstruments);
  useEffect(() => {
    fetchRef.current = fetchInstruments;
  }, [fetchInstruments]);

  useEffect(() => {
    if (!activeTaskId) return;
    const timer = window.setInterval(async () => {
      try {
        const res = await dataApi.getTaskStatus(activeTaskId);
        const task = ((res as { data?: Task }).data ?? (res as unknown as Task)) as Task;
        if (task?.status === 'completed' || task?.status === 'failed') setActiveTaskId(null);
        await fetchRef.current();
      } catch (error) {
        console.warn('Poll us collect task failed:', error);
      }
    }, 5000);
    return () => window.clearInterval(timer);
  }, [activeTaskId]);

  // 筛选/搜索/市场变化后页码归 1（分页联动）
  useEffect(() => {
    setPage(1);
  }, [query, venue, board, status, pageSize, activeGroupId, market]);

  // 行内 ★：加入 / 移出自选组（demo 每行都有），组=当前资产类别的 data_pools
  const toggleGroupMembership = async (instrumentId: string, groupId: number) => {
    const group = groups.find((item) => item.id === groupId);
    if (!group) return;
    const isMember = group.symbolIds.includes(instrumentId);
    const next = isMember
      ? group.symbolIds.filter((id) => id !== instrumentId)
      : [...group.symbolIds, instrumentId];
    try {
      await dataApi.addDataPoolAssets(groupId, { assets: next, asset_type: 'stock' });
      message.success(t(isMember ? 'dm_msg_removed_from_group' : 'dm_msg_added_to_group'));
      await reloadGroups();
    } catch (error) {
      message.error(t(isMember ? 'dm_msg_remove_from_group_failed' : 'dm_msg_add_to_group_failed'));
      console.error('Toggle group membership failed:', error);
    }
  };

  const groupMenuItems = (instrumentId: string): MenuProps['items'] => [
    ...(groups.length === 0
      ? [{ key: 'empty', label: t('dm_group_empty_hint'), disabled: true }]
      : groups.map((group) => ({
          key: String(group.id),
          label: (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <span style={{ width: 8, height: 8, borderRadius: 4, background: group.color }} />
              <span>{group.name}</span>
              {group.symbolIds.includes(instrumentId) && (
                <CheckCircleOutlined style={{ color: 'var(--qc-success)' }} />
              )}
            </span>
          ),
          onClick: () => void toggleGroupMembership(instrumentId, group.id),
        }))),
  ];

  const resetFilters = () => {
    setSearch('');
    setQuery('');
    setVenue('all');
    setBoard('all');
    setStatus('all');
  };

  const filtersActive = query !== '' || venue !== 'all' || board !== 'all' || status !== 'all';

  // 日线状态：已采集（附最新日期）/ 采集中 / 未采集。失败明细在「数据采集」页的任务备注里
  const renderDaily = (record: InstrumentItem) => {
    const item = coverage[record.instrument_id];
    if (item?.has_data) {
      return (
        <span className="qc-chip ok qc-mono">
          {t('dm_stock_daily_collected', { date: item.last_date })}
        </span>
      );
    }
    if (activeTaskId) {
      return <span className="qc-chip info">{t('dm_stock_daily_running')}</span>;
    }
    return <span className="qc-chip quiet">{t('dm_stock_daily_missing')}</span>;
  };

  const dailyColumn: NonNullable<TableProps<InstrumentItem>['columns']>[number] = {
    title: t('dm_col_stock_daily'),
    key: 'daily',
    width: 170,
    render: (_: unknown, record) => renderDaily(record),
  };

  const collectColumn: NonNullable<TableProps<InstrumentItem>['columns']>[number] = {
    title: '',
    key: 'collect',
    width: 88,
    render: (_: unknown, record) => (
      <Button
        size="small"
        icon={<CloudDownloadOutlined />}
        loading={rowCollecting === record.instrument_id}
        disabled={Boolean(activeTaskId) && !coverage[record.instrument_id]?.has_data}
        onClick={(e) => {
          e.stopPropagation();
          void collectOne(record.instrument_id);
        }}
      >
        {t('dm_stock_collect_row')}
      </Button>
    ),
  };

  // A 股行情列（美股没有报价源，不加列也不给假值）
  const quoteColumns: NonNullable<TableProps<InstrumentItem>['columns']> = market === 'cn_a' ? [
    {
      title: t('dm_col_quote_price'),
      key: 'quote_price',
      width: 86,
      align: 'right',
      render: (_: unknown, record) => {
        const price = quotes[record.instrument_id]?.price;
        return price == null
          ? <span className="qc-cell-none">—</span>
          : <span className="qc-mono">{formatQuotePrice(price)}</span>;
      },
    },
    {
      title: t('dm_col_quote_change'),
      key: 'quote_change',
      width: 78,
      align: 'right',
      render: (_: unknown, record) => {
        const change = quotes[record.instrument_id]?.change_percent;
        return change == null
          ? <span className="qc-cell-none">—</span>
          : (
            <span className={`qc-mono ${quoteChangeClass(change)}`}>
              {formatQuoteChangePercent(change)}
            </span>
          );
      },
    },
    {
      title: t('dm_col_quote_amount'),
      key: 'quote_amount',
      width: 94,
      align: 'right',
      render: (_: unknown, record) => {
        const amount = quotes[record.instrument_id]?.amount;
        return amount == null
          ? <span className="qc-cell-none">—</span>
          : <span className="qc-mono">{formatQuoteVolume(amount)}</span>;
      },
    },
  ] : [];

  const columns: TableProps<InstrumentItem>['columns'] = [
    {
      title: t('dm_col_stock_code'),
      key: 'symbol',
      width: 132,
      render: (_: unknown, record) => (
        <div>
          <span className="qc-mono" style={{ fontWeight: 600 }}>{record.raw_symbol}</span>
          <div className="qc-cell-time">{record.name || '—'}</div>
        </div>
      ),
    },
    ...quoteColumns,
    {
      title: t('dm_col_venue'),
      dataIndex: 'venue',
      width: 80,
      render: (value: string) => <span className="qc-chip quiet qc-mono">{value}</span>,
    },
    // 美股列：日线覆盖率 + 行内采集（A 股采集需要显式日期窗，入口统一在「数据采集」页）
    ...(market === 'us' ? [dailyColumn, collectColumn] : []),
    {
      title: t('dm_col_board'),
      width: 80,
      render: (_: unknown, record) => {
        const boardValue = record.attributes?.board;
        if (!boardValue) return '—';
        const key = STOCK_BOARD_LABEL_KEY[boardValue];
        return key ? t(key) : boardValue;
      },
    },
    {
      title: t('dm_col_listed_at'),
      dataIndex: 'listed_at',
      width: 104,
      render: (value?: string | null) => <span className="qc-mono">{value || '—'}</span>,
    },
    {
      title: t('dm_col_lot_size'),
      width: 66,
      align: 'right',
      render: (_: unknown, record) => (
        <span className="qc-mono">{record.attributes?.lot_size ?? '—'}</span>
      ),
    },
    {
      title: t('dm_col_status'),
      dataIndex: 'status',
      width: 82,
      render: (value: InstrumentItem['status']) => (
        <span className={`qc-chip ${statusChipClass(value)}`}>
          {t(`dm_instrument_${value}`)}
        </span>
      ),
    },
    {
      title: '',
      key: 'star',
      width: 44,
      render: (_: unknown, record) => {
        const starred = groups.some((group) => group.symbolIds.includes(record.instrument_id));
        return (
          <Dropdown menu={{ items: groupMenuItems(record.instrument_id) }} trigger={['click']} placement="bottomRight">
            <button
              type="button"
              className="qc-mini-btn qc-icon-only"
              aria-label={t('favorite_group')}
              onClick={(e) => e.stopPropagation()}
            >
              {starred ? <StarFilled style={{ color: 'var(--qc-warn)' }} /> : <StarOutlined />}
            </button>
          </Dropdown>
        );
      },
    },
  ];

  const count = total === 0
    ? t('shown_range', { start: 0, end: 0, total: 0 })
    : t('shown_range', {
        start: (page - 1) * pageSize + 1,
        end: Math.min(page * pageSize, total),
        total,
      });

  // 标的详情面板：列表展开行与卡片展开共用同一份 JSX（两种形态看到的内容逐字相同）
  const renderDetail = (record: InstrumentItem) => (
<div className="qc-exp-panel">
              <table className="qc-kvtab">
                <tbody>
                  <tr>
                    <td className="k">instrument_id</td>
                    <td className="v qc-mono">{record.instrument_id}</td>
                  </tr>
                  <tr>
                    <td className="k">{t('dm_col_stock_name')}</td>
                    <td className="v">{record.name || '—'}</td>
                  </tr>
                  <tr>
                    <td className="k">{t('dm_col_currency')}</td>
                    <td className="v qc-mono">{record.attributes?.currency || '—'}</td>
                  </tr>
                  <tr>
                    <td className="k">{t('dm_col_delisted_at')}</td>
                    <td className="v qc-mono">{record.delisted_at || '—'}</td>
                  </tr>
                </tbody>
              </table>
            </div>
  );

  return (
    <div className="dm-split">
      <aside className="dm-split-side" aria-label={t('favorite_group')}>
        <FavoriteGroupPanel
          asset="stock"
          groups={groups}
          activeGroupId={activeGroupId}
          totalCount={candidatesTotal}
          onSelectGroup={setActiveGroupId}
          onReload={() => reloadGroups()}
          candidates={candidates}
        />
      </aside>
      <div className="dm-split-main">
      <PageToolbar
        className="mb-4"
        search={{
          value: search,
          onChange: setSearch,
          onPressEnter: (value) => setQuery(value.trim()),
          placeholder: t('dm_stock_search_ph'),
        }}
        filters={
          <>
            <Segmented
              aria-label={t('dm_market_label')}
              size="small"
              value={market}
              options={[
                { value: 'cn_a', label: t('dm_market_cn_a') },
                { value: 'us', label: t('dm_market_us') },
              ]}
              onChange={(value) => {
                setMarket(value as 'cn_a' | 'us');
                // 市场切换清空跨市场筛选：venue / 板块不互通
                setVenue('all');
                setBoard('all');
                setCoverage({});
                setQuotes({});
                setQuotesAsOf(null);
              }}
            />
            {market === 'cn_a' && (
              <>
                <span className="qc-card-sub">{t('dm_col_board')}</span>
                <div role="group" aria-label={t('dm_col_board')} style={{ display: 'contents' }}>
                  {[{ value: 'all', label: t('dm_all') }, ...STOCK_BOARDS.map(({ value, labelKey }) => ({ value, label: t(labelKey) }))].map((chip) => (
                    <button
                      key={chip.value}
                      type="button"
                      className={`qc-ichip${board === chip.value ? ' qc-ichip-on' : ''}`}
                      aria-pressed={board === chip.value}
                      onClick={() => setBoard(chip.value)}
                    >
                      {chip.label}
                    </button>
                  ))}
                </div>
              </>
            )}
            <span className="qc-card-sub">{t('dm_col_status')}</span>
            <div role="group" aria-label={t('dm_col_status')} style={{ display: 'contents' }}>
              {([
                { value: 'all', label: t('dm_all') },
                { value: 'active', label: t('dm_instrument_active') },
                { value: 'suspended', label: t('dm_instrument_suspended') },
                { value: 'delisted', label: t('dm_instrument_delisted') },
              ] as const).map((chip) => (
                <button
                  key={chip.value}
                  type="button"
                  className={`qc-ichip${status === chip.value ? ' qc-ichip-on' : ''}`}
                  aria-pressed={status === chip.value}
                  onClick={() => setStatus(chip.value)}
                >
                  {chip.label}
                </button>
              ))}
            </div>
            <Select
              aria-label={t('dm_col_venue')}
              value={venue}
              onChange={setVenue}
              style={{ width: 130 }}
              options={[
                { value: 'all', label: `${t('dm_col_venue')} · ${t('dm_all')}` },
                ...(market === 'us'
                  ? [
                      { value: 'XNYS', label: t('dm_venue_xnys') },
                      { value: 'XNAS', label: t('dm_venue_xnas') },
                    ]
                  : [
                      { value: 'XSHG', label: t('dm_venue_xshg') },
                      { value: 'XSHE', label: t('dm_venue_xshe') },
                      { value: 'BJSE', label: t('dm_venue_bjse') },
                    ]),
              ]}
            />
            {filtersActive && (
              <Button type="link" size="small" onClick={resetFilters}>
                {t('dm_reset_filters')}
              </Button>
            )}
          </>
        }
        count={count}
        actions={
          <Space size="small">
            {market === 'us' && (
              <Button
                icon={<CloudDownloadOutlined />}
                loading={bulkCollecting}
                disabled={Boolean(activeTaskId)}
                onClick={() => void collectMissing()}
              >
                {t('dm_stock_collect_missing')}
              </Button>
            )}
            <Button icon={<SyncOutlined />} onClick={() => void handleSync()} loading={syncing}>
              {t('dm_sync_instruments')}
            </Button>
            <Button icon={<ReloadOutlined />} onClick={() => void fetchInstruments()} loading={loading}>
              {t('refresh')}
            </Button>
          </Space>
        }
      />

      {viewType === 'card' ? (
        <>
          <ExpandableCardGrid<InstrumentItem>
            items={items}
            getKey={(item) => item.instrument_id}
            expandedKey={expandedKey}
            renderExpanded={renderDetail}
            renderCard={(item) => (
              <Card
                size="small"
                className={`qc-card${expandedKey === item.instrument_id ? ' qc-card-selected' : ''}`}
                onClick={() => setExpandedKey(expandedKey === item.instrument_id ? null : item.instrument_id)}
                style={{ cursor: 'pointer' }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' }}>
                  <span className="qc-mono" style={{ fontWeight: 600 }}>{item.raw_symbol}</span>
                  <span className={`qc-chip ${statusChipClass(item.status)}`}>{t(`dm_instrument_${item.status}`)}</span>
                </div>
                <div className="qc-cell-time">{item.name || '—'}</div>
                <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
                  <span className="qc-chip quiet qc-mono">{item.venue}</span>
                  {market === 'cn_a' && quotes[item.instrument_id]?.price != null && (
                    <span className="qc-chip quiet qc-mono">
                      {formatQuotePrice(quotes[item.instrument_id].price)}
                    </span>
                  )}
                  {market === 'cn_a' && quotes[item.instrument_id]?.change_percent != null && (
                    <span className={`qc-chip ${quoteChangeClass(quotes[item.instrument_id].change_percent)}`}>
                      {formatQuoteChangePercent(quotes[item.instrument_id].change_percent)}
                    </span>
                  )}
                  {market === 'us' && renderDaily(item)}
                  {item.attributes?.board && <span className="qc-chip quiet">{t(STOCK_BOARD_LABEL_KEY[item.attributes.board] ?? item.attributes.board)}</span>}
                  {item.attributes?.lot_size != null && <span className="qc-chip quiet qc-mono">{item.attributes.lot_size}</span>}
                </div>
              </Card>
            )}
          />
          <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 12 }}>
            <Pagination
              size="small"
              current={page}
              pageSize={pageSize}
              total={total}
              showSizeChanger
              pageSizeOptions={PAGE_SIZE_OPTIONS}
              showTotal={(n) => t('dm_total_n', { n })}
              onChange={(nextPage, nextSize) => {
                setPage(nextPage);
                if (nextSize !== pageSize) setPageSize(nextSize);
              }}
            />
          </div>
        </>
      ) : (
      <DataTable<InstrumentItem>
        columns={columns}
        dataSource={items}
        rowKey="instrument_id"
        loading={loading}
        remote
        // 列宽合计：数据列 846 + 展开列 47 = 893（美股再加 日线 170 + 采集 88 = 1151）
        scroll={{ x: market === 'us' ? 1151 : 893 }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          pageSizeOptions: PAGE_SIZE_OPTIONS,
          onChange: (nextPage, nextSize) => {
            setPage(nextPage);
            if (nextSize !== pageSize) setPageSize(nextSize);
          },
        }}
        emptyTitle={filtersActive ? t('dm_stock_empty_filtered') : t('dm_stock_empty_title')}
        emptyDescription={filtersActive ? undefined : t('dm_stock_empty_desc')}
        emptyAction={
          filtersActive ? (
            <Button size="small" onClick={resetFilters}>{t('dm_reset_filters')}</Button>
          ) : undefined
        }
        expandable={{ expandRowByClick: true, expandedRowRender: renderDetail }}
      />
      )}

      <div className="qc-footnote" style={{ marginTop: 10 }}>
        <span>{t(market === 'us' ? 'dm_stock_footnote_us' : 'dm_stock_footnote_cn_a')}</span>
        {market === 'cn_a' && quotesAsOf && (
          <span> · {t('dm_quote_as_of', { time: quotesAsOf })}</span>
        )}
      </div>
      </div>
    </div>
  );
}
