import { useCallback, useEffect, useRef, useState } from 'react';
import { App, Button, Select } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import type { TableProps } from 'antd';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { InstrumentItem } from '@/api/dataApi';
import DataTable from '@/components/ui/DataTable';
import PageToolbar from '@/components/ui/PageToolbar';
import { STOCK_BOARD_LABEL_KEY, STOCK_BOARDS } from '@/constants/instruments';

const PAGE_SIZE_OPTIONS = ['20', '50', '100'];

function statusChipClass(status: InstrumentItem['status']) {
  if (status === 'active') return 'ok';
  return status === 'suspended' ? 'warn' : 'quiet';
}

/**
 * 股票标的目录：真实读 `/data/instruments?asset_class=stock`。
 *
 * 只展示目录里已有的字段（代码 / 名称 / 交易所 / 板块 / 上市日 / 状态），
 * 不编造行情价、成交额、累计 bar —— 这些要等股票 K 线采集接入。
 */
export default function StockSymbolsPane() {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const [items, setItems] = useState<InstrumentItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [venue, setVenue] = useState<string>('all');
  const [board, setBoard] = useState<string>('all');
  const [status, setStatus] = useState<InstrumentItem['status'] | 'all'>('all');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const requestId = useRef(0);

  // 搜索防抖：输入 250ms 后才发请求；回车/清空立即生效
  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(search.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [search]);

  const fetchInstruments = useCallback(async () => {
    const id = ++requestId.current;
    try {
      setLoading(true);
      const data = await dataApi.getInstruments({
        asset_class: 'stock',
        venue: venue === 'all' ? undefined : venue,
        board: board === 'all' ? undefined : board,
        status: status === 'all' ? undefined : status,
        q: query || undefined,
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
      message.error(t('dm_stock_load_failed'));
      console.error('Load stock instruments failed:', error);
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [board, message, page, pageSize, query, status, t, venue]);

  useEffect(() => {
    void fetchInstruments();
  }, [fetchInstruments]);

  // 筛选/搜索变化后页码归 1（分页联动）
  useEffect(() => {
    setPage(1);
  }, [query, venue, board, status, pageSize]);

  const resetFilters = () => {
    setSearch('');
    setQuery('');
    setVenue('all');
    setBoard('all');
    setStatus('all');
  };

  const filtersActive = query !== '' || venue !== 'all' || board !== 'all' || status !== 'all';

  const columns: TableProps<InstrumentItem>['columns'] = [
    {
      title: t('dm_col_stock_code'),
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
      title: t('dm_col_venue'),
      dataIndex: 'venue',
      width: 100,
      render: (value: string) => <span className="qc-chip quiet qc-mono">{value}</span>,
    },
    {
      title: t('dm_col_board'),
      width: 100,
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
      width: 120,
      render: (value?: string | null) => <span className="qc-mono">{value || '—'}</span>,
    },
    {
      title: t('dm_col_lot_size'),
      width: 100,
      align: 'right',
      render: (_: unknown, record) => (
        <span className="qc-mono">{record.attributes?.lot_size ?? '—'}</span>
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
  ];

  const count = total === 0
    ? t('shown_range', { start: 0, end: 0, total: 0 })
    : t('shown_range', {
        start: (page - 1) * pageSize + 1,
        end: Math.min(page * pageSize, total),
        total,
      });

  return (
    <>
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
            <span className="qc-card-sub">{t('dm_col_board')}</span>
            <Select
              aria-label={t('dm_col_board')}
              value={board}
              onChange={setBoard}
              style={{ width: 120 }}
              options={[
                { value: 'all', label: t('dm_all') },
                ...STOCK_BOARDS.map(({ value, labelKey }) => ({ value, label: t(labelKey) })),
              ]}
            />
            <Select
              aria-label={t('dm_col_venue')}
              value={venue}
              onChange={setVenue}
              style={{ width: 120 }}
              options={[
                { value: 'all', label: `${t('dm_col_venue')} · ${t('dm_all')}` },
                { value: 'XSHG', label: t('dm_venue_xshg') },
                { value: 'XSHE', label: t('dm_venue_xshe') },
                { value: 'BJSE', label: t('dm_venue_bjse') },
              ]}
            />
            <Select
              aria-label={t('dm_col_status')}
              value={status}
              onChange={(value) => setStatus(value)}
              style={{ width: 120 }}
              options={[
                { value: 'all', label: t('dm_all') },
                { value: 'active', label: t('dm_instrument_active') },
                { value: 'suspended', label: t('dm_instrument_suspended') },
                { value: 'delisted', label: t('dm_instrument_delisted') },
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
          <Button icon={<ReloadOutlined />} onClick={() => void fetchInstruments()} loading={loading}>
            {t('refresh')}
          </Button>
        }
      />

      <DataTable<InstrumentItem>
        columns={columns}
        dataSource={items}
        rowKey="instrument_id"
        loading={loading}
        remote
        scroll={{ x: 720 }}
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
        expandable={{
          expandRowByClick: true,
          expandedRowRender: (record) => (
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
          ),
        }}
      />

      <div className="qc-footnote" style={{ marginTop: 10 }}>
        <span>{t('dm_stock_footnote')}</span>
      </div>
    </>
  );
}
