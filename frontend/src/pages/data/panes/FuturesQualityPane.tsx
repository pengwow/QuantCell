import { useCallback, useEffect, useMemo, useState } from 'react';
import { Alert, Button, Card, Col, DatePicker, Empty, Flex, Row, Select, Space, Typography } from 'antd';
import { BarChartOutlined, ReloadOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { KlineQualityReport } from '@/api/dataApi';
import { ASSET_CLASS_BY_KEY } from '../assetCatalog';

const { Text } = Typography;
const { RangePicker } = DatePicker;

function statusChip(status?: string) {
  if (status === 'pass') return 'ok';
  if (status === 'warning') return 'warn';
  if (status === 'skipped') return 'quiet';
  return 'down';
}

function statusKey(status?: string) {
  if (status === 'pass') return 'dm_q_pass';
  if (status === 'warning') return 'dm_q_warn';
  return 'dm_q_fail';
}

/** 一致性维的计数/明细（结算价、昨结算、持仓量口径），后端字段名直出，不编造标签 */
function ConsistencyDetails({ data }: { data: Record<string, unknown> | undefined }) {
  const rows = Object.entries(data ?? {}).filter(
    ([key, value]) => key !== 'status' && key !== 'reason' && value !== null && value !== undefined,
  );
  if (rows.length === 0) return null;
  return (
    <Flex vertical gap={6} style={{ marginTop: 8 }}>
      {rows.map(([key, value]) => {
        if (typeof value === 'number') {
          return (
            <Text key={key}>
              <span className="qc-mono">{key}</span> <Text strong className="qc-mono">{value}</Text>
            </Text>
          );
        }
        if (Array.isArray(value)) {
          return (
            <Text key={key} type="danger">
              <span className="qc-mono">{key}</span>（{value.length}）
              {value.slice(0, 10).map((item) => (
                <span key={String(item)} className="qc-chip down qc-mono" style={{ marginInlineStart: 6 }}>
                  {String(item)}
                </span>
              ))}
            </Text>
          );
        }
        return (
          <Text key={key}>
            <span className="qc-mono">{key}</span>：{String(value)}
          </Text>
        );
      })}
    </Flex>
  );
}

/**
 * 期货「数据质量」页签：`GET /data/quality/kline?market_type=futures&symbol=...&interval=1d`。
 *
 * 口径与股票一致，只展示后端真实返回的维度，不补分数：
 * - 连续性按交易日 + 日盘/夜盘分段（后端 calendar 字段决定，前端不重算）；
 * - 一致性维专门列结算价 / 昨结算 / 持仓量口径（期货独有，字段名直出）；
 * - 未采集返回 `status=empty`，能力未放行返回 `supported=false`，两者都明确提示而不渲染空表。
 */
export default function FuturesQualityPane() {
  const { t } = useTranslation();
  const [instruments, setInstruments] = useState<string[]>([]);
  const [venue, setVenue] = useState<string>('all');
  const [symbol, setSymbol] = useState<string>('');
  const [range, setRange] = useState<[string, string] | null>(null);
  const [loading, setLoading] = useState(false);
  const [report, setReport] = useState<KlineQualityReport | null>(null);
  const [error, setError] = useState<string | null>(null);

  const venues = ASSET_CLASS_BY_KEY.futures.venues;

  // 六所过滤按完整 ID 后缀比对，合约大小写原样保留
  const visibleInstruments = useMemo(
    () => (venue === 'all'
      ? instruments
      : instruments.filter((id) => id.toUpperCase().endsWith(`.${venue}`))),
    [instruments, venue],
  );

  const pickVenue = (next: string) => {
    setVenue(next);
    const pool = next === 'all'
      ? instruments
      : instruments.filter((id) => id.toUpperCase().endsWith(`.${next}`));
    setSymbol(pool[0] ?? '');
    setReport(null);
    setError(null);
  };

  const loadInstruments = useCallback(async () => {
    try {
      const data = await dataApi.getInstruments({ asset_class: 'futures', limit: 1000 });
      const list = (data?.items ?? []).map((item) => item.instrument_id);
      const pool = venue === 'all'
        ? list
        : list.filter((id) => id.toUpperCase().endsWith(`.${venue}`));
      setInstruments(list);
      setSymbol(pool[0] ?? '');
    } catch (error) {
      console.error('Load futures instruments failed:', error);
    }
  }, [venue]);

  useEffect(() => {
    void loadInstruments();
  }, [loadInstruments]);

  const runCheck = useCallback(async (target?: string) => {
    const active = target ?? symbol;
    if (!active) return;
    setLoading(true);
    setError(null);
    try {
      const response = await dataApi.checkKlineQuality({
        symbol: active,
        interval: '1d',
        market_type: 'futures',
        start: range?.[0],
        end: range?.[1],
      });
      setReport(response);
    } catch (err) {
      const detail = err instanceof Error ? err.message : '';
      setError(detail || t('dm_futures_quality_failed'));
    } finally {
      setLoading(false);
    }
  }, [range, symbol, t]);

  const details = report?.details;
  const continuity = details?.continuity;
  const issues = details?.validity?.issues ?? {};
  const consistency = details?.consistency as Record<string, unknown> | undefined;
  // 能力未放行（supported=false / status=unsupported）与「没有数据」分开提示
  const unsupported = !loading && report && (report.supported === false || report.status === 'unsupported');
  const empty = !loading && report && report.status === 'empty';

  return (
    <Card
      className="qc-card"
      title={t('dm_futures_quality_title')}
      extra={
        <Space size={8} wrap>
          <div
            role="group"
            aria-label={t('dm_col_venue')}
            style={{ display: 'inline-flex', flexWrap: 'wrap', gap: 4 }}
          >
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
          <Select
            size="small"
            showSearch
            style={{ width: 200 }}
            placeholder={t('dm_ph_pick_symbol')}
            value={symbol || undefined}
            onChange={(value) => {
              setSymbol(value);
              setReport(null);
            }}
            options={visibleInstruments.map((item) => ({ value: item, label: item }))}
            filterOption={(input, option) =>
              String(option?.label ?? '').toLowerCase().includes(input.toLowerCase())
            }
          />
          <span className="qc-chip quiet qc-mono">{t('dm_stock_quality_interval')}</span>
          <RangePicker
            size="small"
            value={range ? [dayjs(range[0]), dayjs(range[1])] : null}
            onChange={(values) =>
              setRange(values?.[0] && values?.[1]
                ? [values[0].format('YYYY-MM-DD'), values[1].format('YYYY-MM-DD')]
                : null)
            }
          />
          <Button
            type="primary"
            size="small"
            icon={<BarChartOutlined />}
            loading={loading}
            disabled={!symbol}
            onClick={() => void runCheck()}
          >
            {t('dm_run_check')}
          </Button>
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={loading}
            onClick={() => void (report ? runCheck(symbol) : loadInstruments())}
          />
        </Space>
      }
    >
      <Space orientation="vertical" className="w-full" size={12}>
        <Alert
          type="info"
          showIcon
          title={t('dm_futures_quality_calendar_note')}
          description={t('dm_qnote_futures_continuity')}
        />

        {error && (
          <Alert type="warning" showIcon title={t('dm_futures_quality_failed')} description={error} />
        )}

        {!report && !loading && !error && (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('dm_empty_pick_check')} />
        )}

        {unsupported && (
          <Alert
            type="warning"
            showIcon
            title={t('dm_futures_quality_unsupported')}
            description={t('dm_futures_quality_unsupported_desc')}
          />
        )}

        {empty && (
          <Alert type="warning" showIcon title={t('dm_futures_quality_empty')} description={symbol} />
        )}

        {report && report.status === 'ok' && (
          <>
            <Row gutter={[16, 12]}>
              <Col xs={12} md={6}>
                <div className="qc-kpi">
                  <div className="qc-kpi-lb">{t('dm_quality_score')}</div>
                  <div className="qc-kpi-num">{report.summary?.score ?? '—'}</div>
                  <div className="qc-kpi-sub">{t('dm_score_range')}</div>
                </div>
              </Col>
              <Col xs={12} md={6}>
                <div className="qc-kpi">
                  <div className="qc-kpi-lb">{t('dm_stock_quality_checks')}</div>
                  <div className="qc-kpi-num">
                    {report.summary?.checks_passed ?? 0}/{report.summary?.checks_total ?? 0}
                  </div>
                  <div className="qc-kpi-sub">{t('dm_stock_quality_checks_sub')}</div>
                </div>
              </Col>
              <Col xs={12} md={6}>
                <div className="qc-kpi">
                  <div className="qc-kpi-lb">{t('dm_total_records')}</div>
                  <div className="qc-kpi-num">{report.total_records ?? 0}</div>
                  <div className="qc-kpi-sub">{t('dm_stock_quality_interval')}</div>
                </div>
              </Col>
              <Col xs={12} md={6}>
                <div className="qc-kpi">
                  <div className="qc-kpi-lb">{t('dm_stock_quality_range')}</div>
                  <div className="qc-kpi-num" style={{ fontSize: 14 }}>
                    {report.time_range?.start ?? '—'} ~ {report.time_range?.end ?? '—'}
                  </div>
                  <div className="qc-kpi-sub">{t('dm_stock_quality_range_sub')}</div>
                </div>
              </Col>
            </Row>

            <Row gutter={[16, 12]}>
              <Col xs={24} lg={12}>
                <Card
                  size="small"
                  className="qc-card"
                  title={t('dm_tab_integrity')}
                  extra={<span className={`qc-chip ${statusChip(details?.integrity?.status)}`}>{t(statusKey(details?.integrity?.status))}</span>}
                >
                  <Flex vertical gap={6}>
                    <Text>{t('dm_rec_total')} <Text strong className="qc-mono">{details?.integrity?.total_records ?? 0}</Text></Text>
                    {(details?.integrity?.missing_columns ?? []).length > 0 && (
                      <Text type="danger">
                        {t('dm_missing_cols')}
                        {(details?.integrity?.missing_columns ?? []).map((col) => (
                          <span key={col} className="qc-chip down qc-mono" style={{ marginInlineStart: 6 }}>{col}</span>
                        ))}
                      </Text>
                    )}
                    {Object.entries(details?.integrity?.missing_values ?? {}).map(([key, value]) => (
                      <Text key={key} type="danger">{key}：{t('dm_missing_n', { n: value })}</Text>
                    ))}
                  </Flex>
                </Card>
              </Col>

              <Col xs={24} lg={12}>
                <Card
                  size="small"
                  className="qc-card"
                  title={t('dm_tab_continuity')}
                  extra={<span className={`qc-chip ${statusChip(continuity?.status)}`}>{t(statusKey(continuity?.status))}</span>}
                >
                  <Flex vertical gap={6}>
                    <Text>
                      {t('dm_expected_records')} <Text strong className="qc-mono">{continuity?.expected_records ?? 0}</Text>
                      {'  '}{t('dm_actual_records')} <Text strong className="qc-mono">{continuity?.actual_records ?? 0}</Text>
                    </Text>
                    <Text>{t('dm_missing_records')} <Text strong className="qc-mono">{continuity?.missing_records ?? 0}</Text></Text>
                    {continuity?.calendar && (
                      <Text type="secondary"><span className="qc-mono">{continuity.calendar}</span></Text>
                    )}
                    {(continuity?.missing_dates ?? []).length > 0 && (
                      <Text type="danger">
                        {t('dm_stock_quality_missing_dates')}
                        {(continuity?.missing_dates ?? []).map((day) => (
                          <span key={day} className="qc-chip down qc-mono" style={{ marginInlineStart: 6 }}>{day}</span>
                        ))}
                      </Text>
                    )}
                  </Flex>
                </Card>
              </Col>

              <Col xs={24} lg={12}>
                <Card
                  size="small"
                  className="qc-card"
                  title={t('dm_tab_validity')}
                  extra={<span className={`qc-chip ${statusChip(details?.validity?.status)}`}>{t(statusKey(details?.validity?.status))}</span>}
                >
                  <Flex vertical gap={6}>
                    <Text>{t('dm_neg_prices')} <Text strong className="qc-mono">{issues.negative_prices ?? 0}</Text></Text>
                    <Text>{t('dm_neg_volumes')} <Text strong className="qc-mono">{issues.negative_volumes ?? 0}</Text></Text>
                    <Text>{t('dm_invalid_hl')} <Text strong className="qc-mono">{issues.invalid_high_low ?? 0}</Text></Text>
                    <Text>{t('dm_stock_quality_abnormal')} <Text strong className="qc-mono">{(issues.abnormal_changes ?? 0) + (issues.abnormal_volumes ?? 0)}</Text></Text>
                  </Flex>
                </Card>
              </Col>

              <Col xs={24} lg={12}>
                <Card
                  size="small"
                  className="qc-card"
                  title={t('dm_tab_uniqueness')}
                  extra={<span className={`qc-chip ${statusChip(details?.uniqueness?.status)}`}>{t(statusKey(details?.uniqueness?.status))}</span>}
                >
                  <Flex vertical gap={6}>
                    <Text>{t('dm_dup_records')} <Text strong className="qc-mono">{details?.uniqueness?.duplicate_count ?? 0}</Text></Text>
                    {(details?.uniqueness?.duplicate_timestamps ?? []).length > 0 && (
                      <Text type="danger">
                        {(details?.uniqueness?.duplicate_timestamps ?? []).slice(0, 10).map((ts) => (
                          <span key={String(ts)} className="qc-chip down qc-mono" style={{ marginInlineEnd: 6 }}>{String(ts)}</span>
                        ))}
                      </Text>
                    )}
                  </Flex>
                </Card>
              </Col>
            </Row>

            <Card
              size="small"
              className="qc-card"
              title={t('dm_futures_quality_settle')}
              extra={<span className={`qc-chip ${statusChip(details?.consistency?.status)}`}>{t(statusKey(details?.consistency?.status))}</span>}
            >
              <Text type="secondary">{t('dm_futures_quality_settle_desc')}</Text>
              <ConsistencyDetails data={consistency} />
            </Card>
          </>
        )}
      </Space>
    </Card>
  );
}
