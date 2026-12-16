import { useCallback, useEffect, useMemo, useState } from 'react';
import { Alert, App, Button, Card, DatePicker, Descriptions, Segmented, Select, Space } from 'antd';
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import dayjs, { type Dayjs } from 'dayjs';
import { useTranslation } from 'react-i18next';
import DataTable from '@/components/ui/DataTable';
import { archiveApi } from '@/api/archiveApi';
import { QcEmpty } from '@/components/ui/DataTable';
import type { ArchiveMeta, ArchiveRow } from '@/types/data';
import type { FuturesMainSeriesItem } from '@/api/dataApi';
import { useArchiveColumns } from '../archiveColumns';
import { ASSET_CLASS_BY_KEY } from '../assetCatalog';
import FuturesMainSeriesView from './FuturesMainSeriesView';

const { RangePicker } = DatePicker;

const INTERVAL = '1d';
/** 期货归档根只有一份，market 只是路由必填参数（后端按 asset_class 分派） */
const MARKET = 'futures';
const PAGE_SIZE_OPTIONS = ['100', '200', '500', '1000'];

/**
 * 期货「历史行情浏览」页签：数据存 parquet（`futures/{venue}/klines/1d/{contract}.parquet`）。
 *
 * 复用归档三个端点（symbols / meta / data + `asset_class=futures&market=futures`），
 * 明细列由后端行字段动态生成，期货行额外带 settle / pre_settle / open_interest / turnover。
 * 不提供删除与回放入口：摆出来就是假入口。
 */
export default function FuturesArchivePane() {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const [symbols, setSymbols] = useState<string[]>([]);
  const [mainSeries, setMainSeries] = useState<FuturesMainSeriesItem[]>([]);
  const [mode, setMode] = useState<'contract' | 'main'>('contract');
  const [venue, setVenue] = useState<string>('all');
  const [symbol, setSymbol] = useState<string>('');
  const [range, setRange] = useState<[Dayjs, Dayjs]>(() => [dayjs().subtract(90, 'day'), dayjs()]);
  const [meta, setMeta] = useState<ArchiveMeta | null>(null);
  const [rows, setRows] = useState<ArchiveRow[]>([]);
  const [total, setTotal] = useState(0);
  const [truncated, setTruncated] = useState(false);
  const [loading, setLoading] = useState(false);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(200);
  const [queried, setQueried] = useState(false);
  // 能力未放行：接口返回 supported=false，空集不等于「没数据」
  const [unsupported, setUnsupported] = useState(false);

  const venues = ASSET_CLASS_BY_KEY.futures.venues;

  // 六所过滤只按完整 ID 后缀比对；symbols 只含具体合约，主力单独走 main_series
  const visibleSymbols = useMemo(
    () => (venue === 'all' ? symbols : symbols.filter((id) => id.toUpperCase().endsWith(`.${venue}`))),
    [symbols, venue],
  );
  const visibleMainSeries = useMemo(
    () => (venue === 'all' ? mainSeries : mainSeries.filter((item) => item.venue === venue)),
    [mainSeries, venue],
  );

  const pickVenue = (next: string) => {
    setVenue(next);
    const pool = next === 'all'
      ? symbols
      : symbols.filter((id) => id.toUpperCase().endsWith(`.${next}`));
    setSymbol(pool[0] ?? '');
    setPage(1);
    setQueried(false);
    setMeta(null);
    setRows([]);
    setTotal(0);
    setTruncated(false);
  };

  // archive/data 的 turnover 单位是万元（/data/klines 的 turnover 是 CNY），列头必须带单位
  const columns = useArchiveColumns(rows).map((column) =>
    column.key === 'turnover'
      ? { ...column, title: t('dm_futures_archive_turnover_unit') }
      : column,
  );

  const loadSymbols = useCallback(async () => {
    try {
      const resp = await archiveApi.listSymbols('kline', MARKET, INTERVAL, 'futures');
      const list = Array.isArray(resp?.symbols) ? resp.symbols : [];
      const pool = venue === 'all'
        ? list
        : list.filter((id) => id.toUpperCase().endsWith(`.${venue}`));
      setSymbols(list);
      setMainSeries(Array.isArray(resp?.main_series) ? resp.main_series : []);
      setSymbol(pool[0] ?? '');
      setUnsupported(resp?.supported === false);
    } catch (error) {
      console.error('Load futures archive symbols failed:', error);
      message.error(t('dm_msg_fetch_symbols_list_failed'));
    }
  }, [message, t, venue]);

  useEffect(() => {
    void loadSymbols();
  }, [loadSymbols]);

  const runQuery = useCallback(
    async (targetSymbol: string, targetRange: [Dayjs, Dayjs], targetPage: number, targetPageSize: number) => {
      if (!targetSymbol) return;
      setLoading(true);
      try {
        const [start, end] = [targetRange[0].valueOf(), targetRange[1].valueOf()];
        const [metaResp, dataResp] = await Promise.all([
          archiveApi.getMeta('kline', MARKET, targetSymbol, INTERVAL, 'futures'),
          archiveApi.queryData(
            'kline',
            MARKET,
            targetSymbol,
            start,
            end,
            targetPageSize,
            (targetPage - 1) * targetPageSize,
            INTERVAL,
            'futures',
          ),
        ]);
        const notSupported = metaResp?.supported === false || dataResp?.supported === false;
        setUnsupported(notSupported);
        setMeta(notSupported ? null : metaResp.meta ?? null);
        setRows(notSupported || !Array.isArray(dataResp?.rows) ? [] : dataResp.rows);
        setTotal(notSupported ? 0 : Number(dataResp?.total ?? 0));
        setTruncated(notSupported ? false : Boolean(dataResp?.truncated));
        setQueried(true);
      } catch (error) {
        console.error('Query futures archive failed:', error);
        message.error(t('dm_msg_query_archive_failed'));
      } finally {
        setLoading(false);
      }
    },
    [message, t],
  );

  const handleSelectSymbol = (value: string) => {
    setSymbol(value);
    setPage(1);
    setQueried(false);
    setMeta(null);
    setRows([]);
    setTotal(0);
    setTruncated(false);
  };

  const doQuery = () => {
    setPage(1);
    void runQuery(symbol, range, 1, pageSize);
  };

  const rowKey = (row: ArchiveRow) => `${row.timestamp}-${row.close}`;

  return (
    <>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'center', marginBottom: 12 }}>
        <Segmented
          value={mode}
          onChange={(value) => setMode(value as 'contract' | 'main')}
          options={[
            { value: 'contract', label: t('dm_futures_mode_contract') },
            { value: 'main', label: t('dm_futures_mode_main') },
          ]}
        />
        <div
          role="group"
          aria-label={t('dm_col_venue')}
          style={{ display: 'inline-flex', flexWrap: 'wrap', gap: 4, alignItems: 'center' }}
        >
          <span className="qc-card-sub">{t('dm_col_venue')}</span>
          {[{ value: 'all', label: t('dm_all') }, ...venues.map((value) => ({ value, label: t(`dm_venue_${value.toLowerCase()}`) }))]
            .map((chip) => (
              <button
                key={chip.value}
                type="button"
                className={`qc-ichip${venue === chip.value ? ' qc-ichip-on' : ''}`}
                aria-pressed={venue === chip.value}
                onClick={() => pickVenue(chip.value)}
              >
                {chip.label}
              </button>
            ))}
        </div>
      </div>

      {mode === 'main' ? (
        <FuturesMainSeriesView key={venue} items={visibleMainSeries} />
      ) : (
        <>
      <Card
        className="qc-card"
        title={t('dm_archive_search_title')}
        extra={<span className="qc-card-sub qc-mono">{t('dm_futures_archive_scope')}</span>}
      >
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0 12px', alignItems: 'flex-end' }}>
          <div style={{ width: 220 }}>
            <div className="qc-card-sub" style={{ marginBottom: 4 }}>{t('dm_sector_symbol')}</div>
            <Select
              className="w-full"
              showSearch
              value={symbol || undefined}
              placeholder={t('dm_pick_hint')}
              onChange={(value) => handleSelectSymbol(String(value))}
              options={visibleSymbols.map((item) => ({ value: item, label: item }))}
              filterOption={(input, option) =>
                String(option?.label ?? '').toLowerCase().includes(input.toLowerCase())
              }
              notFoundContent={t('dm_futures_archive_no_symbols')}
            />
          </div>
          <div style={{ width: 130 }}>
            <div className="qc-card-sub" style={{ marginBottom: 4 }}>{t('dm_col_interval')}</div>
            <span className="qc-chip quiet qc-mono">{t('dm_stock_quality_interval')}</span>
          </div>
          <div>
            <div className="qc-card-sub" style={{ marginBottom: 4 }}>{t('dm_form_date_range')}</div>
            <RangePicker
              value={range}
              allowClear={false}
              onChange={(values) => {
                if (values?.[0] && values?.[1]) setRange([values[0], values[1]]);
              }}
            />
          </div>
          <Button
            type="primary"
            icon={<SearchOutlined />}
            loading={loading}
            disabled={!symbol}
            onClick={doQuery}
          >
            {t('dm_query')}
          </Button>
          <Button icon={<ReloadOutlined />} onClick={() => void loadSymbols()} />
        </div>
        <div className="qc-footnote">
          <span>{t('dm_futures_archive_footnote')}</span>
        </div>
      </Card>

      <Card
        className="qc-card"
        style={{ marginTop: 12 }}
        title={
          <Space wrap size={6}>
            <span>{t('dm_archive_summary')}</span>
            {symbol ? (
              <>
                <span className="qc-chip info">{t('dm_futures_archive_scope')}</span>
                <span className="qc-cell-id">{symbol}</span>
              </>
            ) : null}
          </Space>
        }
      >
        {unsupported ? (
          <Alert
            type="warning"
            showIcon
            title={t('dm_futures_archive_unsupported')}
            description={t('dm_futures_archive_unsupported_desc')}
          />
        ) : !symbol ? (
          <QcEmpty title={t('dm_pick_browse_hint')} description={t('dm_browse_steps')} />
        ) : !meta ? (
          <QcEmpty title={t('dm_archive_empty_title')} description={t('dm_futures_archive_empty')} />
        ) : (
          <Space orientation="vertical" className="w-full">
            <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }} bordered={false} className="rounded-qc-sm bg-foreground/2 px-3 py-2">
              <Descriptions.Item label={t('dm_meta_start')}><span className="qc-mono">{meta.earliest_date}</span></Descriptions.Item>
              <Descriptions.Item label={t('dm_meta_end')}><span className="qc-mono">{meta.latest_date}</span></Descriptions.Item>
              <Descriptions.Item label={t('dm_meta_rows')}><span className="qc-mono">{meta.total_rows.toLocaleString()}</span></Descriptions.Item>
              <Descriptions.Item label={t('dm_meta_files')}><span className="qc-mono">{meta.file_count}</span></Descriptions.Item>
              <Descriptions.Item label={t('dm_meta_source')}><span className="qc-mono">{t('dm_futures_archive_source_value')}</span></Descriptions.Item>
              <Descriptions.Item label={t('dm_meta_queried')}><span className="qc-mono">{total.toLocaleString()}</span></Descriptions.Item>
            </Descriptions>
          </Space>
        )}
      </Card>

      <Card
        className="qc-card"
        style={{ marginTop: 12 }}
        title={t('dm_archive_rows_title')}
        extra={
          <span className="qc-card-sub qc-mono">
            {queried ? t('dm_total_rows_n', { n: total.toLocaleString() }) : ''}
            {truncated ? t('dm_truncated') : ''}
          </span>
        }
      >
        <DataTable<ArchiveRow>
          dataSource={rows}
          rowKey={rowKey}
          columns={columns}
          loading={loading}
          scroll={{ x: 'max-content', y: 480 }}
          remote={true}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            pageSizeOptions: PAGE_SIZE_OPTIONS,
            onChange: (pg, sz) => {
              setPage(pg);
              setPageSize(sz);
              void runQuery(symbol, range, pg, sz);
            },
          }}
          emptyTitle={
            unsupported
              ? t('dm_futures_archive_unsupported')
              : queried
                ? t('dm_archive_no_rows')
                : t('dm_pick_browse_hint')
          }
          emptyDescription={
            unsupported
              ? t('dm_futures_archive_unsupported_desc')
              : queried
                ? t('dm_archive_no_rows_desc')
                : t('dm_browse_steps')
          }
        />
      </Card>
        </>
      )}
    </>
  );
}
