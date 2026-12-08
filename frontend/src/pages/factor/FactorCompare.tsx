import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  App as AntApp,
  Button,
  Card,
  DatePicker,
  Flex,
  Form,
  Input,
  InputNumber,
  Progress,
  Select,
  Space,
} from 'antd';
import { SwapOutlined } from '@ant-design/icons';
import dayjs, { type Dayjs } from 'dayjs';
import { useSearchParams } from 'react-router-dom';
import type { EChartsOption } from 'echarts';
import type { TableProps } from 'antd';
import EChart from '@/components/EChart';
import DataTable, { QcEmpty } from '@/components/ui/DataTable';
import InstrumentSelect from '@/components/InstrumentSelect';
import MarketSelectionFields from '@/market/MarketSelectionFields';
import { getMarketEntry } from '@/market/selection';
import { useMarketCatalog } from '@/market/useMarketCatalog';
import type { AssetClass, InstrumentClass } from '@/market/types';
import { buildCryptoInstrumentId } from '@/utils/instrumentId';
import {
  factorApi,
  type FactorCompareParams,
  type FactorCompareResult,
  type FactorCompareRow,
  type FactorDetail,
} from '@/api/factor';
import { useFactorJob } from '@/hooks/useFactorJob';
import { useQuantColors } from '@/utils/colors';
import { SYSTEM_CONFIG } from '@/pages/data/dataConfig';
import { parseMissingDataMsg, useFactorDataGuard } from './useFactorDataGuard';

const { RangePicker } = DatePicker;

interface FormValues {
  factor_names: string[];
  /** 完整 instrument_id 列表（SYMBOL.VENUE） */
  instruments: string[];
  asset_class?: AssetClass;
  venue?: string;
  instrument_class?: InstrumentClass;
  interval: string;
  range?: [Dayjs, Dayjs] | null;
  method: 'spearman' | 'pearson';
  n_groups: number;
  window: number;
  forward: number;
  /** 仅表单文本态，不进入 factor 参数对象；提交时解析为 horizons（多因子共用） */
  horizonsText?: string;
  costBps: number;
  /** FDR 校正方法；undefined = 不传（后端用全局配置 factor.fdr.method，缺省 bh） */
  fdrMethod?: 'none' | 'bh' | 'by';
}

const errMsg = (e: unknown) => (e as Error)?.message || '对比失败';

/**
 * 解析 horizons 文本：trim 后按中英文逗号分隔，逐项过滤空白。
 * 空字符串 → null（不传，后端用默认 [1,2,3,5,10]）；
 * 每项必须是 1-120 的整数、最多 20 个，否则返回错误信息（与后端校验一致）。
 */
const parseHorizons = (text: string | undefined): number[] | null | string => {
  const t = (text ?? '').trim();
  if (!t) return null;
  const parts = t
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (!parts.length) return null;
  if (parts.length > 20) return '衰减滞后最多 20 个';
  const hs: number[] = [];
  for (const p of parts) {
    if (!/^\d+$/.test(p)) return `衰减滞后必须是整数：${p}`;
    const n = Number(p);
    if (n < 1 || n > 120) return `衰减滞后必须是 1-120 的整数：${p}`;
    hs.push(n);
  }
  return hs;
};

const fmt = (v: number | null | undefined, digits: number) =>
  v == null ? '—' : v.toFixed(digits);

const FactorCompare: React.FC = () => {
  const qc = useQuantColors();
  const { t } = useTranslation();
  const { message } = AntApp.useApp();
  const [form] = Form.useForm<FormValues>();
  const [factors, setFactors] = useState<FactorDetail[]>([]);
  const [result, setResult] = useState<FactorCompareResult | null>(null);
  const { run: runJob, status: jobStatus, loading: jobLoading } =
    useFactorJob<FactorCompareResult>();
  // 市场三元组决定标的候选与 candle_type；改市场即作废旧标的，避免旧身份残留
  const assetClass = Form.useWatch('asset_class', form) as AssetClass | undefined;
  const venue = Form.useWatch('venue', form) as string | undefined;
  const instrumentClass = Form.useWatch('instrument_class', form) as InstrumentClass | undefined;
  const candleType: 'spot' | 'future' = instrumentClass === 'swap' ? 'future' : 'spot';
  const { catalog } = useMarketCatalog();
  const [searchParams, setSearchParams] = useSearchParams();
  // 缺数据守卫：下载完成后用保存的参数直接续跑（不重跑预检，避免死循环）
  const pendingParamsRef = useRef<FactorCompareParams | null>(null);
  const doRunRef = useRef<(p: FactorCompareParams) => void>(() => {});
  const { guardModal, ensureData, openFromError } = useFactorDataGuard({
    onContinue: () => {
      const p = pendingParamsRef.current;
      if (p) void doRunRef.current(p);
    },
    market: assetClass && venue ? { assetClass, venue } : undefined,
  });

  useEffect(() => {
    factorApi
      .listDetail()
      .then((r) => setFactors(r.factors.filter((f) => f.supported)))
      .catch(() => undefined);
  }, []);

  // 工作台/其他页联动预选：?factors=A,B&syms=...&interval=...（只预填，不自动执行）
  const prefilledRef = useRef(false);
  useEffect(() => {
    if (!factors.length || prefilledRef.current) return;
    // syms 是 raw 口径，等市场三元组就绪后按当前 Venue/类别显式拼完整 ID
    if (!venue || !instrumentClass) return;
    const names = (searchParams.get('factors') ?? '')
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
      .filter((n) => factors.some((f) => f.name === n));
    if (!names.length) return;
    const syms = (searchParams.get('syms') ?? '')
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
      .map((raw) => {
        try {
          return buildCryptoInstrumentId(
            raw,
            venue,
            instrumentClass === 'swap' ? 'swap' : 'spot',
          );
        } catch {
          return null;
        }
      })
      .filter((id): id is string => Boolean(id));
    const interval = searchParams.get('interval') ?? undefined;
    prefilledRef.current = true;
    form.setFieldsValue({
      factor_names: names,
      instruments: syms,
      ...(interval ? { interval } : {}),
    });
    const next = new URLSearchParams(searchParams);
    ['factors', 'syms', 'interval'].forEach((k) => next.delete(k));
    next.set('tab', 'compare');
    setSearchParams(next, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [factors, venue, instrumentClass]);

  // 周期选项取市场目录里该三元组的 intervals（不再按本地逐品种交集猜，缺数据交给守卫）
  const intervalOptions = useMemo(() => {
    const entry = getMarketEntry(catalog ?? undefined, 'research', {
      assetClass,
      venue,
      instrumentClass,
    });
    const intervals = entry?.intervals?.length ? entry.intervals : ['1h'];
    return intervals.map((v) => ({ value: v, label: v }));
  }, [catalog, assetClass, venue, instrumentClass]);

  const doRun = async (params: FactorCompareParams) => {
    try {
      await runJob(
        'compare',
        params,
        setResult,
        (msg) => {
          // 缺数据报错不直接弹原文：解析品种/周期进同一下载弹窗；其余照旧
          const miss = parseMissingDataMsg(msg);
          if (miss) {
            void openFromError(
              miss,
              form.getFieldValue('instruments') ?? [],
              [form.getFieldValue('interval') ?? miss.interval],
              form.getFieldValue('range'),
              candleType,
            );
            return;
          }
          message.error(msg);
          setResult(null);
        },
      );
    } catch (err) {
      // 提交阶段同步 rejection（如 422/网络失败）
      setResult(null);
      message.error(errMsg(err));
    }
  };
  // 保持 ref 指向最新 doRun（onContinue 由守卫在下载完成后异步触发）
  useEffect(() => {
    doRunRef.current = doRun;
  });

  const run = async () => {
    const v = await form.validateFields();
    const horizons = parseHorizons(v.horizonsText);
    if (typeof horizons === 'string') {
      message.error(horizons);
      return;
    }
    const [s, e] = v.range ?? [];
    const params: FactorCompareParams = {
      factor_names: v.factor_names,
      instruments: v.instruments,
      interval: v.interval,
      candle_type: candleType,
      start_time: s ? dayjs(s).format('YYYY-MM-DD HH:mm:ss') : null,
      end_time: e ? dayjs(e).format('YYYY-MM-DD HH:mm:ss') : null,
      method: v.method,
      n_groups: v.n_groups,
      window: v.window,
      forward: v.forward,
      horizons,
      cost_bps: v.costBps ?? 0,
      fdr_method: v.fdrMethod ?? null,
    };
    pendingParamsRef.current = params;
    // 缺本地数据先弹窗下载；返回 false 表示已弹窗，下载完成后自动续跑
    const ok = await ensureData(v.instruments, [v.interval], v.range ?? null, candleType);
    if (!ok) return;
    await doRun(params);
  };

  const columns: TableProps<FactorCompareRow>['columns'] = [
    {
      title: t('factor_cmp_col_label') || '因子',
      dataIndex: 'factor_name',
      key: 'factor_name',
      fixed: 'left',
      render: (_, row) => (
        <div>
          <div>{row.label}</div>
          <div style={{ color: qc.chartMark, fontSize: 12 }}>{row.factor_name}</div>
        </div>
      ),
    },
    {
      title: `${t('factor_stat_coverage') || '覆盖率'}%`,
      dataIndex: 'coverage',
      key: 'coverage',
      align: 'right',
      render: (v: number | null) => (v == null ? '—' : `${(v * 100).toFixed(1)}%`),
    },
    {
      title: t('factor_stat_turnover') || '换手率',
      dataIndex: 'turnover',
      key: 'turnover',
      align: 'right',
      render: (v: number | null) => fmt(v, 4),
    },
    {
      title: t('factor_cmp_col_ic_mean') || 'IC均值',
      dataIndex: 'ic_mean',
      key: 'ic_mean',
      align: 'right',
      render: (v: number | null) => fmt(v, 3),
    },
    {
      title: t('factor_cmp_col_ic_ir') || 'ICIR',
      dataIndex: 'ic_ir',
      key: 'ic_ir',
      align: 'right',
      render: (v: number | null) => fmt(v, 3),
    },
    {
      title: t('factor_stat_ann_ir') || '年化IR',
      dataIndex: 'annualized_ir',
      key: 'annualized_ir',
      align: 'right',
      render: (v: number | null) =>
        v == null ? (
          '—'
        ) : (
          <span style={{ color: v >= 0 ? qc.positive : qc.negative }}>{v.toFixed(2)}</span>
        ),
    },
    {
      title: t('factor_stat_tstat') || 't-stat',
      dataIndex: 't_stat',
      key: 't_stat',
      align: 'right',
      render: (v: number | null) => fmt(v, 2),
    },
    {
      title: t('factor_stat_nw_tstat') || 'NW t',
      dataIndex: 'nw_t_stat',
      key: 'nw_t_stat',
      align: 'right',
      render: (v: number | null) => fmt(v, 2),
    },
    {
      title: t('factor_cmp_col_fdr_bh') || 'FDR q(BH)',
      dataIndex: 'p_bh',
      key: 'p_bh',
      align: 'right',
      // q 值升序 = 校正后越显著排越前（P1-06 验收：可按 q 排序）
      sorter: (a, b) => (a.p_bh ?? 2) - (b.p_bh ?? 2),
      render: (v: number | null) => fmt(v, 3),
    },
    {
      title: t('factor_cmp_col_fdr_by') || 'FDR q(BY)',
      dataIndex: 'p_by',
      key: 'p_by',
      align: 'right',
      sorter: (a, b) => (a.p_by ?? 2) - (b.p_by ?? 2),
      render: (v: number | null) => fmt(v, 3),
    },
    {
      title: t('factor_cmp_col_fdr_sig') || 'FDR通过',
      dataIndex: 'significant_bh',
      key: 'significant_bh',
      align: 'center',
      render: (v: boolean | null) =>
        v == null ? (
          <span className="qc-cell-none">—</span>
        ) : v ? (
          <span className="qc-chip ok">{t('factor_cmp_fdr_pass') || '通过'}</span>
        ) : (
          <span className="qc-chip quiet">{t('factor_cmp_fdr_fail') || '未通过'}</span>
        ),
    },
    {
      title: t('factor_cmp_col_ic_pos') || 'IC胜率',
      dataIndex: 'ic_positive_rate',
      key: 'ic_positive_rate',
      align: 'right',
      render: (v: number | null) => (v == null ? '—' : `${(v * 100).toFixed(1)}%`),
    },
    {
      title: t('factor_cmp_col_ls_ret') || '多空收益',
      dataIndex: 'long_short_return',
      key: 'long_short_return',
      align: 'right',
      render: (v: number | null) => fmt(v, 4),
    },
    {
      title: t('factor_cmp_col_monotonicity') || '单调性',
      dataIndex: 'monotonicity_spearman',
      key: 'monotonicity_spearman',
      align: 'right',
      render: (v: number | null) => fmt(v, 3),
    },
    {
      title: t('factor_cmp_col_stability') || '稳定性',
      dataIndex: 'stability_autocorr',
      key: 'stability_autocorr',
      align: 'right',
      render: (v: number | null) => fmt(v, 3),
    },
    {
      title: t('factor_wb_form_groups') || '组数',
      dataIndex: 'n_groups',
      key: 'n_groups',
      align: 'right',
    },
    {
      title: t('factor_snap_col_samples') || '样本数',
      dataIndex: 'bar_count',
      key: 'bar_count',
      align: 'right',
    },
  ];

  // ponytail: 离散折线用统一的 chartSeries 调色板，避免语义色撞色
  const linePalette = qc.chartSeries;

  const icOption = useMemo<EChartsOption>(() => {
    if (!result) return {};
    const rows = result.factors;
    return {
      tooltip: { trigger: 'axis' },
      legend: { data: rows.map((r) => r.label || r.factor_name) },
      grid: { left: '3%', right: '4%', containLabel: true },
      xAxis: {
        type: 'category',
        data: result.ic_series.dates,
        axisLabel: { color: qc.chartMark },
      },
      yAxis: { type: 'value', axisLabel: { color: qc.chartMark } },
      dataZoom: [{ type: 'inside' }, { type: 'slider', height: 20, bottom: 4 }],
      series: rows.map((r, i) => ({
        name: r.label || r.factor_name,
        type: 'line',
        showSymbol: false,
        // null 自动断线
        data: result.ic_series.series[r.factor_name] ?? [],
        itemStyle: { color: linePalette[i % linePalette.length] },
      })),
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [result, qc]);

  return (
    <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
      <Card className="qc-card" title={t('factor_wb_card_params') || '对比参数'}>
        {/* inline 表单项换行后默认无垂直间距，用 flex rowGap 补到 middle 档 */}
        <Form<FormValues>
          form={form}
          layout="inline"
          style={{ rowGap: 16 }}
          initialValues={{
            // 市场三元组给系统默认交易所 + 现货：与改造前的「Binance 现货」口径一致
            asset_class: 'crypto',
            venue: SYSTEM_CONFIG.exchange.toUpperCase(),
            instrument_class: 'spot',
            method: 'spearman',
            n_groups: 5,
            window: 20,
            forward: 1,
            interval: '1h',
            costBps: 0,
          }}
        >
          {/* 市场三元组用 row 排布独占一行；改交易所/类别会作废已选标的 */}
          <div style={{ flexBasis: '100%', marginBottom: 4 }}>
            <MarketSelectionFields
              feature="research"
              layout="row"
              onSelectionChange={(_selection, reason) => {
                if (reason === 'user') form.setFieldValue('instruments', undefined);
              }}
            />
          </div>
          <Form.Item
            name="factor_names"
            label={t('factor_wb_form_factor') || '因子'}
            rules={[
              {
                validator: (_, value: string[] | undefined) =>
                  value && value.length >= 2 && value.length <= 5
                    ? Promise.resolve()
                    : Promise.reject(
                        new Error(t('factor_cmp_req_range') || '请选择 2-5 个因子'),
                      ),
              },
            ]}
          >
            <Select
              mode="multiple"
              showSearch
              optionFilterProp="label"
              style={{ minWidth: 280 }}
              placeholder={t('factor_cmp_ph_factors') || '选择 2-5 个因子'}
              options={factors.map((f) => ({
                value: f.name,
                label: `${f.label} (${f.name})`,
              }))}
            />
          </Form.Item>
          <Form.Item
            name="instruments"
            label={t('factor_wb_form_instruments') || '标的'}
            rules={[
              {
                required: true,
                message: t('factor_wb_form_instruments_req') || '选择标的',
              },
            ]}
          >
            {/* 统一标的身份下拉：value 是完整 SYMBOL.VENUE，raw 只在数据边界出现 */}
            <InstrumentSelect
              mode="multiple"
              assetClass={assetClass ?? 'crypto'}
              venue={venue}
              instrumentClass={instrumentClass}
              style={{ minWidth: 220 }}
              placeholder={t('factor_wb_form_instruments_ph') || '选择标的'}
              query={
                venue
                  ? { exchange: venue, type: instrumentClass === 'swap' ? 'future' : 'spot' }
                  : undefined
              }
            />
          </Form.Item>
          <Form.Item name="interval" label={t('factor_wb_form_interval') || '周期'}>
            <Select style={{ width: 90 }} options={intervalOptions} />
          </Form.Item>
          <Form.Item name="range" label={t('factor_wb_form_range') || '时间范围'}>
            <RangePicker showTime format="YYYY-MM-DD HH:mm:ss" />
          </Form.Item>
          <Form.Item name="method" label={t('factor_wb_form_method') || 'IC方法'}>
            <Select
              style={{ width: 130 }}
              options={[
                { value: 'spearman', label: t('factor_wb_method_spearman') || 'Spearman' },
                { value: 'pearson', label: t('factor_wb_method_pearson') || 'Pearson' },
              ]}
            />
          </Form.Item>
          <Form.Item name="n_groups" label={t('factor_wb_form_groups') || '分组数'}>
            <InputNumber min={2} max={10} />
          </Form.Item>
          <Form.Item name="window" label={t('factor_wb_form_window') || '滚动窗'}>
            <InputNumber min={5} max={252} />
          </Form.Item>
          <Form.Item name="forward" label={t('factor_wb_form_forward') || '前瞻(根)'}>
            <InputNumber min={1} max={120} />
          </Form.Item>
          <Form.Item name="horizonsText" label={t('factor_wb_form_decay') || '衰减滞后'}>
            <Input
              placeholder={t('factor_wb_form_decay_ph') || '1,2,3,5,10（留空用默认）'}
              allowClear
              style={{ width: 210 }}
            />
          </Form.Item>
          <Form.Item
            name="costBps"
            label={t('factor_wb_form_cost') || '单边成本(bp)'}
            extra={
              t('factor_cmp_form_cost_hint') ||
              '单边费率基点，10bp=0.1%；对所有对比因子生效'
            }
          >
            <InputNumber min={0} max={1000} step={1} precision={0} style={{ width: 110 }} />
          </Form.Item>
          <Form.Item
            name="fdrMethod"
            label={t('factor_cmp_form_fdr') || 'FDR校正'}
            extra={
              t('factor_cmp_form_fdr_hint') ||
              '多重检验假发现率校正；缺省用全局配置（BH）'
            }
          >
            <Select
              allowClear
              placeholder={t('factor_cmp_form_fdr_ph') || '全局默认'}
              style={{ width: 130 }}
              options={[
                { value: 'bh', label: t('factor_cmp_fdr_bh_opt') || 'BH' },
                { value: 'by', label: t('factor_cmp_fdr_by_opt') || 'BY' },
                { value: 'none', label: t('factor_cmp_fdr_none_opt') || '不校正' },
              ]}
            />
          </Form.Item>
          <Form.Item>
            <Button type="primary" icon={<SwapOutlined />} loading={jobLoading} onClick={run}>
              {t('factor_cmp_run') || '开始对比'}
            </Button>
          </Form.Item>
        </Form>
        <p style={{ color: 'var(--qc-text-tertiary)', fontSize: 12, marginTop: 8, marginBottom: 0 }}>
          {t('factor_cmp_form_hint') ||
            '2-5 个可计算因子共用一组参数横向对比；滚动窗 / 前瞻 / 衰减滞后单位均为 K 线根数。'}
        </p>
      </Card>

      {jobLoading && <Card loading className="qc-card" />}
      {jobLoading && jobStatus && (
        <Card size="small" className="qc-card">
          <Flex gap="middle" align="center">
            <Progress
              type="circle"
              size={48}
              percent={Math.round(jobStatus.progress)}
              status="active"
            />
            <span>{jobStatus.message || t('factor_wb_queueing') || 'Queueing…'}</span>
          </Flex>
        </Card>
      )}
      {!jobLoading && !result && (
        <Card className="qc-card">
          <QcEmpty title={t('factor_cmp_empty_hint') || '选择 2-5 个因子后点击「开始对比」'} />
        </Card>
      )}

      {!jobLoading && result && (
        <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
          <Card className="qc-card" title={t('factor_cmp_card_metrics') || '指标对比'}>
            <DataTable<FactorCompareRow>
              rowKey="factor_name"
              columns={columns}
              dataSource={result.factors}
              pagination={false}
              scroll={{ x: 'max-content' }}
            />
          </Card>
          <Card className="qc-card" title={t('factor_cmp_card_ic_ts') || 'IC 时序叠加'}>
            <EChart option={icOption} style={{ height: 360 }} opts={{ renderer: 'svg' }} />
          </Card>
        </Space>
      )}

      {guardModal}
    </Space>
  );
};

export default FactorCompare;
