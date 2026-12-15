import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, App, Button, Card, DatePicker, Flex, Form, Segmented, Select, Space, Table } from 'antd';
import type { TableProps } from 'antd';
import { CloudDownloadOutlined, ReloadOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { Task } from '@/types/data';
import InstrumentSelect from '@/components/InstrumentSelect';
import { ASSET_CLASS_BY_KEY } from '../assetCatalog';
import type { FavoriteGroup } from '../dataTypes';

const { RangePicker } = DatePicker;

const TASK_POLL_MS = 2000;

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
 * 股票「数据采集」页签：
 * - A 股日线走统一采集入口 `POST /data/download`（scope=symbols，必带日期区间），
 *   提交后拿 task_id，轮询 `GET /data/task/{id}` 展示逐标的进度（后端 download_stock）；
 * - 美股日线走同一入口的美股适配器（`download_us`）：标的来自目录下拉，
 *   范围可选「选中标的 / 全部美股 / 仅未采集」，口径固定 qfq 前复权 + 全历史覆盖，
 *   **不提供日期区间与增量**（qfq 每次重算复权因子，写局部窗口会让基准混杂）；
 * - 下方任务表按当前市场展示（A 股看 download_stock，美股看 download_us），
 *   运行中可停止（协作式取消，已采数据保留），失败/完成可一键重跑；
 * - 只有日线：分钟线 / 复权因子 / 公司行动未接，页脚如实说明。
 */
export default function StockCollectionPane({ favoriteGroups }: { favoriteGroups: FavoriteGroup[] }) {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const [form] = Form.useForm();
  const watchedMarket = Form.useWatch('market', form) as 'cn_a' | 'us' | undefined;
  const watchedScope = (Form.useWatch('scope', form) as 'symbols' | 'market' | 'missing' | undefined) ?? 'symbols';
  const isUs = watchedMarket === 'us';
  const [submitting, setSubmitting] = useState(false);
  const [currentTaskId, setCurrentTaskId] = useState<string | null>(null);
  const [currentTask, setCurrentTask] = useState<Task | null>(null);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [tasksLoading, setTasksLoading] = useState(false);
  // 美股目录下拉选项：一次分页拉全（目录 5000+，只在切到美股时加载一次）
  const [usSymbols, setUsSymbols] = useState<string[]>([]);
  const pollTimer = useRef<number | null>(null);

  const rules = ASSET_CLASS_BY_KEY.stock.rules ?? [];

  const loadTasks = useCallback(async () => {
    setTasksLoading(true);
    try {
      const response = await dataApi.getTasks({
        page: 1,
        page_size: 10,
        sort_by: 'created_at',
        sort_order: 'desc',
        task_type: isUs ? 'download_us' : 'download_stock',
      });
      setTasks(Array.isArray(response.tasks) ? response.tasks : []);
    } catch (error) {
      console.error('Load stock collection tasks failed:', error);
    } finally {
      setTasksLoading(false);
    }
  }, [isUs]);

  useEffect(() => {
    void loadTasks();
  }, [loadTasks]);

  // 目录驱动：美股标的来自 `/data/instruments?market=us`，不再手输 ticker
  useEffect(() => {
    if (!isUs || usSymbols.length > 0) return undefined;
    let alive = true;
    (async () => {
      const collected: string[] = [];
      // 后端 limit 上限 1000，按页拼到目录拉完
      for (let offset = 0; offset < 10000; offset += 1000) {
        const data = await dataApi.getInstruments({
          asset_class: 'stock',
          market: 'us',
          status: 'active',
          limit: 1000,
          offset,
        });
        const items = data?.items ?? [];
        collected.push(...items.map((item) => item.instrument_id));
        if (items.length < 1000) break;
      }
      if (alive) setUsSymbols(collected);
    })().catch((error) => console.error('Load us directory failed:', error));
    return () => {
      alive = false;
    };
  }, [isUs, usSymbols.length]);

  // 轮询当前任务：完成 / 失败即停，并把列表刷新一次（结果行数在 progress.status 里）
  useEffect(() => {
    if (!currentTaskId) return;
    let cancelled = false;

    const tick = async () => {
      try {
        const res = await dataApi.getTaskStatus(currentTaskId);
        // 拦截器已解包的调用返回 Task；原始信封则取 data —— 两种形状都兜住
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
        console.error('Poll stock task failed:', error);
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

  const handleSubmit = async () => {
    try {
      const values = await form.validateFields();
      const instrumentIds: string[] = values.instrumentIds ?? [];
      setSubmitting(true);
      // 美股：走美股适配器（qfq 全历史覆盖），任务类型 download_us，进度逐标的推进
      if (values.market === 'us') {
        const payload = values.scope && values.scope !== 'symbols'
          ? {
              scope: 'market',
              market: 'us',
              only_missing: values.scope === 'missing',
              data_type: 'kline',
              interval: ['1d'],
            }
          : { instrument_ids: instrumentIds, data_type: 'kline', interval: ['1d'] };
        const response = await dataApi.downloadData(payload);
        if (response?.task_id) {
          setCurrentTaskId(response.task_id);
          message.success(
            values.scope === 'symbols'
              ? t('dm_stock_task_started', { n: instrumentIds.length })
              : t('dm_us_collect_started'),
          );
        } else {
          message.error(t('dm_stock_task_failed'));
        }
        return;
      }
      const range: [dayjs.Dayjs, dayjs.Dayjs] = values.dateRange;
      const response = await dataApi.downloadData({
        instrument_ids: instrumentIds,
        data_type: 'kline',
        interval: ['1d'],
        start: range[0].format('YYYY-MM-DD'),
        end: range[1].format('YYYY-MM-DD'),
      });
      if (response?.task_id) {
        setCurrentTaskId(response.task_id);
        message.success(t('dm_stock_task_started', { n: instrumentIds.length }));
      } else {
        message.error(t('dm_stock_task_failed'));
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : t('dm_stock_task_failed'));
    } finally {
      setSubmitting(false);
    }
  };

  // 停止运行中任务：协作式取消，当前标的完成后收口，已采数据保留
  const stopTask = async (taskId: string) => {
    try {
      await dataApi.cancelTask(taskId);
      message.success(t('dm_stock_task_stopped'));
      await loadTasks();
    } catch {
      message.error(t('dm_stock_task_stop_failed'));
    }
  };

  // 重跑：按任务 params.symbols 原样重提（美股采集幂等覆盖，A 股按区间重下）
  const rerunTask = async (record: Task) => {
    const symbols = (record.params?.symbols as string[] | undefined) ?? [];
    if (symbols.length === 0) return;
    try {
      setSubmitting(true);
      const response = await dataApi.downloadData({
        instrument_ids: symbols,
        data_type: 'kline',
        interval: ['1d'],
        ...(isUs ? {} : { start: record.params?.start, end: record.params?.end }),
      });
      if (response?.task_id) {
        setCurrentTaskId(response.task_id);
        message.success(t('dm_stock_task_started', { n: symbols.length }));
      } else {
        message.error(t('dm_stock_task_failed'));
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : t('dm_stock_task_failed'));
    } finally {
      setSubmitting(false);
    }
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
            {/* 美股任务没有日期窗：口径固定全历史 qfq，直说不装成区间 */}
            <div className="qc-cell-time qc-mono">{range || (record.task_type === 'download_us' ? t('dm_us_full_history') : '—')}</div>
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
        title={t(isUs ? 'us_data_entry_title' : 'cn_a_data_entry_title')}
        extra={<span className="qc-card-sub qc-mono">{t(isUs ? 'us_stock_collect_scope' : 'dm_stock_collect_scope')}</span>}
      >
        <Alert type="info" showIcon style={{ marginBottom: 12 }} title={t(isUs ? 'us_data_entry_hint' : 'cn_a_data_entry_hint')} />
        <Form form={form} layout="vertical" initialValues={{ market: 'cn_a' }}>
          <Flex gap="middle" wrap align="flex-start">
            <Form.Item name="market" label={t('dm_market_label')} style={{ marginBottom: 0 }}>
              <Segmented
                options={[
                  { value: 'cn_a', label: t('dm_market_cn_a') },
                  { value: 'us', label: t('dm_market_us') },
                ]}
                // 切换市场清空已选标的：cn_a 六位代码与美股 ticker 身份不互通
                onChange={() => form.setFieldsValue({ instrumentIds: [] })}
              />
            </Form.Item>
            {isUs && (
              <Form.Item
                name="scope"
                label={t('dm_us_collect_scope_label')}
                style={{ marginBottom: 0 }}
                initialValue="symbols"
              >
                <Segmented
                  options={[
                    { value: 'symbols', label: t('dm_us_scope_symbols') },
                    { value: 'market', label: t('dm_us_scope_market') },
                    { value: 'missing', label: t('dm_us_scope_missing') },
                  ]}
                />
              </Form.Item>
            )}
            {(!isUs || watchedScope === 'symbols') && (
              <Form.Item
                name="instrumentIds"
                label={t('backtest_instruments')}
                style={{ minWidth: 320, marginBottom: 0 }}
                rules={[{ required: true, message: t('backtest_instruments_required') }]}
              >
                {isUs ? (
                  // 目录驱动：选项来自 /data/instruments?market=us，不再手输 ticker
                  <Select
                    mode="multiple"
                    showSearch
                    optionFilterProp="label"
                    placeholder={t('us_instruments_placeholder')}
                    style={{ minWidth: 320 }}
                    options={usSymbols.map((value) => ({ value, label: value }))}
                  />
                ) : (
                  <InstrumentSelect
                    mode="multiple"
                    assetClass="stock"
                    instrumentClass="equity"
                    source={{
                      dataPools: favoriteGroups.map((group) => ({
                        id: group.id,
                        name: group.name,
                        color: group.color,
                        symbols: group.symbolIds ?? [],
                      })),
                      directSymbols: [],
                    }}
                    placeholder={t('cn_a_instruments_placeholder')}
                    style={{ minWidth: 320 }}
                  />
                )}
              </Form.Item>
            )}
            {!isUs && (
              <Form.Item
                name="dateRange"
                label={t('date_range')}
                initialValue={[dayjs().subtract(1, 'month'), dayjs()]}
                rules={[{ required: true, message: t('please_select_date_range') }]}
                style={{ marginBottom: 0 }}
              >
                <RangePicker />
              </Form.Item>
            )}
            <Form.Item label=" " style={{ marginBottom: 0 }}>
              <Button type="primary" icon={<CloudDownloadOutlined />} loading={submitting} onClick={handleSubmit}>
                {t('dm_stock_collect_start')}
              </Button>
            </Form.Item>
          </Flex>
        </Form>
        <div className="qc-footnote">
          <span>{t(isUs ? 'us_stock_collect_footnote' : 'dm_stock_collect_footnote')}</span>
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
        title={t('dm_stock_tasks_title')}
        extra={
          <Button icon={<ReloadOutlined />} size="small" loading={tasksLoading} onClick={() => void loadTasks()}>
            {t('refresh')}
          </Button>
        }
      >
        {currentTask && (
          <div className="qc-kpi" style={{ marginBottom: 10 }}>
            <span className="qc-card-sub">{t('dm_stock_current_task')}</span>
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
          locale={{ emptyText: t('dm_stock_tasks_empty') }}
        />
      </Card>
    </div>
  );
}
