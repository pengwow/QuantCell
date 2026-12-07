import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, App, Button, Card, Col, DatePicker, Divider, Form, Modal, Row, Select, Space, Tabs, Typography } from 'antd';
import { BarChartOutlined, DeleteOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { KlineQualityReport } from '@/api/dataApi';
import { QcEmpty } from '@/components/ui/DataTable';
import type { SymbolData } from '../dataTypes';

const { Text } = Typography;

export interface QualityRequest {
  symbol: string;
  interval: string;
  nonce: number;
}

/**
 * 数据质量 pane：6 KPI + 7 维检测结果 + 清理数据弹窗。
 *
 * 检测结果与清理状态都在本组件；页面壳只传 symbols（下拉选项）和
 * 「行情标的」发起的检测请求。
 */
export default function QualityPane({ symbols, request }: { symbols: SymbolData[]; request: QualityRequest | null }) {
  const { t } = useTranslation();
  const { message } = App.useApp();
  // ==================== 数据质量状态 ====================
  const [selectedSymbolForQuality, setSelectedSymbolForQuality] = useState<string>('');
  const [selectedIntervalForQuality, setSelectedIntervalForQuality] = useState<string>('');
  const [qualityLoading, setQualityLoading] = useState(false);
  const [qualityDetail, setQualityDetail] = useState<KlineQualityReport | null>(null);
  // 最近一次检测的完成时间（demo 质量概览「上次检测」）：只在真实返回后写入，不用挂载时间冒充
  const [qualityCheckedAt, setQualityCheckedAt] = useState<string>('');

  // ==================== 数据清理状态 ====================
  const [cleanForm] = Form.useForm();
  const [cleanLoading, setCleanLoading] = useState(false);
  const [cleanResult, setCleanResult] = useState<{
    deleted_count?: number;
    symbol?: string;
    interval?: string;
    clean_type?: string;
    total_before?: number;
  } | null>(null);
  const [isCleanModalOpen, setIsCleanModalOpen] = useState(false);

  const runCheck = useCallback(async (symbol: string, interval: string) => {
    try {
      setQualityLoading(true);
      setSelectedSymbolForQuality(symbol);
      setSelectedIntervalForQuality(interval);

      const response = await dataApi.checkKlineQuality({
        symbol,
        interval,
      });

      setQualityDetail(response);
      setQualityCheckedAt(dayjs().format('MM-DD HH:mm'));
      message.success(t('dm_msg_quality_done'));
    } catch (error) {
      message.error(t('dm_msg_quality_failed'));
      console.error('Data quality check failed:', error);
    } finally {
      setQualityLoading(false);
    }
  }, [message, t]);

  // 打开数据清理弹窗
  const handleOpenCleanModal = () => {
    cleanForm.resetFields();
    setCleanResult(null);
    setIsCleanModalOpen(true);
  };

  // 执行数据清理
  const handleCleanData = async () => {
    try {
      const values = await cleanForm.validateFields();
      setCleanLoading(true);

      const response = await dataApi.cleanKlineData({
        symbol: values.symbol,
        interval: values.interval,
        start: values.dateRange?.[0]?.format('YYYY-MM-DD'),
        end: values.dateRange?.[1]?.format('YYYY-MM-DD'),
        clean_type: values.cleanType,
        market_type: 'crypto',
        crypto_type: 'spot',
      });

      setCleanResult(response);
      message.success(t('dm_msg_clean_done', { n: response.deleted_count || 0 }));
    } catch (error) {
      message.error(t('dm_msg_clean_failed'));
      console.error('Data cleanup failed:', error);
    } finally {
      setCleanLoading(false);
    }
  };


  // 页面壳转发来的检测请求：nonce 去重，避免 Tabs 重挂载时重复打接口
  const lastRequestRef = useRef(0);
  useEffect(() => {
    if (!request || request.nonce === lastRequestRef.current) return;
    lastRequestRef.current = request.nonce;
    void runCheck(request.symbol, request.interval);
  }, [request, runCheck]);
  const renderCleanDataModal = () => (
    <Modal
      className="qc-modal"
      title={
        <Space>
          <DeleteOutlined />
          <span>{t('dm_clean_title')}</span>
        </Space>
      }
      open={isCleanModalOpen}
      onOk={handleCleanData}
      onCancel={() => setIsCleanModalOpen(false)}
      width={600}
      okText={t('dm_ok_start_clean')}
      cancelText={t('dm_cancel')}
      confirmLoading={cleanLoading}
      okButtonProps={{ danger: true }}
    >
      <Alert
        title={t('dm_warn_title')}
        description={t('dm_clean_warn_desc')}
        type="warning"
        showIcon
        className="mb-6"
      />
      <Form
        form={cleanForm}
        layout="vertical"
        className="qc-form"
      >
        <Form.Item
          name="symbol"
          label={t('dm_col_symbol')}
          rules={[{ required: true, message: t('dm_msg_select_symbol') }]}
        >
          <Select
            showSearch
            placeholder={t('dm_ph_select_symbol')}
            options={symbols.map(s => ({ value: s.symbol, label: s.symbol }))}
            filterOption={(input, option) =>
              (option?.label ?? '').toLowerCase().includes(input.toLowerCase())
            }
          />
        </Form.Item>

        <Form.Item
          name="interval"
          label={t('dm_col_interval')}
        >
          <Select
            allowClear
            placeholder={t('dm_ph_interval_all')}
            options={[
              { value: '1m', label: t('dm_iv_1m') },
              { value: '5m', label: t('dm_iv_5m') },
              { value: '15m', label: t('dm_iv_15m') },
              { value: '1h', label: t('dm_iv_1h') },
              { value: '4h', label: t('dm_iv_4h') },
              { value: '1d', label: t('dm_iv_1d') },
            ]}
          />
        </Form.Item>

        <Form.Item
          name="dateRange"
          label={t('dm_form_date_range')}
        >
          <DatePicker.RangePicker
            className="w-full"
            placeholder={[t('dm_ph_start_date'), t('dm_ph_end_date')]}
          />
        </Form.Item>

        <Form.Item
          name="cleanType"
          label={t('dm_clean_type')}
          initialValue="all"
          rules={[{ required: true, message: t('dm_msg_select_clean_type') }]}
        >
          <Select
            placeholder={t('dm_ph_clean_type')}
            options={[
              { value: 'all', label: t('dm_clean_type_all') },
              { value: 'duplicates', label: t('dm_clean_type_dup') },
              { value: 'invalid', label: t('dm_clean_type_invalid') },
            ]}
          />
        </Form.Item>
      </Form>

      {cleanResult && (
        <>
          <Divider style={{ margin: 'var(--spacing-qc-6) 0' }} />
          <Alert
            title={t('dm_result_title')}
            description={
              <Space orientation="vertical">
                <Text>{t('dm_result_symbol', { symbol: cleanResult.symbol })}</Text>
                <Text>{t('dm_result_interval', { interval: cleanResult.interval || t('dm_all') })}</Text>
                <Text>{t('dm_result_type', { type: cleanResult.clean_type })}</Text>
                <Text>{t('dm_result_before', { n: cleanResult.total_before })}</Text>
                <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_result_deleted', { n: cleanResult.deleted_count })}</Text>
              </Space>
            }
            type="success"
            showIcon
          />
        </>
      )}
    </Modal>
  );

  const kpiQualityCount = (q: 'good' | 'warning' | 'none' | 'unknown') =>
    symbols.filter((s) => s.dataQuality === q).length;
  // 渲染数据质量
  const renderQuality = () => (
    <Row gutter={[16, 16]}>
      <Col xs={24} lg={8}>
        <Card className="qc-card" title={t('dm_quality_overview')}>
          {/* demo 质量概览：6 个指标（评分 / 数据齐 / 未更新 / 暂无 / 未知 / 上次检测）+ 运行检查；计数口径=行情标的本地数据列 */}
          <div className="qc-kpi-grid" style={{ gridTemplateColumns: 'repeat(3, minmax(0, 1fr))' }}>
            <div className="qc-kpi">
              <div className="qc-kpi-lb">{t('dm_quality_score')}</div>
              {/* 评分取最近一次检测的 summary.score；未检测过时留空，不用 0 冒充 */}
              <div className="qc-kpi-num">{qualityDetail?.summary?.score ?? '—'}</div>
              <div className="qc-kpi-sub">{t('dm_score_range')}</div>
            </div>
            <div className="qc-kpi">
              <div className="qc-kpi-lb">{t('dm_quality_good')}</div>
              <div className="qc-kpi-num up">{kpiQualityCount('good')}</div>
              <div className="qc-kpi-sub">{t('dm_kpi_symbols_unit')}</div>
            </div>
            <div className="qc-kpi">
              <div className="qc-kpi-lb">{t('dm_quality_warning')}</div>
              <div className="qc-kpi-num warn">{kpiQualityCount('warning')}</div>
              <div className="qc-kpi-sub">{t('dm_kpi_symbols_unit')}</div>
            </div>
            <div className="qc-kpi">
              <div className="qc-kpi-lb">{t('dm_quality_none')}</div>
              <div className="qc-kpi-num">{kpiQualityCount('none')}</div>
              <div className="qc-kpi-sub">{t('dm_kpi_symbols_unit')}</div>
            </div>
            <div className="qc-kpi">
              <div className="qc-kpi-lb">{t('dm_quality_unchecked')}</div>
              <div className="qc-kpi-num" style={{ color: 'var(--qc-text-quaternary)' }}>
                {symbols.filter((s) => (s.dataQuality ?? 'unknown') === 'unknown').length}
              </div>
              <div className="qc-kpi-sub">{t('dm_kpi_symbols_unit')}</div>
            </div>
            <div className="qc-kpi">
              <div className="qc-kpi-lb">{t('dm_last_check')}</div>
              <div className="qc-kpi-num" style={{ fontSize: 14, color: 'var(--qc-text-tertiary)' }}>
                {qualityCheckedAt || '—'}
              </div>
              <div className="qc-kpi-sub">{t('dm_last_check_hint')}</div>
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginTop: 12, flexWrap: 'wrap' }}>
            <Button
              type="primary"
              icon={<BarChartOutlined />}
              loading={qualityLoading}
              disabled={!selectedSymbolForQuality || !selectedIntervalForQuality}
              onClick={() => runCheck(selectedSymbolForQuality, selectedIntervalForQuality)}
            >
              {t('dm_run_check')}
            </Button>
            <span className="qc-card-sub">{t('dm_quality_run_hint')}</span>
          </div>
        </Card>
      </Col>

      <Col xs={24} lg={16}>
        {/* demo 检查结果卡：标的 / 数据类型选择在卡头，清理工具降为卡头右侧次级动作 */}
        <Card
          className="qc-card"
          title={t('dm_check_results')}
          loading={qualityLoading}
          extra={
            <Space size={8} wrap>
              <Select
                size="small"
                style={{ width: 150 }}
                placeholder={t('dm_ph_pick_symbol')}
                value={selectedSymbolForQuality || undefined}
                onChange={(value) => setSelectedSymbolForQuality(value)}
                options={symbols
                  .filter((s) => s.hasData)
                  .map((s) => ({ value: s.symbol, label: s.symbol }))}
              />
              <Select
                size="small"
                style={{ width: 110 }}
                placeholder={t('dm_ph_pick_interval')}
                value={selectedIntervalForQuality || undefined}
                onChange={(value) => setSelectedIntervalForQuality(value)}
                options={[
                  { value: '1m', label: t('dm_iv_1m') },
                  { value: '5m', label: t('dm_iv_5m') },
                  { value: '15m', label: t('dm_iv_15m') },
                  { value: '1h', label: t('dm_iv_1h') },
                  { value: '4h', label: t('dm_iv_4h') },
                  { value: '1d', label: t('dm_iv_1d') },
                ]}
              />
              <Button
                danger
                type="text"
                size="small"
                icon={<DeleteOutlined />}
                onClick={handleOpenCleanModal}
              >
                {t('dm_clean_title')}
              </Button>
            </Space>
          }
        >
          {qualityDetail ? (
            <Space orientation="vertical" className="w-full">
              {/* 结果条：标的 · 周期 · 检测时间（与卡头选择控件同源，不另存副本） */}
              <Space wrap size={6} className="qc-card-sub">
                <span className="qc-chip quiet qc-mono">{selectedSymbolForQuality}</span>
                <span className="qc-chip quiet qc-mono">{selectedIntervalForQuality}</span>
                {(() => {
                  const status = qualityDetail.summary?.status;
                  const ok = status === 'good' || status === 'pass';
                  const warn = status === 'warning';
                  return (
                    <span className={`qc-chip ${ok ? 'ok' : warn ? 'warn' : 'down'}`}>
                      {ok ? t('dm_q_pass') : warn ? t('dm_q_warn') : t('dm_q_fail')}
                    </span>
                  );
                })()}
                <span>{t('dm_total_records')} <span className="qc-mono" style={{ color: 'var(--qc-text)' }}>{qualityDetail.total_records ?? 0}</span></span>
                <span>{t('dm_last_check')} <span className="qc-mono" style={{ color: 'var(--qc-text)' }}>{qualityCheckedAt || '—'}</span></span>
              </Space>

              {qualityDetail.details && (
                <Tabs
                  size="small"
                  items={[
                    {
                      key: 'integrity',
                      label: t('dm_tab_integrity'),
                      children: (
                        <Space orientation="vertical" className="w-full">
                          <Row gutter={[16, 8]}>
                            <Col span={12}>
                              <Text strong>{t('dm_status_label')}</Text> {qualityDetail.details.integrity?.status === 'pass' ? <span className="qc-chip ok">{t('dm_q_pass')}</span> : <span className="qc-chip down">{t('dm_q_fail')}</span>}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_rec_total')}</Text> {qualityDetail.details.integrity?.total_records || 0}
                            </Col>
                          </Row>
                          {qualityDetail.details.integrity?.missing_columns && qualityDetail.details.integrity.missing_columns.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_missing_cols')}</Text>
                              <div className="mt-2">
                                {qualityDetail.details.integrity.missing_columns.map((col: string) => (
                                  <span key={col} className="qc-chip down qc-mono mb-1">{col}</span>
                                ))}
                              </div>
                            </>
                          )}
                          {qualityDetail.details.integrity?.missing_values && Object.keys(qualityDetail.details.integrity.missing_values).length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_missing_values')}</Text>
                              <div className="mt-2">
                                {Object.entries(qualityDetail.details.integrity.missing_values).map(([key, value]) => (
                                  <div key={key} className="mb-1">
                                    <span key={key} className="qc-chip warn qc-mono">{key}</span>
                                    <Text type="secondary"> {t('dm_missing_n', { n: value })}</Text>
                                  </div>
                                ))}
                              </div>
                            </>
                          )}
                        </Space>
                      ),
                    },
                    {
                      key: 'continuity',
                      label: t('dm_tab_continuity'),
                      children: (
                        <Space orientation="vertical" className="w-full">
                          <Row gutter={[16, 8]}>
                            <Col span={12}>
                              <Text strong>{t('dm_status_label')}</Text> {qualityDetail.details.continuity?.status === 'pass' ? <span className="qc-chip ok">{t('dm_q_pass')}</span> : <span className="qc-chip down">{t('dm_q_fail')}</span>}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_expected_records')}</Text> {qualityDetail.details.continuity?.expected_records || 0}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_actual_records')}</Text> {qualityDetail.details.continuity?.actual_records || 0}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_missing_records')}</Text> {qualityDetail.details.continuity?.missing_records || 0}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_coverage_label')}</Text> {Math.round((qualityDetail.details.continuity?.coverage_ratio || 0) * 100)}%
                            </Col>
                          </Row>
                          {qualityDetail.details.continuity?.missing_time_ranges && qualityDetail.details.continuity.missing_time_ranges.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong>{t('dm_missing_ranges')}</Text>
                              <div className="mt-2" style={{ maxHeight: 200, overflow: 'auto' }}>
                                {qualityDetail.details.continuity.missing_time_ranges.map((range, index: number) => (
                                  <div key={index} className="mb-1 text-xs">
                                    <span className="qc-mono">{range.start}</span> ~ <span className="qc-mono">{range.end}</span>
                                    <Text type="secondary" className="ml-2">
                                      {t('dm_missing_rows', { n: range.count })}
                                    </Text>
                                  </div>
                                ))}
                              </div>
                            </>
                          )}
                        </Space>
                      ),
                    },
                    {
                      key: 'uniqueness',
                      label: t('dm_tab_uniqueness'),
                      children: (
                        <Space orientation="vertical" className="w-full">
                          <Row gutter={[16, 8]}>
                            <Col span={12}>
                              <Text strong>{t('dm_status_label')}</Text> {qualityDetail.details.uniqueness?.status === 'pass' ? <span className="qc-chip ok">{t('dm_q_pass')}</span> : <span className="qc-chip down">{t('dm_q_fail')}</span>}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_dup_records')}</Text> {qualityDetail.details.uniqueness?.duplicate_records || 0}
                            </Col>
                          </Row>
                          {qualityDetail.details.uniqueness?.duplicate_periods && qualityDetail.details.uniqueness.duplicate_periods.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong>{t('dm_dup_ranges')}</Text>
                              <div className="mt-2" style={{ maxHeight: 200, overflow: 'auto' }}>
                                {qualityDetail.details.uniqueness.duplicate_periods.map((interval: string, index: number) => (
                                  <span key={index} className="qc-chip quiet qc-mono mb-1">{interval}</span>
                                ))}
                              </div>
                            </>
                          )}
                          {qualityDetail.details.uniqueness?.duplicate_details && qualityDetail.details.uniqueness.duplicate_details.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong>{t('dm_dup_details')}</Text>
                              <div className="mt-2" style={{ maxHeight: 300, overflow: 'auto' }}>
                                {qualityDetail.details.uniqueness.duplicate_details.map((detail, index: number) => (
                                  <Card key={index} size="small" className="mb-2 qc-card">
                                    <Text strong>{t('dm_time_label', { key: detail.key })}</Text>
                                    <Text className="ml-2" type="secondary">({t('dm_dup_n', { n: detail.count })})</Text>
                                    <div className="mt-2">
                                      {(detail.records ?? []).map((record, rIndex: number) => (
                                        <div key={rIndex} className="mb-1 rounded bg-foreground/4 px-2 py-1 text-xs">
                                          <Text type="secondary">#{record.row_number}</Text>
                                          <Text className="ml-2">{t('dm_ohlc_o', { v: record.open })}</Text>
                                          <Text className="ml-2">{t('dm_ohlc_h', { v: record.high })}</Text>
                                          <Text className="ml-2">{t('dm_ohlc_l', { v: record.low })}</Text>
                                          <Text className="ml-2">{t('dm_ohlc_c', { v: record.close })}</Text>
                                          <Text className="ml-2">{t('dm_ohlc_v', { v: record.volume })}</Text>
                                        </div>
                                      ))}
                                    </div>
                                  </Card>
                                ))}
                              </div>
                            </>
                          )}
                        </Space>
                      ),
                    },
                    {
                      key: 'validity',
                      label: t('dm_tab_validity'),
                      children: (
                        <Space orientation="vertical" className="w-full">
                          <Row gutter={[16, 8]}>
                            <Col span={12}>
                              <Text strong>{t('dm_status_label')}</Text> {qualityDetail.details.validity?.status === 'pass' ? <span className="qc-chip ok">{t('dm_q_pass')}</span> : <span className="qc-chip down">{t('dm_q_fail')}</span>}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_invalid_total')}</Text> {qualityDetail.details.validity?.total_invalid_records || 0}
                            </Col>
                          </Row>
                          {qualityDetail.details.validity?.negative_prices && qualityDetail.details.validity.negative_prices.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_neg_prices')}</Text>
                              <Text type="secondary" className="ml-2">{t('dm_n_records', { n: qualityDetail.details.validity.negative_prices.length })}</Text>
                            </>
                          )}
                          {qualityDetail.details.validity?.negative_volumes && qualityDetail.details.validity.negative_volumes.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_neg_volumes')}</Text>
                              <Text type="secondary" className="ml-2">{t('dm_n_records', { n: qualityDetail.details.validity.negative_volumes.length })}</Text>
                            </>
                          )}
                          {qualityDetail.details.validity?.invalid_high_low && qualityDetail.details.validity.invalid_high_low.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_invalid_hl')}</Text>
                              <Text type="secondary" className="ml-2">{t('dm_n_records', { n: qualityDetail.details.validity.invalid_high_low.length })}</Text>
                            </>
                          )}
                          {qualityDetail.details.validity?.invalid_price_logic && qualityDetail.details.validity.invalid_price_logic.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_invalid_price_logic')}</Text>
                              <Text type="secondary" className="ml-2">{t('dm_n_records', { n: qualityDetail.details.validity.invalid_price_logic.length })}</Text>
                            </>
                          )}
                          {qualityDetail.details.validity?.abnormal_price_changes && qualityDetail.details.validity.abnormal_price_changes.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-warning)' }}>{t('dm_abnormal_change')}</Text>
                              <div className="mt-2" style={{ maxHeight: 200, overflow: 'auto' }}>
                                {qualityDetail.details.validity.abnormal_price_changes.map((item, index: number) => (
                                  <div key={index} className="mb-1 text-xs">
                                    <span className="qc-mono">{item.timestamp}</span>
                                    <Text type="secondary" className="ml-2">
                                      {t('dm_change_pct', { v: item.change_pct })}
                                    </Text>
                                  </div>
                                ))}
                              </div>
                            </>
                          )}
                          {qualityDetail.details.validity?.abnormal_volumes && qualityDetail.details.validity.abnormal_volumes.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-warning)' }}>{t('dm_abnormal_volume')}</Text>
                              <div className="mt-2" style={{ maxHeight: 200, overflow: 'auto' }}>
                                {qualityDetail.details.validity.abnormal_volumes.map((item, index: number) => (
                                  <div key={index} className="mb-1 text-xs">
                                    <span className="qc-mono">{item.timestamp}</span>
                                    <Text type="secondary" className="ml-2">
                                      {t('dm_volume_30d', { v: item.volume, avg: item.avg_30d_volume })}
                                    </Text>
                                  </div>
                                ))}
                              </div>
                            </>
                          )}
                          {qualityDetail.details.validity?.price_gaps && qualityDetail.details.validity.price_gaps.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-warning)' }}>{t('dm_price_gaps')}</Text>
                              <div className="mt-2" style={{ maxHeight: 200, overflow: 'auto' }}>
                                {qualityDetail.details.validity.price_gaps.map((item, index: number) => (
                                  <div key={index} className="mb-1 text-xs">
                                    <span className="qc-mono">{item.timestamp}</span>
                                    <Text type="secondary" className="ml-2">
                                      {t('dm_gap_pct', { v: item.gap_pct })}
                                    </Text>
                                  </div>
                                ))}
                              </div>
                            </>
                          )}
                        </Space>
                      ),
                    },
                    {
                      key: 'consistency',
                      label: t('dm_tab_consistency'),
                      children: (
                        <Space orientation="vertical" className="w-full">
                          <Row gutter={[16, 8]}>
                            <Col span={12}>
                              <Text strong>{t('dm_status_label')}</Text> {qualityDetail.details.consistency?.status === 'pass' ? <span className="qc-chip ok">{t('dm_q_pass')}</span> : <span className="qc-chip down">{t('dm_q_fail')}</span>}
                            </Col>
                          </Row>
                          {qualityDetail.details.consistency?.time_format_issues && qualityDetail.details.consistency.time_format_issues.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_time_format_issues')}</Text>
                              <div className="mt-2">
                                {qualityDetail.details.consistency.time_format_issues.map((issue: string, index: number) => (
                                  <div key={index} className="mb-1">
                                    <span className="qc-chip down qc-mono">{issue}</span>
                                  </div>
                                ))}
                              </div>
                            </>
                          )}
                          {qualityDetail.details.consistency?.duplicate_codes && qualityDetail.details.consistency.duplicate_codes.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_dup_codes')}</Text>
                              <div className="mt-2">
                                {qualityDetail.details.consistency.duplicate_codes.map((code: string, index: number) => (
                                  <span key={index} className="qc-chip down qc-mono mb-1">{code}</span>
                                ))}
                              </div>
                            </>
                          )}
                          {qualityDetail.details.consistency?.code_name_mismatches && qualityDetail.details.consistency.code_name_mismatches.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_code_name_mismatch')}</Text>
                              <div className="mt-2">
                                {qualityDetail.details.consistency.code_name_mismatches.map((mismatch: string, index: number) => (
                                  <span key={index} className="qc-chip warn qc-mono mb-1">{mismatch}</span>
                                ))}
                              </div>
                            </>
                          )}
                          {qualityDetail.details.consistency?.inconsistent_adj_factors && qualityDetail.details.consistency.inconsistent_adj_factors.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_adj_factor_mismatch')}</Text>
                              <div className="mt-2">
                                {qualityDetail.details.consistency.inconsistent_adj_factors.map((issue: string, index: number) => (
                                  <span key={index} className="qc-chip warn qc-mono mb-1">{issue}</span>
                                ))}
                              </div>
                            </>
                          )}
                        </Space>
                      ),
                    },
                    {
                      key: 'logic',
                      label: t('dm_tab_logic'),
                      children: (
                        <Space orientation="vertical" className="w-full">
                          <Row gutter={[16, 8]}>
                            <Col span={12}>
                              <Text strong>{t('dm_status_label')}</Text> {qualityDetail.details.logic?.status === 'pass' ? <span className="qc-chip ok">{t('dm_q_pass')}</span> : <span className="qc-chip down">{t('dm_q_fail')}</span>}
                            </Col>
                          </Row>
                          {qualityDetail.details.logic?.trading_time_issues && qualityDetail.details.logic.trading_time_issues.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_trading_time_issues')}</Text>
                              <div className="mt-2">
                                {qualityDetail.details.logic.trading_time_issues.map((issue: string, index: number) => (
                                  <span key={index} className="qc-chip down qc-mono mb-1">{issue}</span>
                                ))}
                              </div>
                            </>
                          )}
                          {qualityDetail.details.logic?.suspension_issues && qualityDetail.details.logic.suspension_issues.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_suspension_issues')}</Text>
                              <div className="mt-2">
                                {qualityDetail.details.logic.suspension_issues.map((issue: string, index: number) => (
                                  <span key={index} className="qc-chip warn qc-mono mb-1">{issue}</span>
                                ))}
                              </div>
                            </>
                          )}
                          {qualityDetail.details.logic?.price_limit_issues && qualityDetail.details.logic.price_limit_issues.length > 0 && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Text strong style={{ color: 'var(--qc-error)' }}>{t('dm_price_limit_issues')}</Text>
                              <div className="mt-2">
                                {qualityDetail.details.logic.price_limit_issues.map((issue: string, index: number) => (
                                  <span key={index} className="qc-chip down qc-mono mb-1">{issue}</span>
                                ))}
                              </div>
                            </>
                          )}
                        </Space>
                      ),
                    },
                    {
                      key: 'coverage',
                      label: t('dm_tab_coverage'),
                      children: (
                        <Space orientation="vertical" className="w-full">
                          <Row gutter={[16, 8]}>
                            <Col span={12}>
                              <Text strong>{t('dm_status_label')}</Text> {qualityDetail.details.coverage?.status === 'pass' ? <span className="qc-chip ok">{t('dm_q_pass')}</span> : <span className="qc-chip down">{t('dm_q_fail')}</span>}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_data_start_date')}</Text> {qualityDetail.details.coverage?.data_start_date || '-'}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_data_end_date')}</Text> {qualityDetail.details.coverage?.data_end_date || '-'}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_expected_start')}</Text> {qualityDetail.details.coverage?.expected_start_date || '-'}
                            </Col>
                            <Col span={12}>
                              <Text strong>{t('dm_expected_end')}</Text> {qualityDetail.details.coverage?.expected_end_date || '-'}
                            </Col>
                          </Row>
                          {qualityDetail.details.coverage?.missing_historical_data && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Alert
                                title={t('dm_missing_history_t')}
                                description={t('dm_missing_history_d', { n: qualityDetail.details.coverage?.historical_gap_days || 0 })}
                                type="warning"
                                showIcon
                              />
                            </>
                          )}
                          {qualityDetail.details.coverage?.missing_future_data && (
                            <>
                              <Divider style={{ margin: 'var(--spacing-qc-3) 0' }} />
                              <Alert
                                title={t('dm_missing_future_t')}
                                description={t('dm_missing_future_d', { n: qualityDetail.details.coverage?.future_gap_days || 0 })}
                                type="warning"
                                showIcon
                              />
                            </>
                          )}
                        </Space>
                      ),
                    },
                  ]}
                />
              )}
            </Space>
          ) : (
            <QcEmpty
              icon={<BarChartOutlined />}
              title={t('dm_empty_pick_check')}
              description={t('dm_quality_empty_desc')}
            />
          )}
        </Card>
      </Col>
    </Row>
  );


  return (
    <>
      {renderQuality()}
      {renderCleanDataModal()}
    </>
  );
}
