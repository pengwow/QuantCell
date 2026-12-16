import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Alert, App, Button, Card, DatePicker, Flex, Form, Space, Table } from 'antd';
import type { TableProps } from 'antd';
import { CloudDownloadOutlined, ReloadOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { Task } from '@/types/data';
import InstrumentSelect from '@/components/InstrumentSelect';
import { ASSET_CLASS_BY_KEY } from '../assetCatalog';

const { RangePicker } = DatePicker;

const TASK_POLL_MS = 2000;
/** 后端 limit 上限 1000；期货目录按页拼到 1000 条，超出再让目录接口出分页（本页只做下拉） */
const CATALOG_PAGE = 1000;
const CATALOG_MAX = 5000;

function statusChipClass(status: string) {
  if (status === 'completed') return 'ok';
  if (status === 'running') return 'info';
  if (status === 'failed') return 'down';
  return 'quiet';
}

function statusLabelKey(status: string) {
  if (status === 'running') return 'dm_st_running';
  if (status === 'completed') return 'dm_st_completed';
  if (status === 'failed') return 'dm_st_failed';
  if (status === 'canceled') return 'dm_st_canceled';
  return 'dm_st_pending';
}

/**
 * 期货「数据采集」页签：
 * - 走统一采集入口 `POST /data/download`（`data_type=kline` + `interval=1d` + 必带日期区间），
 *   asset_class 由后端按 `instrument_ids`（`rb2605.SHFE` 形状）反解，任务类型 `download_futures`；
 * - 标的来自 `futures_instruments` 目录（`GET /data/instruments?asset_class=futures`），
 *   不在前端拼 raw symbol / venue；
 * - 下方任务表只列 `download_futures`，运行中可协作式停止，失败/完成可原样重跑；
 * - 只有日线：持仓量 / 基差 / 仓单未接，页脚如实说明；
 * - 六所（CFFEX/SHFE/DCE/CZCE/INE/GFEX）胶囊只做目录过滤，标的仍是目录完整 ID。
 */
export default function FuturesCollectionPane() {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const [form] = Form.useForm();
  const [submitting, setSubmitting] = useState(false);
  const [currentTaskId, setCurrentTaskId] = useState<string | null>(null);
  const [currentTask, setCurrentTask] = useState<Task | null>(null);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [tasksLoading, setTasksLoading] = useState(false);
  const [instruments, setInstruments] = useState<string[]>([]);
  const [venue, setVenue] = useState<string>('all');
  const pollTimer = useRef<number | null>(null);

  const rules = ASSET_CLASS_BY_KEY.futures.rules ?? [];
  const venues = ASSET_CLASS_BY_KEY.futures.venues;

  // 六所过滤只按完整 ID 的后缀比对，保留 rb2605.SHFE / SR605.CZCE 的原始大小写
  const visibleInstruments = useMemo(
    () => (venue === 'all'
      ? instruments
      : instruments.filter((id) => id.toUpperCase().endsWith(`.${venue}`))),
    [instruments, venue],
  );

  const pickVenue = (next: string) => {
    setVenue(next);
    // 换所后旧合约不属于当前筛选，清掉已选，避免提交跨所混选
    form.setFieldValue('instrumentIds', []);
  };

  // 目录下拉：一次拉全（期货合约量级远小于股票，翻页上限兜底）
  useEffect(() => {
    let alive = true;
    (async () => {
      const collected: string[] = [];
      for (let offset = 0; offset < CATALOG_MAX; offset += CATALOG_PAGE) {
        const data = await dataApi.getInstruments({
          asset_class: 'futures',
          status: 'active',
          limit: CATALOG_PAGE,
          offset,
        });
        const items = data?.items ?? [];
        collected.push(...items.map((item) => item.instrument_id));
        if (items.length < CATALOG_PAGE) break;
      }
      if (alive) setInstruments(collected);
    })().catch((error) => console.error('Load futures catalog failed:', error));
    return () => {
      alive = false;
    };
  }, []);

  const loadTasks = useCallback(async () => {
    setTasksLoading(true);
    try {
      const response = await dataApi.getTasks({
        page: 1,
        page_size: 10,
        sort_by: 'created_at',
        sort_order: 'desc',
        task_type: 'download_futures',
      });
      setTasks(Array.isArray(response.tasks) ? response.tasks : []);
    } catch (error) {
      console.error('Load futures collection tasks failed:', error);
    } finally {
      setTasksLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadTasks();
  }, [loadTasks]);

  // 轮询当前任务：完成 / 失败即停，并把列表刷新一次
  useEffect(() => {
    if (!currentTaskId) return undefined;
    let cancelled = false;

    const tick = async () => {
      try {
        const res = await dataApi.getTaskStatus(currentTaskId);
        const task = ((res as { data?: Task }).data ?? (res as unknown as Task)) as Task;
        if (cancelled) return;
        setCurrentTask(task);
        if (task?.status === 'completed' || task?.status === 'failed') {
          if (pollTimer.current) {
            window.clearInterval(pollTimer.current);
            pollTimer.current = null;
          }
          void loadTasks();
        }
      } catch (error) {
        console.error('Poll futures task failed:', error);
      }
    };

    void tick();
    pollTimer.current = window.setInterval(() => void tick(), TASK_POLL_MS);
    return () => {
      cancelled = true;
      if (pollTimer.current) {
        window.clearInterval(pollTimer.current);
        pollTimer.current = null;
      }
    };
  }, [currentTaskId, loadTasks]);

  const submit = async (instrumentIds: string[], start?: string, end?: string) => {
    setSubmitting(true);
    try {
      const response = await dataApi.downloadData({
        instrument_ids: instrumentIds,
        data_type: 'kline',
        interval: ['1d'],
        ...(start && end ? { start, end } : {}),
      });
      if (response?.task_id) {
        setCurrentTaskId(response.task_id);
        message.success(t('dm_futures_task_started', { n: instrumentIds.length }));
      } else {
        message.error(t('dm_futures_task_failed'));
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : t('dm_futures_task_failed'));
    } finally {
      setSubmitting(false);
    }
  };

  const handleSubmit = async () => {
    try {
      const values = await form.validateFields();
      const range: [dayjs.Dayjs, dayjs.Dayjs] = values.dateRange;
      await submit(
        values.instrumentIds ?? [],
        range[0].format('YYYY-MM-DD'),
        range[1].format('YYYY-MM-DD'),
      );
    } catch {
      // 表单校验失败由 Form 自己标红
    }
  };

  const stopTask = async (taskId: string) => {
    try {
      await dataApi.cancelTask(taskId);
      message.success(t('dm_stock_task_stopped'));
      await loadTasks();
    } catch {
      message.error(t('dm_stock_task_stop_failed'));
    }
  };

  // 重跑：按任务 params.symbols 原样重提（同一区间幂等覆盖）
  const rerunTask = async (record: Task) => {
    const symbols = (record.params?.symbols as string[] | undefined) ?? [];
    if (symbols.length === 0) return;
    await submit(symbols, record.params?.start as string | undefined, record.params?.end as string | undefined);
  };

  const progressText = (task: Task | null) => {
    const progress = task?.progress;
    if (!progress) return '—';
    const total = progress.total || 0;
    const done = (progress.completed || 0) + (progress.failed || 0);
    return `${done}/${total}`;
  };

  const columns: TableProps<Task>['columns'] = [
    {
      title: t('dm_col_task'),
      key: 'task',
      render: (_, record) => {
        const symbols = (record.params?.symbols as string[] | undefined) ?? [];
        const range = [record.params?.start, record.params?.end].filter(Boolean).join(' → ');
        return (
          <div>
            <span className="qc-mono" style={{ fontWeight: 600 }}>
              {symbols.length > 1 ? t('dm_stock_symbols_more', { first: symbols[0], n: symbols.length }) : symbols[0] ?? '—'}
            </span>
            <div className="qc-cell-time qc-mono">{range || '—'}</div>
          </div>
        );
      },
    },
    {
      title: t('status'),
      key: 'status',
      width: 90,
      render: (_, record) => (
        <span className={`qc-chip ${statusChipClass(record.status)}`}>{t(statusLabelKey(record.status))}</span>
      ),
    },
    {
      title: t('dm_col_progress'),
      key: 'progress',
      width: 90,
      align: 'right',
      render: (_, record) => <span className="qc-mono">{progressText(record)}</span>,
    },
    {
      title: t('dm_col_remark'),
      key: 'remark',
      ellipsis: true,
      render: (_, record) => (
        <span className="qc-cell-time">
          {record.progress?.status
            || record.progress?.current
            || record.error_message
            || (record.progress?.percentage != null ? `${record.progress.percentage}%` : '—')}
        </span>
      ),
    },
    {
      title: t('actions'),
      key: 'actions',
      width: 160,
      render: (_, record) => (
        <Space size="small">
          {record.status === 'running' && (
            <Button size="small" danger onClick={() => void stopTask(record.task_id)}>
              {t('dm_stock_task_stop')}
            </Button>
          )}
          {(record.status === 'failed' || record.status === 'completed') && (
            <Button size="small" onClick={() => void rerunTask(record)}>
              {t('dm_stock_task_rerun')}
            </Button>
          )}
          {record.status !== 'running' && (
            <Button
              size="small"
              type="text"
              onClick={() => {
                void dataApi.deleteTask(record.task_id).then(() => loadTasks()).catch(() => undefined);
              }}
            >
              {t('delete')}
            </Button>
          )}
        </Space>
      ),
    },
  ];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <Card
        className="qc-card"
        title={t('dm_futures_collect_title')}
        extra={<span className="qc-card-sub qc-mono">{t('dm_futures_collect_scope')}</span>}
      >
        <Alert type="info" showIcon style={{ marginBottom: 12 }} title={t('dm_futures_collect_hint')} />
        <div
          role="group"
          aria-label={t('dm_col_venue')}
          style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', marginBottom: 12 }}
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
          {instruments.length > 0 && visibleInstruments.length === 0 && (
            <span className="qc-card-sub">{t('dm_futures_venue_empty')}</span>
          )}
        </div>
        <Form form={form} layout="vertical">
          <Flex gap="middle" wrap align="flex-start">
            <Form.Item
              name="instrumentIds"
              label={t('backtest_instruments')}
              style={{ minWidth: 320, marginBottom: 0 }}
              rules={[{ required: true, message: t('backtest_instruments_required') }]}
            >
              <InstrumentSelect
                mode="multiple"
                assetClass="futures"
                source={{ dataPools: [], directSymbols: visibleInstruments }}
                placeholder={t('dm_futures_instruments_placeholder')}
                style={{ minWidth: 320 }}
              />
            </Form.Item>
            <Form.Item
              name="dateRange"
              label={t('date_range')}
              initialValue={[dayjs().subtract(1, 'month'), dayjs()]}
              rules={[{ required: true, message: t('please_select_date_range') }]}
              style={{ marginBottom: 0 }}
            >
              <RangePicker />
            </Form.Item>
            <Form.Item label=" " style={{ marginBottom: 0 }}>
              <Button
                type="primary"
                icon={<CloudDownloadOutlined />}
                loading={submitting}
                disabled={visibleInstruments.length === 0}
                onClick={handleSubmit}
              >
                {t('dm_stock_collect_start')}
              </Button>
            </Form.Item>
          </Flex>
        </Form>
        <div className="qc-footnote">
          <span>{t('dm_futures_collect_footnote')}</span>
        </div>
      </Card>

      {rules.length > 0 && (
        <div className="dm-rules">
          {rules.map((rule) => (
            <div className="dm-rule" key={rule.labelKey}>
              <div className="lb">{t(rule.labelKey)}</div>
              <div className="v">{t(rule.valueKey)}</div>
            </div>
          ))}
        </div>
      )}

      <Card
        className="qc-card"
        title={t('dm_futures_tasks_title')}
        extra={
          <Button icon={<ReloadOutlined />} size="small" loading={tasksLoading} onClick={() => void loadTasks()}>
            {t('refresh')}
          </Button>
        }
      >
        {currentTask && (
          <div className="qc-kpi" style={{ marginBottom: 10 }}>
            <span className="qc-card-sub">{t('dm_futures_current_task')}</span>
            <span className="qc-chip quiet qc-mono" style={{ marginInline: 8 }}>{currentTask.task_id.slice(0, 8)}</span>
            <span className={`qc-chip ${statusChipClass(currentTask.status)}`}>
              {t(statusLabelKey(currentTask.status))}
            </span>
            <span className="qc-mono" style={{ marginInlineStart: 8 }}>{progressText(currentTask)}</span>
            {currentTask.progress?.status && (
              <div className="qc-cell-time qc-mono" style={{ marginTop: 4 }}>{currentTask.progress.status}</div>
            )}
          </div>
        )}
        <Table<Task>
          size="small"
          rowKey="task_id"
          loading={tasksLoading}
          columns={columns}
          dataSource={tasks}
          pagination={false}
          locale={{ emptyText: t('dm_futures_tasks_empty') }}
        />
      </Card>
    </div>
  );
}
