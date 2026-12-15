import { useCallback, useEffect, useState } from 'react';
import { App, Button, Card, DatePicker, Descriptions, Segmented, Select, Space } from 'antd';
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import dayjs, { type Dayjs } from 'dayjs';
import { useTranslation } from 'react-i18next';
import DataTable from '@/components/ui/DataTable';
import { archiveApi } from '@/api/archiveApi';
import { QcEmpty } from '@/components/ui/DataTable';
import type { ArchiveMeta, ArchiveRow } from '@/types/data';
import { useArchiveColumns } from '../archiveColumns';

const { RangePicker } = DatePicker;

type StockMarket = 'cn_a' | 'us';
const INTERVAL = '1d';
const PAGE_SIZE_OPTIONS = ['100', '200', '500', '1000'];

/**
 * 股票「历史行情浏览」页签：数据存 parquet（`stock/{venue}/klines/1d/{code}.parquet`）。
 *
 * 复用归档三个端点（symbols / meta / data + `asset_class=stock&market=...`），列模板与加密共用
 * `useArchiveColumns`；A 股与美股按 market 分段切换（美股 timestamp 用 ET 还原交易日）。
 * 这里不提供删除与「浏览回放」——删除会直接删文件，回放页也只读 parquet，摆出来就是假入口。
 */
export default function StockArchivePane() {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const [market, setMarket] = useState<StockMarket>('cn_a');
  const [symbols, setSymbols] = useState<string[]>([]);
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

  const columns = useArchiveColumns(rows);

  const loadSymbols = useCallback(async () => {
    try {
      const resp = await archiveApi.listSymbols('kline', market, INTERVAL, 'stock');
      const list = Array.isArray(resp?.symbols) ? resp.symbols : [];
      setSymbols(list);
      // 切市场后旧 symbol 不属于新市场，必须重置，否则 meta/data 会查错市场
      setSymbol(list[0] ?? '');
    } catch (error) {
      console.error('Load stock archive symbols failed:', error);
      message.error(t('dm_msg_fetch_symbols_list_failed'));
    }
  }, [market, message, t]);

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
          archiveApi.getMeta('kline', market, targetSymbol, INTERVAL, 'stock'),
          archiveApi.queryData(
            'kline',
            market,
            targetSymbol,
            start,
            end,
            targetPageSize,
            (targetPage - 1) * targetPageSize,
            INTERVAL,
            'stock',
          ),
        ]);
        setMeta(metaResp.meta ?? null);
        setRows(Array.isArray(dataResp?.rows) ? dataResp.rows : []);
        setTotal(Number(dataResp?.total ?? 0));
        setTruncated(Boolean(dataResp?.truncated));
        setQueried(true);
      } catch (error) {
        console.error('Query stock archive failed:', error);
        message.error(t('dm_msg_query_archive_failed'));
      } finally {
        setLoading(false);
      }
    },
    [market, message, t],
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
      <Card
        className="qc-card"
        title={t('dm_archive_search_title')}
        extra={<span className="qc-card-sub qc-mono">{t('dm_stock_archive_scope')}</span>}
      >
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0 12px', alignItems: 'flex-end' }}>
          <div>
            <div className="qc-card-sub" style={{ marginBottom: 4 }}>{t('dm_market_label')}</div>
            <Segmented
              value={market}
              options={[
                { value: 'cn_a', label: t('dm_market_cn_a') },
                { value: 'us', label: t('dm_market_us') },
              ]}
              onChange={(value) => setMarket(value as StockMarket)}
            />
          </div>
          <div style={{ width: 220 }}>
            <div className="qc-card-sub" style={{ marginBottom: 4 }}>{t('dm_sector_symbol')}</div>
            <Select
              className="w-full"
              showSearch
              value={symbol || undefined}
              placeholder={t('dm_pick_hint')}
              onChange={(value) => handleSelectSymbol(String(value))}
              options={symbols.map((item) => ({ value: item, label: item }))}
              filterOption={(input, option) =>
                String(option?.label ?? '').toLowerCase().includes(input.toLowerCase())
              }
              notFoundContent={t('dm_stock_archive_no_symbols')}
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
          <span>{t('dm_stock_archive_footnote')}</span>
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
                <span className="qc-chip info">{t('dm_stock_archive_scope')}</span>
                <span className="qc-cell-id">{symbol}</span>
              </>
            ) : null}
          </Space>
        }
      >
        {!symbol ? (
          <QcEmpty title={t('dm_pick_browse_hint')} description={t('dm_browse_steps')} />
        ) : !meta ? (
          <QcEmpty
            title={t('dm_archive_empty_title')}
            description={t('dm_stock_archive_empty')}
          />
        ) : (
          <Space orientation="vertical" className="w-full">
            <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }} bordered={false} className="rounded-qc-sm bg-foreground/2 px-3 py-2">
              <Descriptions.Item label={t('dm_meta_start')}><span className="qc-mono">{meta.earliest_date}</span></Descriptions.Item>
              <Descriptions.Item label={t('dm_meta_end')}><span className="qc-mono">{meta.latest_date}</span></Descriptions.Item>
              <Descriptions.Item label={t('dm_meta_rows')}><span className="qc-mono">{meta.total_rows.toLocaleString()}</span></Descriptions.Item>
              <Descriptions.Item label={t('dm_meta_files')}><span className="qc-mono">{meta.file_count}</span></Descriptions.Item>
              <Descriptions.Item label={t('dm_meta_source')}><span className="qc-mono">{t('dm_stock_archive_source_value')}</span></Descriptions.Item>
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
          emptyTitle={queried ? t('dm_archive_no_rows') : t('dm_pick_browse_hint')}
          emptyDescription={queried ? t('dm_archive_no_rows_desc') : t('dm_browse_steps')}
        />
      </Card>
    </>
  );
}
