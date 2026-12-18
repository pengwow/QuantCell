import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { App, Button, Card, Dropdown, Pagination, Select, Space } from 'antd';
import type { MenuProps, SelectProps } from 'antd';
import { CheckCircleOutlined, ReloadOutlined, StarFilled, StarOutlined, SyncOutlined } from '@ant-design/icons';
import type { TableProps } from 'antd';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { FuturesProductOption, InstrumentItem, InstrumentQuote } from '@/api/dataApi';
import DataTable from '@/components/ui/DataTable';
import { ExpandableCardGrid } from '@/components/ui/ExpandableCardGrid';
import { useViewType } from '@/hooks/useViewType';
import { useGlobalPageSize } from '@/hooks/useGlobalPageSize';
import { PAGE_SIZE_OPTIONS } from '@/constants/pagination';
import PageToolbar from '@/components/ui/PageToolbar';
import FavoriteGroupPanel, { useFavoriteGroups } from '../FavoriteGroupPanel';
import { fetchAllInstruments } from '../dataConfig';
import { formatQuoteChangePercent, formatQuoteOpenInterest, formatQuotePrice, formatQuoteVolume, quoteChangeClass } from '../quoteFormat';

const VENUES = ['CFFEX', 'SHFE', 'DCE', 'CZCE', 'INE', 'GFEX'];

function statusChipClass(status: InstrumentItem['status']) {
  if (status === 'active') return 'ok';
  return status === 'suspended' ? 'warn' : 'quiet';
}

const num = (value?: number | null) => (value == null ? '—' : String(value));

/**
 * 期货标的目录：真实读 `/data/instruments?asset_class=futures`。
 *
 * 目录字段（合约 / 品种 / 交易所 / 乘数 / 最小变动 / 状态）之外，当前页追加期货行情快照的
 * 最新价 / 涨跌幅（较上日结算价）/ 成交量 / 持仓量；后端缓存约 60 秒，取不到显示 —，不编造。
 */
export default function FuturesSymbolsPane() {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const [items, setItems] = useState<InstrumentItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [venue, setVenue] = useState<string>('all');
  const [product, setProduct] = useState<string>('all');
  const [products, setProducts] = useState<FuturesProductOption[]>([]);
  const [status, setStatus] = useState<InstrumentItem['status'] | 'all'>('all');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useGlobalPageSize();
  const [candidates, setCandidates] = useState<string[]>([]);
  const [candidatesTotal, setCandidatesTotal] = useState(0);
  const [expandedKey, setExpandedKey] = useState<string | null>(null);
  // 当前页期货报价：instrument_id → 最新价 / 涨跌幅 / 成交量 / 持仓量
  const [quotes, setQuotes] = useState<Record<string, InstrumentQuote>>({});
  const [quotesAsOf, setQuotesAsOf] = useState<string | null>(null);
  const viewType = useViewType();
  const requestId = useRef(0);

  // 自选组按资产类别隔离（data_pools.type = futures）
  const { groups, activeGroupId, setActiveGroupId, reload: reloadGroups } = useFavoriteGroups('futures');
  const activeGroup = groups.find((group) => group.id === activeGroupId);

  const loadCandidates = useCallback(async () => {
    try {
      const data = await fetchAllInstruments({ asset_class: 'futures' });
      setCandidates(data.items.map((item) => item.instrument_id));
      setCandidatesTotal(data.total);
    } catch (error) {
      console.warn('Load futures candidates failed:', error);
    }
  }, []);

  useEffect(() => {
    void loadCandidates();
  }, [loadCandidates, groups.length]);

  // 搜索防抖：输入 250ms 后才发请求；回车/清空立即生效
  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(search.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  // 品种选项走后端目录聚合（带品种中文名），不再拉一页合约自己按 underlying 去重：
  // 目录超过 limit=1000 会静默缺品种，且上游品种代码（a/c/i/l_f…）单独看不可读。
  const loadProducts = useCallback(async () => {
    try {
      const data = await dataApi.getFuturesProducts();
      setProducts(data?.items ?? []);
    } catch (error) {
      // 品种选项只是筛选辅助：拉不到就只留「全部品种」，不影响主表
      console.warn('Load futures products failed:', error);
    }
  }, []);

  const productNames = useMemo(() => {
    const map = new Map<string, string>();
    products.forEach((item) => map.set(`${item.venue}:${item.underlying}`, item.name || item.underlying));
    return map;
  }, [products]);

  const productLabel = useCallback(
    (venue: string, code?: string | null) => {
      if (!code) return '';
      return productNames.get(`${venue}:${code}`) ?? code;
    },
    [productNames],
  );

  // 品种下拉按交易所分组，选项显示「中文名（代码）」；showSearch 同时可搜中文名和代码。
  const productOptions: NonNullable<SelectProps['options']> = useMemo(() => {
    const byVenue = new Map<string, FuturesProductOption[]>();
    products.forEach((item) => {
      const list = byVenue.get(item.venue) ?? [];
      list.push(item);
      byVenue.set(item.venue, list);
    });
    const venueOrder = [...VENUES, ...[...byVenue.keys()].filter((value) => !VENUES.includes(value))];
    return [
      { value: 'all', label: t('dm_futures_product_all') },
      ...venueOrder
        .filter((value) => byVenue.has(value))
        .map((value) => ({
          label: t(`dm_venue_${value.toLowerCase()}`),
          options: (byVenue.get(value) ?? []).map((item) => ({
            value: item.underlying,
            label: item.name && item.name !== item.underlying
              ? `${item.name}（${item.underlying}）`
              : item.underlying,
          })),
        })),
    ];
  }, [products, t]);

  // 报价只查当前页，独立于目录：失败只清空报价（列显示 —），不阻塞目录展示
  const loadQuotes = useCallback(
    async (pageItems: InstrumentItem[], requestKey: number) => {
      if (pageItems.length === 0) {
        setQuotes({});
        setQuotesAsOf(null);
        return;
      }
      try {
        const data = await dataApi.getFuturesQuotes(pageItems.map((item) => item.instrument_id));
        if (requestKey !== requestId.current) return;
        setQuotes(Object.fromEntries((data?.items ?? []).map((quote) => [quote.instrument_id, quote])));
        setQuotesAsOf(data?.as_of ?? null);
      } catch (error) {
        if (requestKey !== requestId.current) return;
        setQuotes({});
        setQuotesAsOf(null);
        console.warn('Load futures quotes failed:', error);
      }
    },
    [],
  );

  const fetchInstruments = useCallback(async () => {
    const id = ++requestId.current;
    try {
      setLoading(true);
      if (activeGroup && activeGroup.symbolIds.length === 0) {
        setItems([]);
        setTotal(0);
        setQuotes({});
        setQuotesAsOf(null);
        return;
      }
      const data = await dataApi.getInstruments({
        asset_class: 'futures',
        venue: venue === 'all' ? undefined : venue,
        product: product === 'all' ? undefined : product,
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
      void loadQuotes(pageItems, id);
    } catch (error) {
      if (id !== requestId.current) return;
      setItems([]);
      setTotal(0);
      setQuotes({});
      setQuotesAsOf(null);
      message.error(t('dm_futures_load_failed'));
      console.error('Load futures instruments failed:', error);
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [activeGroup, loadQuotes, message, page, pageSize, product, query, status, t, venue]);

  useEffect(() => {
    void fetchInstruments();
  }, [fetchInstruments]);

  useEffect(() => {
    void loadProducts();
  }, [loadProducts]);

  const [syncing, setSyncing] = useState(false);

  // 统一同步入口：六所挂牌合约拉完才返回，同步完刷新合约列表与品种选项
  const handleSync = async () => {
    setSyncing(true);
    try {
      await dataApi.syncInstruments('futures');
      message.success(t('dm_sync_done'));
      await Promise.all([fetchInstruments(), loadProducts()]);
    } catch {
      message.error(t('dm_sync_failed'));
    } finally {
      setSyncing(false);
    }
  };

  // 筛选/搜索变化后页码归 1（分页联动）
  useEffect(() => {
    setPage(1);
  }, [query, venue, product, status, pageSize, activeGroupId]);

  // 行内 ★：加入 / 移出自选组（demo 每行都有），组=当前资产类别的 data_pools
  const toggleGroupMembership = async (instrumentId: string, groupId: number) => {
    const group = groups.find((item) => item.id === groupId);
    if (!group) return;
    const isMember = group.symbolIds.includes(instrumentId);
    const next = isMember
      ? group.symbolIds.filter((id) => id !== instrumentId)
      : [...group.symbolIds, instrumentId];
    try {
      await dataApi.addDataPoolAssets(groupId, { assets: next, asset_type: 'futures' });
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
    setProduct('all');
    setStatus('all');
  };

  // 品种与交易所互斥：换所后旧品种不属于当前筛选就重置；选品种时若当前所冲突，跟到品种所在所。
  // 不让「上期所 + 大商所品种」这种组合静默筛出空表。
  const handleVenueChange = (next: string) => {
    setVenue(next);
    if (next !== 'all' && product !== 'all') {
      const chosen = products.find((item) => item.underlying === product);
      if (chosen && chosen.venue !== next) setProduct('all');
    }
  };

  const handleProductChange = (next: string) => {
    setProduct(next);
    if (next !== 'all' && venue !== 'all') {
      const chosen = products.find((item) => item.underlying === next);
      if (chosen && chosen.venue !== venue) setVenue(chosen.venue);
    }
  };

  const filtersActive = query !== '' || venue !== 'all' || product !== 'all' || status !== 'all';

  const columns: TableProps<InstrumentItem>['columns'] = [
    {
      title: t('dm_col_futures_contract'),
      key: 'symbol',
      width: 132,
      render: (_: unknown, record) => (
        <div>
          <span className="qc-mono" style={{ fontWeight: 600 }}>{record.raw_symbol}</span>
          <div className="qc-cell-time">{record.name || '—'}</div>
        </div>
      ),
    },
    {
      title: t('dm_col_product'),
      width: 136,
      render: (_: unknown, record) => {
        const code = record.attributes?.underlying;
        if (!code) return '—';
        const label = productLabel(record.venue, code);
        return (
          <div>
            <span>{label}</span>
            {label !== code && <div className="qc-cell-time qc-mono">{code}</div>}
          </div>
        );
      },
    },
    // 当前页行情快照：缺失单元格统一 —（不用 0 冒充）
    {
      title: t('dm_col_quote_price'),
      key: 'quote_price',
      width: 84,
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
      width: 76,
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
      title: t('dm_col_quote_volume'),
      key: 'quote_volume',
      width: 80,
      align: 'right',
      render: (_: unknown, record) => {
        const volume = quotes[record.instrument_id]?.volume;
        return volume == null
          ? <span className="qc-cell-none">—</span>
          : <span className="qc-mono">{formatQuoteVolume(volume)}</span>;
      },
    },
    {
      title: t('dm_col_quote_open_interest'),
      key: 'quote_open_interest',
      width: 86,
      align: 'right',
      render: (_: unknown, record) => {
        const openInterest = quotes[record.instrument_id]?.open_interest;
        return openInterest == null
          ? <span className="qc-cell-none">—</span>
          : <span className="qc-mono">{formatQuoteOpenInterest(openInterest)}</span>;
      },
    },
    {
      title: t('dm_col_venue'),
      dataIndex: 'venue',
      width: 80,
      render: (value: string) => <span className="qc-chip quiet qc-mono">{value}</span>,
    },
    {
      title: t('dm_col_multiplier'),
      width: 64,
      align: 'right',
      render: (_: unknown, record) => (
        <span className="qc-mono">{num(record.attributes?.multiplier)}</span>
      ),
    },
    {
      title: t('dm_col_tick_size'),
      width: 78,
      align: 'right',
      render: (_: unknown, record) => (
        <span className="qc-mono">{num(record.attributes?.tick_size)}</span>
      ),
    },
    {
      title: t('dm_col_status'),
      dataIndex: 'status',
      width: 76,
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

  // 合约详情面板：列表展开行与卡片展开共用同一份 JSX
  const renderDetail = (record: InstrumentItem) => (
<div className="qc-exp-panel">
              <table className="qc-kvtab">
                <tbody>
                  <tr>
                    <td className="k">instrument_id</td>
                    <td className="v qc-mono">{record.instrument_id}</td>
                  </tr>
                  <tr>
                    <td className="k">{t('dm_col_product')}</td>
                    <td className="v">
                      {record.attributes?.underlying
                        ? `${productLabel(record.venue, record.attributes.underlying)}（${record.attributes.underlying}）`
                        : '—'}
                    </td>
                  </tr>
                  <tr>
                    <td className="k">{t('dm_col_margin_rate')}</td>
                    <td className="v qc-mono">{num(record.attributes?.margin_rate)}</td>
                  </tr>
                  <tr>
                    <td className="k">{t('dm_col_expiry')}</td>
                    <td className="v qc-mono">{record.attributes?.expiry || record.delisted_at || '—'}</td>
                  </tr>
                  <tr>
                    <td className="k">{t('dm_col_is_main')}</td>
                    <td className="v">
                      {record.attributes?.is_main ? t('dm_yes') : t('dm_no')}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
  );

  return (
    <div className="dm-split">
      <aside className="dm-split-side" aria-label={t('favorite_group')}>
        <FavoriteGroupPanel
          asset="futures"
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
          placeholder: t('dm_futures_search_ph'),
        }}
        filters={
          <>
            <span className="qc-card-sub">{t('dm_col_product')}</span>
            <Select
              aria-label={t('dm_col_product')}
              value={product}
              onChange={handleProductChange}
              style={{ width: 230 }}
              showSearch
              optionFilterProp="label"
              popupMatchSelectWidth={false}
              options={productOptions}
            />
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
              onChange={handleVenueChange}
              style={{ width: 130 }}
              options={[
                { value: 'all', label: `${t('dm_col_venue')} · ${t('dm_all')}` },
                ...VENUES.map((value) => ({ value, label: t(`dm_venue_${value.toLowerCase()}`) })),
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
            <Button icon={<SyncOutlined />} onClick={() => void handleSync()} loading={syncing}>
              {t('dm_sync_instruments')}
            </Button>
            <Button
              icon={<ReloadOutlined />}
              onClick={() => {
                void fetchInstruments();
                void loadProducts();
              }}
              loading={loading}
            >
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
                  {item.attributes?.underlying && (
                    <span className="qc-chip quiet">
                      {productLabel(item.venue, item.attributes.underlying)}
                      <span className="qc-mono"> {item.attributes.underlying}</span>
                    </span>
                  )}
                  {item.attributes?.multiplier != null && <span className="qc-chip quiet qc-mono">×{item.attributes.multiplier}</span>}
                  {item.attributes?.is_main && <span className="qc-chip warn">{t('dm_col_is_main')}</span>}
                  {quotes[item.instrument_id]?.price != null && (
                    <span className="qc-chip quiet qc-mono">
                      {formatQuotePrice(quotes[item.instrument_id].price)}
                    </span>
                  )}
                  {quotes[item.instrument_id]?.change_percent != null && (
                    <span className={`qc-chip ${quoteChangeClass(quotes[item.instrument_id].change_percent)}`}>
                      {formatQuoteChangePercent(quotes[item.instrument_id].change_percent)}
                    </span>
                  )}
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
        // 列宽合计：数据列 936 + 展开列 47 = 983
        scroll={{ x: 983 }}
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
        emptyTitle={filtersActive ? t('dm_futures_empty_filtered') : t('dm_futures_empty_title')}
        emptyDescription={filtersActive ? undefined : t('dm_futures_empty_desc')}
        emptyAction={
          filtersActive ? (
            <Button size="small" onClick={resetFilters}>{t('dm_reset_filters')}</Button>
          ) : undefined
        }
        expandable={{ expandRowByClick: true, expandedRowRender: renderDetail }}
      />
      )}

      <div className="qc-footnote" style={{ marginTop: 10 }}>
        <span>{t('dm_futures_footnote')}</span>
        {quotesAsOf && <span> · {t('dm_quote_as_of', { time: quotesAsOf })}</span>}
      </div>
      </div>
    </div>
  );
}
