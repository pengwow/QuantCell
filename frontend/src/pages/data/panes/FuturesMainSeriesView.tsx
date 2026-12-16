import { useCallback, useMemo, useState } from 'react';
import { Alert, Button, Card, DatePicker, Descriptions, Empty, Space, Table } from 'antd';
import type { TableProps } from 'antd';
import { SearchOutlined } from '@ant-design/icons';
import dayjs, { type Dayjs } from 'dayjs';
import { useTranslation } from 'react-i18next';
import EChart from '@/components/EChart';
import { QcEmpty } from '@/components/ui/DataTable';
import { dataApi } from '@/api/dataApi';
import type { FuturesMainSeriesData, FuturesMainSeriesItem, FuturesMainSeriesRow } from '@/api/dataApi';

const { RangePicker } = DatePicker;
const DATE_FMT = 'YYYY-MM-DD';

const dayOf = (row: FuturesMainSeriesRow) =>
  row.trading_date || dayjs(row.timestamp).format(DATE_FMT);

/**
 * 商品期货主力连续（`GET /data/futures/main?venue=&product=`）。
 *
 * - 品种级序列：行内 `contract` 是当日实际合约，`roll_flag=1` 标记换月日；
 * - **仅浏览 / 研究，不可回测**：主力 ID（`rb.SHFE`）不进回测标的下拉，也不混进
 *   归档 `symbols`（后端单独放 `main_series`）；
 * - 只读已生成序列：没有文件时给空态，不现算、不伪造。
 */
export default function FuturesMainSeriesView({ items }: { items: FuturesMainSeriesItem[] }) {
  const { t } = useTranslation();
  const [selected, setSelected] = useState<string>(items[0]?.main_id ?? '');
  const [range, setRange] = useState<[Dayjs, Dayjs]>(() => [dayjs().subtract(90, 'day'), dayjs()]);
  const [data, setData] = useState<FuturesMainSeriesData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const item = items.find((entry) => entry.main_id === (selected || items[0]?.main_id)) ?? null;
  const activeId = item?.main_id ?? '';

  const query = useCallback(async () => {
    if (!item) return;
    setLoading(true);
    setError(null);
    try {
      const response = await dataApi.getFuturesMainSeries({
        venue: item.venue,
        product: item.product,
        start: range[0].format(DATE_FMT),
        end: range[1].format(DATE_FMT),
      });
      setData(response ?? null);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('dm_futures_main_failed'));
    } finally {
      setLoading(false);
    }
  }, [item, range, t]);

  const rows = useMemo(() => data?.rows ?? [], [data]);
  const dates = useMemo(() => rows.map(dayOf), [rows]);

  const chartOption = useMemo(
    () => ({
      tooltip: { trigger: 'axis' },
      legend: { data: [t('dm_main_close'), t('dm_main_roll')] },
      grid: { left: 56, right: 24, top: 32, bottom: 52 },
      dataZoom: [{ type: 'inside' }, { type: 'slider', height: 16 }],
      xAxis: { type: 'category', data: dates, axisLabel: { hideOverlap: true } },
      yAxis: { type: 'value', scale: true },
      series: [
        {
          name: t('dm_main_close'),
          type: 'line',
          showSymbol: false,
          data: rows.map((row) => row.close),
        },
        {
          // 换月日单独一条点线：只保留 roll_flag=1 的点，其余为 null
          name: t('dm_main_roll'),
          type: 'line',
          showSymbol: true,
          symbolSize: 8,
          lineStyle: { width: 0 },
          data: rows.map((row) => (row.roll_flag === 1 ? row.close : null)),
        },
      ],
    }),
    [dates, rows, t],
  );

  const columns: TableProps<FuturesMainSeriesRow>['columns'] = [
    {
      title: t('dm_main_date'),
      key: 'date',
      width: 120,
      render: (_, row) => <span className="qc-mono">{dayOf(row)}</span>,
    },
    {
      title: t('dm_main_close'),
      key: 'close',
      width: 110,
      align: 'right',
      render: (_, row) => <span className="qc-mono">{row.close.toFixed(2)}</span>,
    },
    {
      title: t('dm_main_contract'),
      key: 'contract',
      width: 160,
      render: (_, row) => <span className="qc-mono">{row.contract || '—'}</span>,
    },
    {
      title: t('dm_main_roll'),
      key: 'roll',
      width: 90,
      render: (_, row) =>
        row.roll_flag === 1
          ? <span className="qc-chip warn">{t('dm_main_roll_yes')}</span>
          : <span className="qc-cell-none">—</span>,
    },
    {
      title: t('dm_main_volume'),
      key: 'volume',
      width: 130,
      align: 'right',
      render: (_, row) => <span className="qc-mono">{row.volume?.toLocaleString() ?? '—'}</span>,
    },
    {
      title: t('dm_main_open_interest'),
      key: 'open_interest',
      width: 140,
      align: 'right',
      render: (_, row) => (
        <span className="qc-mono">{row.open_interest == null ? '—' : row.open_interest.toLocaleString()}</span>
      ),
    },
    {
      title: t('dm_main_settle'),
      key: 'settle',
      width: 110,
      align: 'right',
      render: (_, row) => <span className="qc-mono">{row.settle == null ? '—' : row.settle.toFixed(2)}</span>,
    },
  ];

  return (
    <Space orientation="vertical" className="w-full" size={12}>
      <Card
        className="qc-card"
        title={t('dm_futures_main_title')}
        extra={<span className="qc-card-sub qc-mono">{t('dm_futures_main_scope')}</span>}
      >
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          title={t('dm_futures_main_note')}
          description={t('dm_futures_main_note_desc')}
        />

        {items.length === 0 ? (
          <QcEmpty title={t('dm_futures_main_empty')} description={t('dm_futures_main_empty_desc')} />
        ) : (
          <>
            <div
              role="group"
              aria-label={t('dm_futures_main_products')}
              style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', marginBottom: 12 }}
            >
              <span className="qc-card-sub">{t('dm_futures_main_products')} · {items.length}</span>
              {items.map((entry) => (
                <button
                  key={entry.main_id}
                  type="button"
                  className={`qc-ichip${activeId === entry.main_id ? ' qc-ichip-on' : ''}`}
                  aria-pressed={activeId === entry.main_id}
                  onClick={() => {
                    setSelected(entry.main_id);
                    setData(null);
                    setError(null);
                  }}
                >
                  {entry.main_id}
                </button>
              ))}
            </div>
            <Space size={8} wrap>
              <RangePicker
                value={range}
                allowClear={false}
                onChange={(values) => {
                  if (values?.[0] && values?.[1]) setRange([values[0], values[1]]);
                }}
              />
              <Button
                type="primary"
                icon={<SearchOutlined />}
                loading={loading}
                disabled={!item}
                onClick={() => void query()}
              >
                {t('dm_query')}
              </Button>
            </Space>
          </>
        )}

        {error && (
          <Alert type="warning" showIcon style={{ marginTop: 12 }} title={t('dm_futures_main_failed')} description={error} />
        )}
      </Card>

      {items.length > 0 && !data && !loading && !error && (
        <Card className="qc-card">
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('dm_futures_main_pick')} />
        </Card>
      )}

      {data && (
        <>
          <Card className="qc-card" title={t('dm_futures_main_chart_title')}>
            {rows.length === 0 ? (
              <QcEmpty title={t('dm_futures_main_series_empty')} />
            ) : (
              <EChart option={chartOption} style={{ height: 320 }} notMerge />
            )}
          </Card>

          <Card
            className="qc-card"
            title={t('dm_futures_main_table_title')}
            extra={<span className="qc-card-sub qc-mono">{t('dm_total_rows_n', { n: rows.length.toLocaleString() })}</span>}
          >
            <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }} style={{ marginBottom: 12 }}>
              <Descriptions.Item label={t('dm_futures_main_rows')}>
                <span className="qc-mono">{data.total.toLocaleString()}</span>
              </Descriptions.Item>
              <Descriptions.Item label={t('dm_futures_main_roll_count')}>
                <span className="qc-mono">{data.roll_count}</span>
              </Descriptions.Item>
              <Descriptions.Item label={t('dm_futures_main_range')}>
                <span className="qc-mono">
                  {rows.length ? `${dayOf(rows[0])} ~ ${dayOf(rows[rows.length - 1])}` : '—'}
                </span>
              </Descriptions.Item>
            </Descriptions>
            <Table<FuturesMainSeriesRow>
              size="small"
              rowKey={(row) => `${row.timestamp}-${row.contract ?? ''}`}
              dataSource={rows}
              columns={columns}
              loading={loading}
              scroll={{ x: 860 }}
              pagination={{ pageSize: 100, showSizeChanger: false }}
              locale={{ emptyText: t('dm_futures_main_series_empty') }}
            />
          </Card>
        </>
      )}
    </Space>
  );
}
