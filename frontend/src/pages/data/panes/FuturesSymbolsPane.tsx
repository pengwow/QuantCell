import { useCallback, useEffect, useRef, useState } from 'react';
import { App, Button, Card, Dropdown, Pagination, Select, Space } from 'antd';
import type { MenuProps } from 'antd';
import { CheckCircleOutlined, ReloadOutlined, StarFilled, StarOutlined, SyncOutlined } from '@ant-design/icons';
import type { TableProps } from 'antd';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { InstrumentItem } from '@/api/dataApi';
import DataTable from '@/components/ui/DataTable';
import { ExpandableCardGrid } from '@/components/ui/ExpandableCardGrid';
import { useViewType } from '@/hooks/useViewType';
import { useGlobalPageSize } from '@/hooks/useGlobalPageSize';
import { PAGE_SIZE_OPTIONS } from '@/constants/pagination';
import PageToolbar from '@/components/ui/PageToolbar';
import FavoriteGroupPanel, { useFavoriteGroups } from '../FavoriteGroupPanel';

const VENUES = ['CFFEX', 'SHFE', 'DCE', 'CZCE', 'INE', 'GFEX'];

function statusChipClass(status: InstrumentItem['status']) {
  if (status === 'active') return 'ok';
  return status === 'suspended' ? 'warn' : 'quiet';
}

const num = (value?: number | null) => (value == null ? '—' : String(value));

/**
 * 期货标的目录：真实读 `/data/instruments?asset_class=futures`。
 *
 * 只展示目录里已有的字段（合约 / 品种 / 交易所 / 乘数 / 最小变动 / 状态），
 * 不编造行情价、持仓量、成交量 —— 这些要等期货 K 线采集接入。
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
  const [products, setProducts] = useState<string[]>([]);
  const [status, setStatus] = useState<InstrumentItem['status'] | 'all'>('all');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useGlobalPageSize();
  const [candidates, setCandidates] = useState<string[]>([]);
  const [expandedKey, setExpandedKey] = useState<string | null>(null);
  const viewType = useViewType();
  const requestId = useRef(0);

  // 自选组按资产类别隔离（data_pools.type = futures）
  const { groups, activeGroupId, setActiveGroupId, reload: reloadGroups } = useFavoriteGroups('futures');
  const activeGroup = groups.find((group) => group.id === activeGroupId);

  const loadCandidates = useCallback(async () => {
    try {
      const data = await dataApi.getInstruments({ asset_class: 'futures', limit: 1000 });
      setCandidates((data?.items ?? []).map((item) => item.instrument_id));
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

  // 品种下拉的选项取自目录本身（underlying 去重），不维护第二份品种表。
  // ponytail: 一次拉 1000 条去重，ceiling = 合约数 > 1000 时品种列表可能缺项；
  // 真到那天再让 /data/instruments 返 distinct underlying（本页换一行即可）。
  const loadProducts = useCallback(async () => {
    try {
      const data = await dataApi.getInstruments({ asset_class: 'futures', limit: 1000 });
      const seen = new Set<string>();
      (data?.items ?? []).forEach((item) => {
        const value = item.attributes?.underlying;
        if (typeof value === 'string' && value) seen.add(value);
      });
      setProducts([...seen].sort());
    } catch (error) {
      // 品种选项只是筛选辅助：拉不到就只留「全部品种」，不影响主表
      console.warn('Load futures products failed:', error);
    }
  }, []);

  const fetchInstruments = useCallback(async () => {
    const id = ++requestId.current;
    try {
      setLoading(true);
      if (activeGroup && activeGroup.symbolIds.length === 0) {
        setItems([]);
        setTotal(0);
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
      setItems(data?.items ?? []);
      setTotal(data?.total ?? 0);
    } catch (error) {
      if (id !== requestId.current) return;
      setItems([]);
      setTotal(0);
      message.error(t('dm_futures_load_failed'));
      console.error('Load futures instruments failed:', error);
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [activeGroup, message, page, pageSize, product, query, status, t, venue]);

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

  const filtersActive = query !== '' || venue !== 'all' || product !== 'all' || status !== 'all';

  const columns: TableProps<InstrumentItem>['columns'] = [
    {
      title: t('dm_col_futures_contract'),
      key: 'symbol',
      width: 200,
      render: (_: unknown, record) => (
        <div>
          <span className="qc-mono" style={{ fontWeight: 600 }}>{record.raw_symbol}</span>
          <div className="qc-cell-time">{record.name || '—'}</div>
        </div>
      ),
    },
    {
      title: t('dm_col_product'),
      width: 100,
      render: (_: unknown, record) => (
        <span className="qc-mono">{record.attributes?.underlying || '—'}</span>
      ),
    },
    {
      title: t('dm_col_venue'),
      dataIndex: 'venue',
      width: 100,
      render: (value: string) => <span className="qc-chip quiet qc-mono">{value}</span>,
    },
    {
      title: t('dm_col_multiplier'),
      width: 90,
      align: 'right',
      render: (_: unknown, record) => (
        <span className="qc-mono">{num(record.attributes?.multiplier)}</span>
      ),
    },
    {
      title: t('dm_col_tick_size'),
      width: 100,
      align: 'right',
      render: (_: unknown, record) => (
        <span className="qc-mono">{num(record.attributes?.tick_size)}</span>
      ),
    },
    {
      title: t('dm_col_status'),
      dataIndex: 'status',
      width: 100,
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
                    <td className="v qc-mono">{record.attributes?.underlying || '—'}</td>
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
          totalCount={candidates.length}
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
            <div role="group" aria-label={t('dm_col_product')} style={{ display: 'contents' }}>
              {[{ value: 'all', label: t('dm_all') }, ...products.map((value) => ({ value, label: value }))].map((chip) => (
                <button
                  key={chip.value}
                  type="button"
                  className={`qc-ichip${product === chip.value ? ' qc-ichip-on' : ''}`}
                  aria-pressed={product === chip.value}
                  onClick={() => setProduct(chip.value)}
                >
                  {chip.label}
                </button>
              ))}
            </div>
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
                  {item.attributes?.underlying && <span className="qc-chip quiet qc-mono">{item.attributes.underlying}</span>}
                  {item.attributes?.multiplier != null && <span className="qc-chip quiet qc-mono">×{item.attributes.multiplier}</span>}
                  {item.attributes?.is_main && <span className="qc-chip warn">{t('dm_col_is_main')}</span>}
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
        scroll={{ x: 690 }}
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
      </div>
      </div>
    </div>
  );
}
