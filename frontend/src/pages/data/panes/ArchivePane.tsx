import { useEffect, useMemo, useState } from 'react';
import { Alert, App, Button, Card, DatePicker, Descriptions, Popconfirm, Select, Space } from 'antd';
import { DeleteOutlined, FileSearchOutlined, PlayCircleOutlined, SearchOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import DataTable, { QcEmpty } from '@/components/ui/DataTable';
import { archiveApi } from '@/api/archiveApi';
import { derivApi } from '@/api/derivApi';
import type { ArchiveKind, ArchiveMeta, ArchiveRow, DataKind, DerivKind, MarketType } from '@/types/data';
import {
  ARCHIVE_INTERVALS,
  ARCHIVE_MARKETS,
  DATA_KIND_LABEL,
  DERIV_KINDS,
  INTERVAL_REQUIRED_KINDS,
} from '@/types/data';
import { useDataKindOptions } from '../dataKinds';

const { RangePicker } = DatePicker;

/**
 * 历史行情浏览 pane：归档 7 种 + 衍生 2 种的检索、摘要、明细、删除。
 *
 * 状态/请求/渲染全部收进本组件，页面壳只负责挂载。
 * 现在仍只服务 crypto；股票/期货的归档检索在各自里程碑接入。
 */
interface KeyedArchiveRow extends ArchiveRow {
  __rk: number;
}

export default function ArchivePane() {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const navigate = useNavigate();
  const dataTypeOptions = useDataKindOptions();

  // ==================== 归档浏览 Tab 状态 ====================
  // 左侧树形导航：kind 7 种 → market 3 种 → symbols
  // ==================== 归档 / 衍生 浏览状态 ====================

  // 'archive' 对应 7 种归档数据；'deriv' 对应 fundingRate/openInterest
  // 'kline' 是本地 parquet（回测/研究同一份文件），不是 Binance 归档 zip；
  // 归档接口对 kind=kline 走 kline_browse_service 分支
  const [archiveKind, setArchiveKind] = useState<ArchiveKind | DerivKind | 'kline'>('aggTrades');
  const [archiveMarket, setArchiveMarket] = useState<MarketType>('spot');
  const [archiveSymbol, setArchiveSymbol] = useState<string>('');
  // 树形展开状态（kind 节点）

  // 当前 (kind, market) 已加载的 symbols 列表缓存：key = kind__market
  const [archiveSymbolsMap, setArchiveSymbolsMap] = useState<Record<string, string[]>>({});
  // 当前 (kind, market) 是否正在加载 symbols
  const [archiveSymbolsLoading, setArchiveSymbolsLoading] = useState(false);
  // 时间范围（毫秒元组；默认近 7 天）
  const [archiveTimeRange, setArchiveTimeRange] = useState<[number, number]>(() => {
    const end = Date.now();
    return [end - 7 * 86400_000, end];
  });
  // 选中 symbol 的元数据（_meta.json）
  const [archiveMeta, setArchiveMeta] = useState<ArchiveMeta | null>(null);
  // 表格数据 + 分页
  const [archiveRows, setArchiveRows] = useState<ArchiveRow[]>([]);
  const [archiveTotal, setArchiveTotal] = useState<number>(0);
  const [archiveTruncated, setArchiveTruncated] = useState<boolean>(false);
  const [archiveQueryLoading, setArchiveQueryLoading] = useState(false);
  const [archivePage, setArchivePage] = useState<number>(1);
  const [archivePageSize, setArchivePageSize] = useState<number>(200);
  // K 线类需要 interval 字段
  const [archiveInterval, setArchiveInterval] = useState<string>('1h');
  // 删除 loading
  const [archiveDeleting, setArchiveDeleting] = useState(false);
  // 左侧树 symbol 搜索


  // ==================== 归档 / 衍生 浏览方法 ====================

  // 判断 kind 属于 archive 还是 deriv
  const isDerivKind = (kind: ArchiveKind | DerivKind | 'kline'): kind is DerivKind =>
    DERIV_KINDS.includes(kind as DerivKind);

  // 拉取 (kind, market) 下的 symbols 列表（带缓存）
  const fetchArchiveSymbols = async (kind: ArchiveKind | DerivKind | 'kline', market: MarketType) => {
    const key = `${kind}__${market}`;
    if (archiveSymbolsMap[key]) return;
    setArchiveSymbolsLoading(true);
    try {
      const resp = isDerivKind(kind)
        ? await derivApi.listSymbols(kind, market)
        : await archiveApi.listSymbols(kind as ArchiveKind | 'kline', market);
      const list = Array.isArray(resp?.symbols) ? resp.symbols : [];
      setArchiveSymbolsMap((prev) => ({ ...prev, [key]: list }));
    } catch (error) {
      console.error('Failed to fetch archive symbols:', error);
      message.error(t('dm_msg_fetch_symbols_list_failed'));
      setArchiveSymbolsMap((prev) => ({ ...prev, [key]: [] }));
    } finally {
      setArchiveSymbolsLoading(false);
    }
  };

  // 选中 (kind, market, symbol) 时拉取 meta + 拉一页数据
  const handleArchiveSelectSymbol = async (
    kind: ArchiveKind | DerivKind | 'kline',
    market: MarketType,
    symbol: string,
    // 周期刚切换时 state 还没落地：显式传进来，避免摘要/明细用的是上一个周期
    intervalOverride?: string,
  ) => {
    setArchiveKind(kind);
    setArchiveMarket(market);
    setArchiveSymbol(symbol);
    setArchivePage(1);
    setArchiveMeta(null);
    setArchiveRows([]);
    setArchiveTotal(0);
    setArchiveTruncated(false);

    let meta: ArchiveMeta | null = null;
    try {
      const resp = isDerivKind(kind)
        ? await derivApi.getMeta(kind, market, symbol)
        : await archiveApi.getMeta(kind as ArchiveKind | 'kline', market, symbol, kind === 'kline' ? (intervalOverride ?? archiveInterval) : undefined);
      meta = resp?.meta ?? null;
      setArchiveMeta(meta);
    } catch (error) {
      console.error('Failed to read archive metadata:', error);
    }

    // 用 meta 里的数据实际区间对齐查询窗口：默认"近7天"等范围大概率与历史归档数据不重叠，
    // 直接查会得到 0 行（数据如 2025-07 的归档 vs 当前时间去查）。end 取当天末尾避免漏掉最后一天。
    let queryRange = archiveTimeRange;
    if (meta?.earliest_date && meta?.latest_date) {
      queryRange = [
        new Date(`${meta.earliest_date}T00:00:00`).getTime(),
        new Date(`${meta.latest_date}T23:59:59.999`).getTime(),
      ];
      setArchiveTimeRange(queryRange);
    }

    await doArchiveQuery(kind, market, symbol, queryRange, 1, archivePageSize, intervalOverride);
  };

  // 实际拉取数据
  const doArchiveQuery = async (
    kind: ArchiveKind | DerivKind | 'kline',
    market: MarketType,
    symbol: string,
    range: [number, number],
    page: number,
    size: number,
    intervalOverride?: string,
  ) => {
    if (!symbol) {
      message.warning(t('dm_msg_select_symbol_first'));
      return;
    }
    setArchiveQueryLoading(true);
    try {
      const resp = isDerivKind(kind)
        ? await derivApi.queryData(kind, market, symbol, range[0], range[1], size, (page - 1) * size)
        : await archiveApi.queryData(
            kind as ArchiveKind | 'kline',
            market,
            symbol,
            range[0],
            range[1],
            size,
            (page - 1) * size,
            // K 线走本地 parquet，周期由检索卡的选择决定（归档 zip 是 fetcher 自适应）
            kind === 'kline' ? (intervalOverride ?? archiveInterval) : undefined,
          );
      setArchiveRows(Array.isArray(resp?.rows) ? resp.rows : []);
      setArchiveTotal(resp?.total ?? 0);
      setArchiveTruncated(Boolean(resp?.truncated));
    } catch (error) {
      console.error('Failed to query archive data:', error);
      message.error(t('dm_msg_query_failed'));
    } finally {
      setArchiveQueryLoading(false);
    }
  };

  // 删除当前选中 (kind, market, symbol) 的全部数据
  const handleArchiveDelete = async () => {
    if (!archiveSymbol) return;
    setArchiveDeleting(true);
    try {
      if (isDerivKind(archiveKind as DerivKind)) {
        await derivApi.deleteData(archiveKind as DerivKind, archiveMarket, archiveSymbol);
      } else {
        await archiveApi.deleteData(
          archiveKind as ArchiveKind | 'kline',
          archiveMarket,
          archiveSymbol,
          archiveKind === 'kline' ? archiveInterval : undefined,
        );
      }
      message.success(t('dm_msg_symbol_deleted', { symbol: archiveSymbol }));
      setArchiveRows([]);
      setArchiveTotal(0);
      setArchiveMeta(null);
      setArchiveSymbol('');
      const key = `${archiveKind}__${archiveMarket}`;
      setArchiveSymbolsMap((prev) => {
        const next = { ...prev };
        delete next[key];
        return next;
      });
      await fetchArchiveSymbols(archiveKind, archiveMarket);
    } catch (error) {
      console.error('Failed to delete archive data:', error);
      message.error(t('dm_msg_data_delete_failed'));
    } finally {
      setArchiveDeleting(false);
    }
  };

  // 确保某 kind 下各 market 的 symbols 列表都已加载（已缓存的跳过）
  // 衍生数据仅支持 um/cm（spot 无意义），故只拉 2 个；archive 拉全 3 个
  const ensureKindSymbolsLoaded = (kind: ArchiveKind | DerivKind | 'kline') => {
    const markets: MarketType[] = isDerivKind(kind)
      ? (['um', 'cm'] as MarketType[])
      : ARCHIVE_MARKETS;
    markets.forEach((m) => {
      if (!archiveSymbolsMap[`${kind}__${m}`]) {
        fetchArchiveSymbols(kind, m);
      }
    });
  };

  // 挂载与切换数据类型时预拉该 kind 下各市场的 symbols（检索卡的下拉靠它填充）
  useEffect(() => {
    ensureKindSymbolsLoaded(archiveKind);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- ensureKindSymbolsLoaded 读 archiveSymbolsMap 缓存，缓存命中不发请求
  }, [archiveKind]);

  // ==================== 归档 / 衍生 浏览渲染 ====================

  // 树滚动区最大高度：按滚动区自身在文档中的真实位置动态计算，
  // 替代写死的 calc(100vh - 260px) 魔法数——页头/Tab/卡片结构变化时自动适应。
  // 滚动宿主是 ConsoleLayout 的 Layout.Content（overflow-y-auto），
  // 补偿其 scrollTop 得到文档坐标，使高度不随外层页面滚动漂移。
  const archiveColumns = useMemo(() => {
    if (archiveRows.length === 0) return [] as Array<{ title: string; dataIndex: string; key: string; width?: number; ellipsis?: boolean; align?: 'left' | 'right' | 'center' }>;
    const keys = Object.keys(archiveRows[0] ?? {});
    // 时间类字段名
    const TIME_KEYS = new Set(['timestamp', 'time', 'open_time', 'close_time', 'first_update_id', 'last_update_id']);
    return keys.map((k) => {
      // 判断是否为数值列（取前 5 行采样）
      const sample = archiveRows.slice(0, 5).map(r => r[k]);
      const isNumeric = sample.every(v => v === null || typeof v === 'number');
      let width = 120;
      if (TIME_KEYS.has(k) || k === 'symbol') width = 150;
      else if (isNumeric) width = 130;
      else if (k === 'side' || k === 'is_buyer_maker') width = 90;
      return {
        title: k,
        dataIndex: k,
        key: k,
        width,
        ellipsis: true,
        align: (isNumeric ? 'right' : 'left') as 'left' | 'right',
        // 数值/时间列走 mono（§6.5）；布尔列原样文本；空值统一「—」
        render: (v: unknown) => {
          if (v === null || v === undefined || v === '') return <span className="qc-cell-none">—</span>;
          if (typeof v === 'boolean') return <span>{v ? 'true' : 'false'}</span>;
          if (isNumeric || TIME_KEYS.has(k)) {
            return <span className="qc-mono">{typeof v === 'number' ? v.toLocaleString() : String(v)}</span>;
          }
          return <span className="qc-cell-id">{String(v)}</span>;
        },
      };
    });
  }, [archiveRows]);

  // 渲染主面板（统一浏览器：归档7种 + 衍生2种）
  // 归档检索（demo #dm-archive 的检索式）：标的 / 数据类型 / 市场 / 日期范围 → 摘要 → 明细
  const renderArchiveBrowser = () => {
    const kindLabel = (DATA_KIND_LABEL as Record<string, string>)[archiveKind as string] ?? archiveKind;
    // 仅当 kind 是需要 interval 的 K 线类时显示 interval selector
    const needInterval = INTERVAL_REQUIRED_KINDS.includes(archiveKind as DataKind);
    // 衍生数据只有 um/cm，spot 无意义
    const marketOptions: MarketType[] = isDerivKind(archiveKind) ? (['um', 'cm'] as MarketType[]) : ARCHIVE_MARKETS;
    const symbolOptions = (archiveSymbolsMap[`${archiveKind}__${archiveMarket}`] ?? []).map((sym) => ({ value: sym, label: sym }));
    const resetSelection = () => {
      setArchiveSymbol('');
      setArchiveMeta(null);
      setArchiveRows([]);
      setArchiveTotal(0);
      setArchiveTruncated(false);
    };

    return (
      <>
        {/* 归档检索卡：切换标的 / 数据类型 / 市场 / 日期范围后按当前条件重查 */}
        <Card
          className="qc-card"
          title={t('dm_archive_search_title')}
          extra={<span className="qc-card-sub qc-mono">{t('dm_archive_search_hint')}</span>}
        >
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0 12px', alignItems: 'flex-end' }}>
            <div style={{ width: 190 }}>
              <div className="qc-card-sub" style={{ marginBottom: 4 }}>{t('dm_form_datatype')}</div>
              <Select
                className="w-full"
                value={archiveKind}
                onChange={(value) => {
                  const kind = value as ArchiveKind | DerivKind;
                  setArchiveKind(kind);
                  resetSelection();
                  // 切到衍生类时 spot 不适用，直接把市场纠正到 um
                  if (isDerivKind(kind) && archiveMarket === 'spot') setArchiveMarket('um');
                  if (!isDerivKind(kind) && archiveMarket !== 'spot' && !ARCHIVE_MARKETS.includes(archiveMarket)) setArchiveMarket('spot');
                }}
                options={dataTypeOptions}
                showSearch
                optionFilterProp="label"
                popupMatchSelectWidth={false}
              />
            </div>
            <div style={{ width: 120 }}>
              <div className="qc-card-sub" style={{ marginBottom: 4 }}>{t('dm_form_market')}</div>
              <Select
                className="w-full"
                value={archiveMarket}
                onChange={(value) => {
                  setArchiveMarket(value as MarketType);
                  resetSelection();
                }}
                options={marketOptions.map((m) => ({ value: m, label: m.toUpperCase() }))}
              />
            </div>
            <div style={{ width: 180 }}>
              <div className="qc-card-sub" style={{ marginBottom: 4 }}>{t('dm_sector_symbol')}</div>
              <Select
                className="w-full"
                value={archiveSymbol || undefined}
                placeholder={archiveSymbolsLoading ? t('dm_loading') : t('dm_pick_hint')}
                onChange={(value) => handleArchiveSelectSymbol(archiveKind, archiveMarket, String(value))}
                options={symbolOptions}
                showSearch
                optionFilterProp="label"
                allowClear
              />
            </div>
            {needInterval && (
              <div style={{ width: 90 }}>
                <div className="qc-card-sub" style={{ marginBottom: 4 }}>{t('interval')}</div>
                <Select
                  className="w-full"
                  value={archiveInterval}
                  onChange={(value) => {
                    setArchiveInterval(value);
                    // K 线摘要/明细都按周期取盘：换周期即重查（归档 zip 由 fetcher 自适应，不重查）
                    if (archiveKind === 'kline' && archiveSymbol) {
                      void handleArchiveSelectSymbol('kline', archiveMarket, archiveSymbol, value);
                    }
                  }}
                  options={ARCHIVE_INTERVALS.map((i) => ({ value: i, label: i }))}
                />
              </div>
            )}
            <div style={{ width: 330 }}>
              <div className="qc-card-sub" style={{ marginBottom: 4 }}>{t('date_range')}</div>
              <RangePicker
                showTime
                className="w-full"
                value={[dayjs(archiveTimeRange[0]), dayjs(archiveTimeRange[1])]}
                onChange={(dates) => {
                  if (dates && dates[0] && dates[1]) {
                    setArchiveTimeRange([dates[0].valueOf(), dates[1].valueOf()]);
                  }
                }}
              />
            </div>
            <Button
              type="primary"
              icon={<SearchOutlined />}
              loading={archiveQueryLoading}
              disabled={!archiveSymbol}
              onClick={() => doArchiveQuery(archiveKind, archiveMarket, archiveSymbol, archiveTimeRange, 1, archivePageSize)}
            >
              {t('dm_query')}
            </Button>
          </div>
          <div className="qc-footnote">
            <span>{t('dm_archive_search_footnote')}</span>
          </div>
        </Card>

        {/* 归档摘要卡：元数据 + 浏览（K 线回放）/ 删除 */}
        <Card
          className="qc-card"
          style={{ marginTop: 12 }}
          title={
            <Space wrap size={6}>
              <span>{t('dm_archive_summary')}</span>
              {archiveSymbol ? (
                <>
                  <span className="qc-chip info">{kindLabel}</span>
                  <span className="qc-chip quiet qc-mono">{archiveMarket.toUpperCase()}</span>
                  <span className="qc-cell-id">{archiveSymbol}</span>
                  {needInterval && <span className="qc-chip quiet qc-mono">{archiveInterval}</span>}
                  {isDerivKind(archiveKind as DerivKind) && <span className="qc-chip pri">{t('dm_tag_deriv')}</span>}
                </>
              ) : null}
            </Space>
          }
          extra={
            archiveSymbol ? (
              <Space size="small">
                {needInterval && (
                  <Button
                    size="small"
                    icon={<PlayCircleOutlined />}
                    onClick={() =>
                      navigate(`/data-management/market-replay?symbol=${archiveSymbol}&interval=${archiveInterval}`)
                    }
                  >
                    {t('dm_replay_label')}
                  </Button>
                )}
                <Popconfirm
                  title={t('dm_del_data_confirm_title', { symbol: archiveSymbol, kind: kindLabel })}
                  description={t('dm_del_data_confirm_desc')}
                  okText={t('dm_ok_delete')}
                  cancelText={t('dm_cancel')}
                  okButtonProps={{ danger: true }}
                  onConfirm={handleArchiveDelete}
                >
                  <Button danger size="small" icon={<DeleteOutlined />} loading={archiveDeleting}>
                    {t('dm_del_symbol_short')}
                  </Button>
                </Popconfirm>
              </Space>
            ) : null
          }
        >
          {!archiveSymbol ? (
            <QcEmpty icon={<FileSearchOutlined />} title={t('dm_pick_browse_hint')} description={t('dm_browse_steps')} />
          ) : !archiveMeta ? (
            <QcEmpty icon={<FileSearchOutlined />} title={t('dm_archive_empty_title')} description={t('dm_archive_empty_desc')} />
          ) : (
            <Space orientation="vertical" className="w-full">
              <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }} bordered={false} className="rounded-qc-sm bg-foreground/2 px-3 py-2">
                <Descriptions.Item label={t('dm_meta_start')}><span className="qc-mono">{archiveMeta.earliest_date}</span></Descriptions.Item>
                <Descriptions.Item label={t('dm_meta_end')}><span className="qc-mono">{archiveMeta.latest_date}</span></Descriptions.Item>
                <Descriptions.Item label={t('dm_meta_rows')}><span className="qc-mono">{archiveMeta.total_rows.toLocaleString()}</span></Descriptions.Item>
                <Descriptions.Item label={t('dm_meta_files')}><span className="qc-mono">{archiveMeta.file_count}</span></Descriptions.Item>
                <Descriptions.Item label={t('dm_meta_corrupt')}><span className="qc-mono">{archiveMeta.corrupt_dates.length}</span></Descriptions.Item>
                <Descriptions.Item label={t('dm_meta_queried')}><span className="qc-mono">{archiveTotal.toLocaleString()}</span></Descriptions.Item>
              </Descriptions>
              {archiveMeta.corrupt_dates.length > 0 && (
                <Alert
                  type="warning"
                  showIcon
                  title={t('dm_corrupt_dates', { n: archiveMeta.corrupt_dates.length })}
                  description={archiveMeta.corrupt_dates.slice(0, 10).join(', ')}
                  className="text-xs"
                />
              )}
              <div className="qc-footnote">
                <span>{t('dm_archive_summary_footnote')}</span>
              </div>
            </Space>
          )}
        </Card>

        {/* 归档明细卡：按当前查询条件返回的行（分页沿用归档独立档位） */}
        <Card
          className="qc-card"
          style={{ marginTop: 12 }}
          title={t('dm_archive_rows_title')}
          extra={
            <span className="qc-card-sub qc-mono">
              {t('dm_total_rows_n', { n: archiveTotal.toLocaleString() })}
              {archiveTruncated ? t('dm_truncated') : ''}
            </span>
          }
        >
          {archiveKind === 'bookDepth' && (
            <Alert
              type="warning"
              showIcon
              title={t('dm_bookdepth_warn_title')}
              description={t('dm_bookdepth_warn_desc')}
              className="text-xs"
              style={{ marginBottom: 8 }}
            />
          )}
          <DataTable<KeyedArchiveRow>
            dataSource={archiveRows.map((r, i): KeyedArchiveRow => ({ ...r, __rk: i }))}
            rowKey={(r) => String(r.__rk)}
            columns={archiveColumns}
            loading={archiveQueryLoading}
            scroll={{ x: 'max-content', y: 480 }}
            remote={true}
            pagination={{
              current: archivePage,
              pageSize: archivePageSize,
              total: archiveTotal,
              showSizeChanger: true,
              pageSizeOptions: [100, 200, 500, 1000],
              onChange: (pg, sz) => {
                setArchivePage(pg);
                setArchivePageSize(sz);
                doArchiveQuery(archiveKind, archiveMarket, archiveSymbol, archiveTimeRange, pg, sz);
              },
            }}
            emptyTitle={archiveSymbol ? t('dm_archive_no_rows') : t('dm_pick_browse_hint')}
            emptyDescription={archiveSymbol ? t('dm_archive_no_rows_desc') : t('dm_browse_steps')}
          />
        </Card>
      </>
    );
  };


  return renderArchiveBrowser();
}
