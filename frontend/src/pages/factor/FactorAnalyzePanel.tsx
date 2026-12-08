/**
 * 右栏「分析」页签：锁定左栏选中因子，参数表单 + 异步分析 + 结果展示。
 * - 后端对每次成功分析强制自动留痕（无开关、无感知），不再提供手动保存按钮；
 * - 分析成功后回调 onAnalyzed，由容器刷新左栏 last_metrics / 快照数。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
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
import { LineChartOutlined } from '@ant-design/icons';
import dayjs, { type Dayjs } from 'dayjs';
import type {
  FactorAnalyzeParams,
  FactorAnalyzeResult,
  FactorCatalogItem,
} from '@/api/factor';
import InstrumentSelect from '@/components/InstrumentSelect';
import MarketSelectionFields from '@/market/MarketSelectionFields';
import { getMarketEntry } from '@/market/selection';
import { useMarketCatalog } from '@/market/useMarketCatalog';
import type { AssetClass, InstrumentClass } from '@/market/types';
import { useFactorJob } from '@/hooks/useFactorJob';
import FactorResultView from './FactorResultView';
import { parseMissingDataMsg, useFactorDataGuard } from './useFactorDataGuard';
import { QcEmpty } from '@/components/ui/DataTable';
import { SYSTEM_CONFIG } from '@/pages/data/dataConfig';

const { RangePicker } = DatePicker;

interface FormValues {
  factor_name: string;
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
  /** 仅表单文本态，不进入 factor 参数对象；提交时解析为 horizons */
  horizonsText?: string;
  costBps: number;
}

const errMsg = (e: unknown) => (e as Error)?.message || '分析失败';

/**
 * 解析 horizons 文本：trim 后按中英文逗号分隔。空字符串 → null（后端默认 [1,2,3,5,10]）；
 * 每项必须是 1-120 整数、最多 20 个，否则返回错误信息（与后端校验一致）。
 */
const parseHorizons = (text: string | undefined): number[] | null | string => {
  const tx = (text ?? '').trim();
  if (!tx) return null;
  const parts = tx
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

interface Props {
  factor: FactorCatalogItem;
  onAnalyzed?: () => void;
}

const FactorAnalyzePanel: React.FC<Props> = ({ factor, onAnalyzed }) => {
  const { t } = useTranslation();
  const { message } = AntApp.useApp();
  const [form] = Form.useForm<FormValues>();
  const [result, setResult] = useState<FactorAnalyzeResult | null>(null);
  const [, setLastParams] = useState<FactorAnalyzeParams | null>(null);
  const { run: runJob, status: jobStatus, loading: jobLoading } =
    useFactorJob<FactorAnalyzeResult>();
  // 市场三元组决定标的候选与 candle_type；改市场即作废旧标的，避免旧身份残留
  const assetClass = Form.useWatch('asset_class', form) as AssetClass | undefined;
  const venue = Form.useWatch('venue', form) as string | undefined;
  const instrumentClass = Form.useWatch('instrument_class', form) as InstrumentClass | undefined;
  const candleType: 'spot' | 'future' = instrumentClass === 'swap' ? 'future' : 'spot';
  const { catalog } = useMarketCatalog();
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
  // 缺数据守卫：下载完成后用保存的参数直接续跑（不重跑预检，避免死循环）
  const pendingParamsRef = useRef<FactorAnalyzeParams | null>(null);
  const doRunRef = useRef<(p: FactorAnalyzeParams) => void>(() => {});
  const { guardModal, ensureData, openFromError } = useFactorDataGuard({
    onContinue: () => {
      const p = pendingParamsRef.current;
      if (p) void doRunRef.current(p);
    },
    market: assetClass && venue ? { assetClass, venue } : undefined,
  });

  // 因子由左栏锁定：挂载即写入表单（组件在容器内按 factor.name 加 key，切因子整体重挂载）
  useEffect(() => {
    form.setFieldsValue({ factor_name: factor.name });
  }, [factor.name, form]);

  const doRun = useCallback(
    async (params: FactorAnalyzeParams) => {
      try {
        await runJob(
          'analyze',
          params,
          (r) => {
            setResult(r);
            setLastParams(params);
            // 静默：不弹"已留痕"，仅刷新目录让快照数/最近指标自然变化
            onAnalyzed?.();
          },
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
          },
        );
      } catch (err) {
        message.error(errMsg(err));
      }
    },
    [runJob, onAnalyzed, message, form, openFromError, candleType],
  );
  // 保持 ref 指向最新 doRun（onContinue 由守卫在下载完成后异步触发）
  useEffect(() => {
    doRunRef.current = doRun;
  });

  const run = useCallback(async () => {
    const v = await form.validateFields();
    const horizons = parseHorizons(v.horizonsText);
    if (typeof horizons === 'string') {
      message.error(horizons);
      return;
    }
    const [s, e] = v.range ?? [];
    const params: FactorAnalyzeParams = {
      factor_name: v.factor_name,
      instruments: v.instruments,
      interval: v.interval,
      candle_type: candleType,
      start_time: s ? dayjs(s).format('YYYY-MM-DD') : null,
      end_time: e ? dayjs(e).format('YYYY-MM-DD') : null,
      method: v.method,
      n_groups: v.n_groups,
      window: v.window,
      forward: v.forward,
      horizons,
      cost_bps: v.costBps ?? 0,
    };
    pendingParamsRef.current = params;
    // 缺本地数据先弹窗下载；返回 false 表示已弹窗，下载完成后自动续跑
    const ok = await ensureData(v.instruments, [v.interval], v.range ?? null, candleType);
    if (!ok) return;
    await doRun(params);
  }, [form, message, ensureData, doRun, candleType]);

  return (
    <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
      <Card className="qc-card" title={t('factor_wb_card_params') || '分析参数'}>
        {/* inline 表单项换行后默认无垂直间距，用 rowGap 补到 middle 档 16px */}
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
          <Form.Item name="factor_name" label={t('factor_wb_form_factor') || '因子'}>
            <Select
              disabled
              style={{ width: 220 }}
              options={[{ value: factor.name, label: `${factor.label} (${factor.name})` }]}
            />
          </Form.Item>
          <Form.Item
            name="instruments"
            label={t('factor_wb_form_instruments') || '标的'}
            rules={[{ required: true, message: t('factor_wb_form_instruments_req') || '请选择标的' }]}
          >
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
            <RangePicker />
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
            extra={t('factor_wb_form_cost_hint') || '单边费率基点，10bp=0.1%；用于分位组合费后净值'}
          >
            <InputNumber min={0} max={1000} step={1} precision={0} style={{ width: 110 }} />
          </Form.Item>
          <Form.Item>
            <Button type="primary" icon={<LineChartOutlined />} loading={jobLoading} onClick={run}>
              {t('factor_wb_form_run') || '开始分析'}
            </Button>
          </Form.Item>
        </Form>
        <p style={{ color: 'var(--qc-text-tertiary)', fontSize: 12, marginTop: 8, marginBottom: 0 }}>
          {t('factor_wb_form_hint') ||
            '滚动窗 / 前瞻 / 衰减滞后单位均为 K 线根数；财务因子无数据来源，不在可选列表'}
        </p>
      </Card>

      {jobLoading && <Card loading className="qc-card" />}
      {jobLoading && jobStatus && (
        <Card size="small" className="qc-card">
          <Flex gap="middle" align="center">
            <Progress type="circle" size={48} percent={Math.round(jobStatus.progress)} status="active" />
            <span>{jobStatus.message || t('factor_wb_queueing') || 'Queueing…'}</span>
          </Flex>
        </Card>
      )}
      {!jobLoading && !result && (
        <Card className="qc-card">
          {/* §6.13 空态原语（与对比 Tab / 快照 Tab 的 QcEmpty 同源） */}
          <QcEmpty title={t('factor_wb_empty_hint') || '选择参数后点击「开始分析」'} />
        </Card>
      )}

      {!jobLoading && result && (
        <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
          <FactorResultView result={result} />
        </Space>
      )}

      {guardModal}
    </Space>
  );
};

export default FactorAnalyzePanel;
