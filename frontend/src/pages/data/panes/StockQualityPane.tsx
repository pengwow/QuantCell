import { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Card, Col, DatePicker, Empty, Flex, Row, Segmented, Select, Space, Typography } from 'antd';
import { BarChartOutlined, ReloadOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { KlineQualityReport } from '@/api/dataApi';
import { fetchAllInstruments } from '../dataConfig';

const { Text } = Typography;
const { RangePicker } = DatePicker;

interface StockInstrumentOption {
  instrument_id: string;
  raw_symbol?: string;
  venue?: string;
}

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

/**
 * 股票「数据质量」页签：A 股 / 美股日线，走 `GET /data/quality/kline?market_type=stock&market=...`。
 *
 * 与加密页签的差异全部来自数据事实，不靠前端编造：
 * - 连续性：A 股按**工作日近似**（没有交易日历表），节假日会被算成缺口 —— 页面明说；
 *   美股用真实交易日（us_holidays），节假日不计缺口；
 * - 只有一种复权口径（A 股 raw / 美股 qfq），一致性维后端返回 `skipped`，这里显示「未评分」，
 *   不给 0 分冒充不合格；
 * - 未采集过的标的返回 `status=empty`，引导去数据采集，而不是渲染空表。
 */
export default function StockQualityPane() {
  const { t } = useTranslation();
  const [market, setMarket] = useState<'cn_a' | 'us'>('cn_a');
  const [instruments, setInstruments] = useState<StockInstrumentOption[]>([]);
  const [symbol, setSymbol] = useState<string>('');
  const [range, setRange] = useState<[string, string] | null>(null);
  const [loading, setLoading] = useState(false);
  const [report, setReport] = useState<KlineQualityReport | null>(null);
  // 400 的业务原因（如创业板 / 科创板暂不支持）要显示出来，不能只丢 console
  const [error, setError] = useState<string | null>(null);

  const loadInstruments = useCallback(async () => {
    try {
      const data = await fetchAllInstruments({ asset_class: 'stock', market });
      const items = data.items as StockInstrumentOption[];
      setInstruments(items);
      // 切市场后旧 symbol 不属于新市场，直接换成新市场首个标的
      setSymbol(items[0]?.instrument_id ?? '');
    } catch (error) {
      console.error('Load stock instruments failed:', error);
    }
  }, [market]);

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
        market_type: 'stock',
        market,
        start: range?.[0],
        end: range?.[1],
      });
      setReport(response);
    } catch (err) {
      // axios 拦截器把 FastAPI 的 detail 包进 ApiError.message
      const detail = err instanceof Error ? err.message : '';
      setError(detail || t('dm_stock_quality_failed'));
    } finally {
      setLoading(false);
    }
  }, [market, range, symbol, t]);

  const details = report?.details;
  const continuity = details?.continuity;
  const issues = details?.validity?.issues ?? {};
  const empty = !loading && report && (report.status === 'empty' || report.supported === false);

  return (
    <Card
      className="qc-card"
      title={t('dm_stock_quality_title')}
      extra={
        <Space size={8} wrap>
          <Segmented
            size="small"
            value={market}
            options={[
              { value: 'cn_a', label: t('dm_market_cn_a') },
              { value: 'us', label: t('dm_market_us') },
            ]}
            onChange={(value) => {
              setMarket(value as 'cn_a' | 'us');
              setReport(null);
            }}
          />
          <Select
            size="small"
            showSearch
            style={{ width: 190 }}
            placeholder={t('dm_ph_pick_symbol')}
            value={symbol || undefined}
            onChange={(value) => {
              setSymbol(value);
              setReport(null);
            }}
            options={instruments.map((item) => ({
              value: item.instrument_id,
              label: item.instrument_id,
            }))}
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
        {/* 口径声明放在结果之前：先说清「按什么口径查的」，再看分数 */}
        <Alert
          type="info"
          showIcon
          title={t(market === 'us' ? 'dm_stock_quality_calendar_note_us' : 'dm_stock_quality_calendar_note')}
          description={t(market === 'us' ? 'dm_stock_quality_consistency_desc_us' : 'dm_stock_quality_consistency_desc')}
        />

        {error && (
          <Alert
            type="warning"
            showIcon
            title={t('dm_stock_quality_failed')}
            description={error}
          />
        )}

        {!report && !loading && !error && (
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={t('dm_empty_pick_check')}
          />
        )}

        {empty && (
          <Alert
            type="warning"
            showIcon
            title={t('dm_stock_quality_empty')}
            description={symbol}
          />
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
                <Card size="small" className="qc-card" title={t('dm_tab_integrity')}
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
                <Card size="small" className="qc-card" title={t('dm_tab_continuity')}
                  extra={<span className={`qc-chip ${statusChip(continuity?.status)}`}>{t(statusKey(continuity?.status))}</span>}
                >
                  <Flex vertical gap={6}>
                    <Text>{t('dm_expected_records')} <Text strong className="qc-mono">{continuity?.expected_records ?? 0}</Text>
                      {'  '}{t('dm_actual_records')} <Text strong className="qc-mono">{continuity?.actual_records ?? 0}</Text></Text>
                    <Text>{t('dm_missing_records')} <Text strong className="qc-mono">{continuity?.missing_records ?? 0}</Text></Text>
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
                <Card size="small" className="qc-card" title={t('dm_tab_validity')}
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
                <Card size="small" className="qc-card" title={t('dm_tab_uniqueness')}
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

            <Card size="small" className="qc-card" title={t('dm_tab_consistency')}
              extra={<span className="qc-chip quiet">{t('dm_stock_quality_skipped')}</span>}
            >
              <Text type="secondary">{t('dm_stock_quality_consistency_desc')}</Text>
            </Card>
          </>
        )}
      </Space>
    </Card>
  );
}
