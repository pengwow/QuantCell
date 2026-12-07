import { forwardRef, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import {
  Alert,
  App,
  Button,
  Card,
  DatePicker,
  Flex,
  Form,
  InputNumber,
  Popconfirm,
  Segmented,
  Select,
  Tooltip,
  Typography,
} from 'antd';
import { CloudDownloadOutlined, DeleteOutlined, DownloadOutlined, FileSearchOutlined, ReloadOutlined } from '@ant-design/icons';
import type { TableProps } from 'antd';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { backtestApi } from '@/api';
import { dataApi } from '@/api/dataApi';
import type { TaskDetailItem } from '@/api/dataApi';
import type { Task, TaskStatus } from '@/types/data';
import type { DataKind } from '@/types/data';
import { FUTURES_ONLY_KINDS, INTERVAL_REQUIRED_KINDS, DATA_KIND_LABEL } from '@/types/data';
import DataTable, { QcEmpty } from '@/components/ui/DataTable';
import PageToolbar from '@/components/ui/PageToolbar';
import SymbolSelect from '@/components/SymbolSelect';
import { wsService } from '@/services/websocketService';
import { useDataKindOptions } from '../dataKinds';
import { SYSTEM_CONFIG } from '../dataConfig';
import { ASSET_CLASS_BY_KEY } from '../assetCatalog';
import type { FavoriteGroup, SymbolData } from '../dataTypes';

const { Text } = Typography;
const { RangePicker } = DatePicker;

// 采集任务表「任务」列次行（开始时间 · 范围）：mono 10.5px 弱化色，单行截断
const taskSubStyle = {
  marginTop: 2,
  fontSize: 10.5,
  color: 'var(--qc-text-quaternary)',
  maxWidth: '100%',
  whiteSpace: 'nowrap',
  overflow: 'hidden',
  textOverflow: 'ellipsis',
} as const;

export interface CollectionPaneHandle {
  /** 行情标的的批量/行内采集拿到 task_id 后，把任务交给采集页维护 */
  beginTask: (taskId: string, params: Record<string, unknown>, symbols: string[], intervals: string[]) => void;
  /** 标的简况「采集」：单标的小任务 */
  startSingle: (symbol: string) => Promise<void>;
}

/**
 * 数据采集 pane：采集表单 + 任务表 + WS 进度 + 任务删除/子任务明细。
 *
 * 任务生命周期全在本组件；页面壳通过 ref 调 beginTask / startSingle，
 * 不再持有 currentTask / taskProgress 等状态。
 */
export default forwardRef<CollectionPaneHandle, { symbols: SymbolData[]; favoriteGroups: FavoriteGroup[] }>(
  function CollectionPane({ symbols, favoriteGroups }, ref) {
    const { t } = useTranslation();
    const { message } = App.useApp();
    const dataTypeOptions = useDataKindOptions();

  // ==================== 数据采集状态 ====================
  const [collectionForm] = Form.useForm();
  const [cnAForm] = Form.useForm();
  const [cnADownloading, setCnADownloading] = useState(false);
  // 监听采集表单中的 dataType 变化，用于动态控制 intervals / market 字段
  const collectionDataType = Form.useWatch('dataType', collectionForm) ?? 'kline';
  const [collectionTasks, setCollectionTasks] = useState<Task[]>([]);
  // 服务端分页状态（每页 20 条，与后端 page_size 对齐；页码切换重拉）
  const [tasksPage, setTasksPage] = useState(1);
  const [tasksPageSize] = useState(20);
  const [tasksTotal, setTasksTotal] = useState(0);
  const [tasksDeletingId, setTasksDeletingId] = useState<string | null>(null);
  // 任务表搜索：对已加载行做前端过滤（过滤后页码归 1，§6.6）
  const [taskSearchText, setTaskSearchText] = useState('');
  const [taskSearchPage, setTaskSearchPage] = useState(1);
  // 展开行的子任务明细缓存：key = task_id（当前任务走 WS 的 taskProgressList，不落这里）
  const [taskDetailsMap, setTaskDetailsMap] = useState<Record<string, TaskDetailItem[]>>({});
  const [currentTaskId, setCurrentTaskId] = useState<string>('');
  // 当前任务的请求参数（数据类型/市场等），当前任务卡用它在任务列表刷新前就显示正确标签
  const [currentTaskParams, setCurrentTaskParams] = useState<Record<string, unknown>>({});
  const [taskStatus, setTaskStatus] = useState<TaskStatus>('pending');
  const [taskProgress, setTaskProgress] = useState<number>(0);
  // 任务进度列表 - 支持多时间周期多货币对
  const [taskProgressList, setTaskProgressList] = useState<TaskDetailItem[]>([]);
  // 展开/收起状态
  const [isProgressExpanded, setIsProgressExpanded] = useState<boolean>(false);
  // 任务列表加载状态 & 状态筛选
  const [taskListLoading, setTaskListLoading] = useState(false);
  const [taskStatusFilter, setTaskStatusFilter] = useState<string>('all');
  // 使用 ref 存储最新的 currentTaskId，避免 WebSocket 回调中的闭包问题
  const currentTaskIdRef = useRef<string>('');
  useEffect(() => {
    currentTaskIdRef.current = currentTaskId;
  }, [currentTaskId]);

  // WebSocket 消息监听（连接在全局 App.tsx 中管理）
  useEffect(() => {
    console.log('[DataManagement] WebSocket message listener registered');

    const handleTaskProgress = (data: unknown) => {
      // WebSocket 消息结构未在 wsService 类型中定义，这里按消费字段收窄
      const msg = data as { task_id?: string; progress?: TaskDetailItem };
      console.log('[DataManagement] task progress received:', msg, 'current task id:', currentTaskIdRef.current);
      // 使用 ref 获取最新的 currentTaskId，避免闭包问题
      if (msg.task_id === currentTaskIdRef.current) {
        const progress = msg.progress;
        console.log('[DataManagement] updating task progress:', progress?.percentage, progress?.task_key);

        // 更新任务进度列表 - 按 task_key 去重
        if (progress?.task_key) {
          setTaskProgressList(prev => {
            const newList = [...prev];
            const existingIndex = newList.findIndex(t => t.task_key === progress.task_key);
            if (existingIndex >= 0) {
              // 更新已有任务
              newList[existingIndex] = { ...progress };
            } else {
              // 添加新任务
              newList.push({ ...progress });
            }

            // 计算总体进度 = 所有子任务进度之和 / 子任务数量
            const totalProgress = newList.reduce((sum, t) => sum + (t.percentage || 0), 0);
            const overallPercentage = newList.length > 0 ? totalProgress / newList.length : 0;
            setTaskProgress(overallPercentage);

            return newList;
          });
        }
      } else {
        console.log('[DataManagement] task id mismatch, ignored:', msg.task_id, '!==', currentTaskIdRef.current);
      }
    };

    const handleTaskStatus = (data: unknown) => {
      const msg = data as { task_id?: string; status?: TaskStatus };
      console.log('[DataManagement] task status received:', msg);
      // 使用 ref 获取最新的 currentTaskId，避免闭包问题
      if (msg.task_id === currentTaskIdRef.current) {
        setTaskStatus(msg.status ?? 'pending');
        if (msg.status === 'completed' || msg.status === 'failed') {
          fetchCollectionTasks();
        }
      }
    };

    wsService.on('task:progress', handleTaskProgress);
    wsService.on('task:status', handleTaskStatus);

    return () => {
      wsService.off('task:progress', handleTaskProgress);
      wsService.off('task:status', handleTaskStatus);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 挂载时一次性初始化
  }, []); // 移除 currentTaskId 依赖，避免重复注册

  const fetchCollectionTasks = async (
    opts: { mode?: 'reset' | 'refresh-page1'; page?: number; silent?: boolean } = {},
  ) => {
    const { mode = 'reset', page, silent = false } = opts;
    if (!silent) setTaskListLoading(true);
    const targetPage = page ?? 1;
    try {
      const params: Record<string, unknown> = {
        page: targetPage,
        page_size: tasksPageSize,
        sort_by: 'created_at',
        sort_order: 'desc',
        task_type: 'download_crypto',
      };
      if (taskStatusFilter !== 'all') {
        params.status = taskStatusFilter;
      }
      const response = await dataApi.getTasks(params);
      const newTasks = Array.isArray(response.tasks) ? response.tasks : [];
      const total = response.pagination?.total ?? 0;

      if (mode === 'refresh-page1') {
        // 只更新 page1 的状态，不动用户已翻到的页
        setCollectionTasks((prev) => (targetPage === 1
          ? [...newTasks, ...prev.filter((t) => !newTasks.some((n) => n.task_id === t.task_id))]
          : prev));
      } else {
        // reset：页码越界钳制（筛掉数据后 current 可能超出最大页）
        const maxPage = Math.max(1, Math.ceil(total / tasksPageSize));
        const clamped = Math.min(Math.max(1, targetPage), maxPage);
        setCollectionTasks(newTasks);
        setTasksPage(clamped);
      }

      setTasksTotal(total);

      // 自动检测并恢复正在运行的任务状态
      const runningTask = newTasks.find(
        (task) => task.status === 'running' || task.status === 'pending',
      );
      if (runningTask && runningTask.task_id && !currentTaskIdRef.current) {
        setCurrentTaskId(runningTask.task_id);
        setTaskStatus(runningTask.status as TaskStatus);
        setTaskProgress(runningTask.progress?.percentage || 0);
      }
    } catch (error) {
      console.error('Failed to fetch task list:', error);
      if (!silent) message.error(t('dm_msg_fetch_tasks_failed'));
    } finally {
      if (!silent) setTaskListLoading(false);
    }
  };

  // 删除单条任务记录
  const handleDeleteTask = async (taskId: string) => {
    setTasksDeletingId(taskId);
    try {
      await dataApi.deleteTask(taskId);
      message.success(t('dm_msg_task_deleted'));
      // 本地列表直接移除，避免重新拉整个列表
      const next = collectionTasks.filter((t) => t.task_id !== taskId);
      const remaining = Math.max(0, tasksTotal - 1);
      setCollectionTasks(next);
      setTasksTotal(remaining);
      // 页内删空时钳回上一页重新拉取
      if (next.length === 0 && remaining > 0 && !taskSearchText) {
        const maxPage = Math.max(1, Math.ceil(remaining / tasksPageSize));
        fetchCollectionTasks({ page: Math.min(tasksPage, maxPage), silent: true });
      }
    } catch (error: unknown) {
      const msg = error instanceof Error ? error.message : String(error);
      message.error(t('dm_msg_delete_failed', { msg }));
    } finally {
      setTasksDeletingId(null);
    }
  };

  // 自动刷新：当有运行中任务时，每 5s 仅刷新 page1 状态，不覆盖已追加的历史页
  useEffect(() => {
    const hasRunning = taskStatus === 'running' || taskStatus === 'pending'
      || collectionTasks.some((t) => t.status === 'running' || t.status === 'pending');
    if (!hasRunning) return;
    const timer = setInterval(() => fetchCollectionTasks({ mode: 'refresh-page1' }), 5000);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 组件函数每渲染重建，补 deps 会重复执行
  }, [taskStatus, collectionTasks]);

  // 状态筛选变化时重置分页并重新拉取
  useEffect(() => {
    fetchCollectionTasks({ mode: 'reset' });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 组件函数每渲染重建，补 deps 会重复执行
  }, [taskStatusFilter]);

  // 按后端 task_key 约定预生成全部子任务占位行（货币对×周期）：
  // 任务开始前就展示完整清单（占比 0%），WS 进度按 task_key 就地更新，
  // 避免"下载到哪个货币对才冒出哪一行"
  const buildProgressPlaceholders = (symbols: string[], intervals: string[]): TaskDetailItem[] =>
    (intervals.length > 0 ? intervals : ['']).flatMap((iv) =>
      symbols.map((symbol) => ({
        task_key: iv ? `${iv}:${symbol}` : symbol,
        symbol,
        interval: iv,
        percentage: 0,
      })),
    );

  // 开始数据采集
  const startSingle = async (symbol: string) => {
    try {
      const endDate = dayjs();
      const startDate = dayjs().subtract(1, 'month');

      const requestPayload = {
        symbols: [symbol],
        interval: ['15m', '1h', '1d'],
        start: startDate.format('YYYY-MM-DD'),
        end: endDate.format('YYYY-MM-DD'),
        exchange: SYSTEM_CONFIG.exchange,
        max_workers: 1,
        data_type: 'kline',
        market: SYSTEM_CONFIG.crypto_trading_mode,
        candle_type: SYSTEM_CONFIG.crypto_trading_mode,
      };

      const response = await dataApi.downloadCryptoData(requestPayload);

      if (response.task_id) {
        setCurrentTaskId(response.task_id);
        // 当前任务卡在列表刷新前就能显示正确的类型/市场标签
        setCurrentTaskParams(requestPayload);
        setTaskStatus('running');
        setTaskProgress(0);
        // 重置并预填充子任务明细行：开始前就展示全部 货币对×周期（0%），
        // 下载过程中 WS 按 task_key 就地更新对应行
        setTaskProgressList(buildProgressPlaceholders([symbol], ['15m', '1h', '1d']));
        // 订阅已移至全局，此处不再需要
        fetchCollectionTasks();
        message.success(t('dm_msg_collect_started', { symbol }));
      }
    } catch (error) {
      message.error(t('dm_msg_start_collection_failed'));
      console.error('Failed to start collection task:', error);
    }
  };

  // 任务已下发：把 task_id / 参数 / 占位明细交给任务表，再拉一次列表
  const beginTask = (
    taskId: string,
    params: Record<string, unknown>,
    taskSymbols: string[],
    intervals: string[],
  ) => {
    currentTaskIdRef.current = taskId;
    setCurrentTaskId(taskId);
    setCurrentTaskParams(params);
    setTaskStatus('running');
    setTaskProgress(0);
    setTaskProgressList(buildProgressPlaceholders(taskSymbols, intervals));
    void fetchCollectionTasks({ mode: 'reset' });
  };

  // 批量采集
  const handleBatchCollection = async () => {
    try {
      const values = await collectionForm.validateFields();
      const selectedSymbols = values.symbols || [];
      // 新增：数据类型（默认 kline，与旧行为一致）
      const dataType: string = values.dataType || 'kline';
      // 新增：市场（spot/um/cm）。kline 的 candle_type 与该值保持一致
      const market: string = values.market || SYSTEM_CONFIG.crypto_trading_mode || 'spot';

      if (selectedSymbols.length === 0) {
        message.warning(t('dm_msg_select_one_symbol'));
        return;
      }

      // 仅 K 线类 & 特殊 K 线类（mark/index/premium Klines）需要 interval
      const KLINE_TYPES = new Set(['kline', 'markPriceKlines', 'indexPriceKlines', 'premiumIndexKlines']);
      const interval = KLINE_TYPES.has(dataType)
        ? (values.intervals || ['15m'])
        : [];

      // 期货专属数据（标记/指数/溢价 K线 + fundingRate/openInterest）仅支持 um/cm（Binance 约定）
      if (FUTURES_ONLY_KINDS.includes(dataType as DataKind) && market === 'spot') {
        message.warning(t('dm_msg_futures_only', { type: DATA_KIND_LABEL[dataType as DataKind] ?? dataType }));
        return;
      }

      const requestPayload = {
        symbols: selectedSymbols,
        // data_type + market: 新统一入口的两个核心参数
        data_type: dataType,
        market,
        // 增量按水位续传 / 全量重置区间（后端 mode，默认 inc）
        mode: (values.mode as string) || 'inc',
        interval,
        start: values.dateRange?.[0]?.format('YYYY-MM-DD') || dayjs().subtract(1, 'month').format('YYYY-MM-DD'),
        end: values.dateRange?.[1]?.format('YYYY-MM-DD') || dayjs().format('YYYY-MM-DD'),
        exchange: SYSTEM_CONFIG.exchange,
        max_workers: values.maxWorkers ?? 4,
        // 兼容旧字段：K 线时保留 candle_type 以便原有逻辑继续工作
        candle_type: KLINE_TYPES.has(dataType) ? market : undefined,
      };

      const response = await dataApi.downloadCryptoData(requestPayload);

      if (response.task_id) {
        setCurrentTaskId(response.task_id);
        // 当前任务卡在列表刷新前就能显示正确的类型/市场标签
        setCurrentTaskParams(requestPayload);
        setTaskStatus('running');
        setTaskProgress(0);
        // 重置并预填充子任务明细行：开始前就展示全部 货币对×周期（0%），
        // 下载过程中 WS 按 task_key 就地更新对应行
        setTaskProgressList(buildProgressPlaceholders(selectedSymbols, interval));
        fetchCollectionTasks();
        message.success(t('dm_msg_task_started', { type: dataType, market }));
      }
    } catch (error) {
      // antd validateFields reject 的 error.message 是表单 rule 文案（已翻译），
      // 需要时可在提示中带上；此处兜底提示统一走 i18n
      message.error(t('start_batch_collection_failed'));
      console.error('Failed to start batch collection:', error);
    }
  };

  // 检查数据质量
  const renderTaskStatusChip = (status: string) => {
    switch (status) {
      case 'running':
        return <span className="qc-chip info"><span className="qc-pdot" />{t('dm_st_running')}</span>;
      case 'completed':
        return <span className="qc-chip ok">{t('dm_st_completed')}</span>;
      case 'failed':
        return <span className="qc-chip down">{t('dm_st_failed')}</span>;
      case 'canceled':
        return <span className="qc-chip warn">{t('dm_st_canceled')}</span>;
      default:
        return <span className="qc-chip quiet">{t('dm_st_pending')}</span>;
    }
  };

  // 从任务 params 提取数据类型 / 市场 / 标的范围 / 周期 / 时间窗
  const taskParamsOf = (task: Task): Record<string, unknown> =>
    (task.params ?? {}) as Record<string, unknown>;

  const taskSymListOf = (task: Task): string[] => {
    const p = taskParamsOf(task);
    return Array.isArray(p.symbols) ? p.symbols.map(String) : [];
  };

  // 范围文本：symbols(超出 2 个折叠) · 周期 · 时间窗（demo c-mono c-mute 口径）
  const taskScopeText = (task: Task): string => {
    const p = taskParamsOf(task);
    const syms = taskSymListOf(task);
    const ivs = Array.isArray(p.interval) ? p.interval.map(String) : [];
    const start = typeof p.start === 'string' ? p.start : '';
    const end = typeof p.end === 'string' ? p.end : '';
    const symText = syms.length > 2
      ? `${syms[0]}…+${syms.length - 1}`
      : syms.join(', ');
    const range = start && end ? `${start.slice(5)} → ${end.slice(5)}` : '';
    return [symText, ivs.join(','), range].filter(Boolean).join(' · ');
  };

  // 任务列次行：开始时间 · 范围（demo .c-muted 10.5px mono，随列宽截断 + Tooltip 看全文）
  const renderTaskSubLine = (task: Task) => {
    const time = task.created_at ? dayjs(task.created_at).format('MM-DD HH:mm') : '';
    const scope = taskScopeText(task);
    const text = [time, scope].filter(Boolean).join(' · ');
    if (!text) return <div className="qc-mono" style={taskSubStyle}>—</div>;
    return (
      <Tooltip title={text} placement="topLeft">
        <div className="qc-mono" style={taskSubStyle}>{text}</div>
      </Tooltip>
    );
  };

  // 备注单元格：运行中 = 迷你进度条 + 已完成 x/y；失败 = 错误信息；其余弱「—」
  const renderTaskRemark = (task: Task) => {
    const progress = task.progress;
    if (task.status === 'running' && progress) {
      return (
        <span className="qc-row-chips" style={{ flexWrap: 'nowrap' }}>
          <span className="qc-prog" style={{ width: 56 }}><i style={{ width: `${Math.min(100, Math.max(0, progress.percentage || 0))}%` }} /></span>
          <span className="qc-mono" style={{ fontSize: 11, color: 'var(--qc-text-tertiary)' }}>
            {t('dm_completed_of', { done: progress.completed || 0, total: progress.total || 0 })}
          </span>
        </span>
      );
    }
    if (task.status === 'failed' && task.error_message) {
      return (
        <Tooltip title={task.error_message} placement="topLeft">
          <span className="qc-cell-down" style={{ fontSize: 12 }}>{task.error_message}</span>
        </Tooltip>
      );
    }
    return <span className="qc-cell-none">—</span>;
  };

  // 任务行全集（含未入库的当前任务兜底行）
  const allTaskRows = useMemo<Task[]>(() => {
    const hasCurrent = currentTaskId && collectionTasks.some((t) => t.task_id === currentTaskId);
    const currentRow: Task | null = hasCurrent ? null : (currentTaskId && (taskStatusFilter === 'all' || taskStatusFilter === taskStatus) ? {
      task_id: currentTaskId,
      status: taskStatus,
      task_type: 'download',
      // 使用创建任务时保存的真实请求参数，保证类型/市场标签正确
      params: currentTaskParams,
      progress: { percentage: taskProgress, total: taskProgressList.length, completed: taskProgressList.filter((x) => (x.percentage || 0) >= 100).length, failed: 0, current: '' },
      created_at: new Date().toISOString(),
    } : null);
    return currentRow ? [currentRow, ...collectionTasks] : collectionTasks;
  }, [collectionTasks, currentTaskId, currentTaskParams, taskStatus, taskStatusFilter, taskProgress, taskProgressList]);

  // 搜索命中行（对已加载行做前端过滤，§6.6）
  const searchedTasks = useMemo(() => {
    const q = taskSearchText.trim().toLowerCase();
    if (!q) return allTaskRows;
    return allTaskRows.filter((task) => {
      const p = taskParamsOf(task);
      const haystack = [
        task.task_id,
        String(p.data_type ?? ''),
        String(p.market ?? ''),
        Array.isArray(p.symbols) ? p.symbols.join(' ') : '',
        Array.isArray(p.interval) ? p.interval.join(' ') : '',
      ].join(' ').toLowerCase();
      return haystack.includes(q);
    });
  }, [allTaskRows, taskSearchText]);

  const isTaskSearching = taskSearchText.trim() !== '';
  const visibleTasks = isTaskSearching ? searchedTasks : allTaskRows;

  // 任务表列定义（demo「同步任务」4 列：任务 / 状态 / 备注 / 操作；
  // 开始时间与范围并进「任务」列次行，腾出的宽度留给任务标识与备注）
  const taskColumns: TableProps<Task>['columns'] = [
    {
      title: t('dm_col_task'),
      key: 'task',
      width: 176,
      ellipsis: true,
      render: (_, record: Task) => {
        const p = taskParamsOf(record);
        const dataType = String(p.data_type ?? 'kline');
        const market = String(p.market ?? p.candle_type ?? 'spot');
        return (
          <div style={{ minWidth: 0 }}>
            <span className="qc-row-chips" style={{ flexWrap: 'nowrap' }}>
              <span className="qc-cell-strat">{DATA_KIND_LABEL[dataType as keyof typeof DATA_KIND_LABEL] ?? dataType}</span>
              <span className="qc-chip quiet qc-mono">{String(p.exchange ?? SYSTEM_CONFIG.exchange).toUpperCase()}</span>
              <span className="qc-chip quiet qc-mono">{market.toUpperCase()}</span>
              {record.task_id === currentTaskId && <span className="qc-chip info">{t('dm_tag_current')}</span>}
            </span>
            {renderTaskSubLine(record)}
          </div>
        );
      },
    },
    {
      title: t('dm_col_progress'),
      key: 'progress',
      width: 118,
      render: (_, record: Task) => {
        const progress = record.progress;
        if (record.status !== 'running' || !progress) {
          return <span className="qc-mono" style={{ fontSize: 11, color: 'var(--qc-text-quaternary)' }}>—</span>;
        }
        return (
          <span className="qc-row-chips" style={{ flexWrap: 'nowrap' }}>
            <span className="qc-prog" style={{ width: 48 }}><i style={{ width: `${Math.min(100, Math.max(0, progress.percentage || 0))}%` }} /></span>
            <span className="qc-mono" style={{ fontSize: 11 }}>
              {progress.completed || 0}/{progress.total || 0}
            </span>
          </span>
        );
      },
    },
    {
      title: t('status'),
      key: 'status',
      width: 72,
      render: (_, record: Task) => renderTaskStatusChip(record.status),
    },
    {
      title: t('dm_col_remark'),
      key: 'remark',
      ellipsis: true,
      render: (_, record: Task) => renderTaskRemark(record),
    },
    {
      title: t('action'),
      key: 'op',
      width: 44,
      render: (_, record: Task) => {
        // 仅"当前"任务禁用删——那是自己正在盯着跑的；历史 running/pending 允许删（僵尸任务）
        const canDelete = record.task_id !== currentTaskId
          && record.status !== 'running'
          && record.status !== 'pending';
        return (
          <div className="qc-row-actions">
            <Popconfirm
              title={t('dm_del_confirm_title')}
              description={t('dm_del_confirm_desc')}
              okText={t('delete')}
              okButtonProps={{ danger: true }}
              cancelText={t('cancel')}
              disabled={!canDelete}
              onConfirm={() => handleDeleteTask(record.task_id!)}
            >
              <Tooltip title={canDelete ? t('dm_del_record_tip') : t('dm_del_record_disabled_tip')}>
                <button
                  type="button"
                  className="qc-mini-btn qc-icon-only danger"
                  aria-label={canDelete ? t('dm_del_record_tip') : t('dm_del_record_disabled_tip')}
                  disabled={!canDelete || tasksDeletingId === record.task_id}
                >
                  <DeleteOutlined />
                </button>
              </Tooltip>
            </Popconfirm>
          </div>
        );
      },
    },
  ];

  // 展开行：子任务明细（当前任务吃 WS 的 taskProgressList；历史任务按需拉取，走 taskDetailsMap）
  const fetchTaskDetails = async (taskId: string) => {
    if (taskDetailsMap[taskId]) return;
    try {
      const data = await dataApi.getTaskDetails(taskId);
      const details = data?.details;
      if (details) {
        setTaskDetailsMap((prev) => ({ ...prev, [taskId]: details }));
      }
    } catch (error) {
      console.error('Failed to fetch task details:', error);
    }
  };

  const renderTaskDetails = (task: Task) => {
    const externalProgressList = task.task_id === currentTaskId ? taskProgressList : [];
    const cachedList = taskDetailsMap[task.task_id] ?? [];
    const displayList = externalProgressList.length > 0 ? externalProgressList : cachedList;
    if (displayList.length === 0) {
      return (
        <QcEmpty
          icon={<FileSearchOutlined />}
          title={t('dm_no_subtask_details')}
        />
      );
    }
    return (
      // 行内展开面板 chrome（td 9/12 + 面板 margin/padding）由 .qc-exp-panel 统一承担，
      // 与其余五页同形制（demo .bt-exp / .row-exp）
      <div className="qc-exp-panel">
        {displayList.slice(0, isProgressExpanded ? undefined : 5).map((subTask) => {
          // failed>0 表示该品种下载失败: 必须显式标红, 0% 空条无法区分"失败"与"未执行"
          const failed = Number(subTask.failed ?? 0) > 0;
          const statusText = typeof subTask.status === 'string' ? subTask.status : '';
          return (
            <div key={String(subTask.task_key ?? subTask.symbol ?? '')} className="mb-1.5">
              <div className="mb-0.5 flex items-center justify-between">
                <span className="qc-row-chips">
                  <Text className="text-xs font-medium">{String(subTask.symbol ?? '')}</Text>
                  {subTask.interval && <span className="qc-chip quiet qc-mono">{String(subTask.interval)}</span>}
                  {failed && <span className="qc-chip down">{t('dm_st_failed')}</span>}
                </span>
                <span className="qc-mono" style={{ fontSize: 11, color: failed ? 'var(--qc-error)' : 'var(--qc-text-tertiary)' }}>
                  {subTask.percentage?.toFixed(1)}%
                </span>
              </div>
              <span
                className={`qc-prog${(subTask.percentage ?? 0) >= 100 && !failed ? ' done' : ''}`}
                style={{ width: '100%', maxWidth: 420 }}
              >
                <i style={{ width: `${Math.min(100, Math.max(0, subTask.percentage || 0))}%`, background: failed ? 'var(--qc-error)' : undefined }} />
              </span>
              {failed && statusText && (
                <div className="text-[11px] text-error">{statusText}</div>
              )}
            </div>
          );
        })}
        {displayList.length > 5 && (
          <Button
            type="link"
            size="small"
            onClick={() => setIsProgressExpanded(!isProgressExpanded)}
            style={{ padding: 0, fontSize: 12 }}
          >
            {isProgressExpanded ? t('dm_collapse') : t('dm_expand_all', { n: displayList.length })}
          </Button>
        )}
      </div>
    );
  };

  // 渲染自选组侧边栏
  // 渲染数据采集
  // 采集表单的标的下拉数据源：自选组 + 交易所标的（与全站同一个 SymbolSelect 形制）
  const collectionSymbolSource = useMemo(
    () => ({
      dataPools: favoriteGroups.map((group) => ({
        id: group.id,
        name: group.name,
        color: group.color,
        symbols: group.symbolIds ?? [],
      })),
      directSymbols: symbols.map((s) => s.symbol),
    }),
    [favoriteGroups, symbols],
  );

  // A 股日线下载：与加密采集同页签，独立表单（标的下拉走 cn_a 目录，不复用加密标的）
  const handleCnADownload = async () => {
    try {
      const values = await cnAForm.validateFields();
      const range: [dayjs.Dayjs, dayjs.Dayjs] = values.dateRange;
      const instrumentIds: string[] = values.instrumentIds ?? [];
      setCnADownloading(true);
      let added = 0;
      let fetched = 0;
      for (const instrumentId of instrumentIds) {
        const result = await backtestApi.downloadCnADaily({
          instrument_id: instrumentId,
          start_date: range[0].format('YYYY-MM-DD'),
          end_date: range[1].format('YYYY-MM-DD'),
        });
        added += result.rows_added;
        fetched += result.rows_fetched;
      }
      message.success(t('cn_a_data_download_success', { fetched, added }));
    } catch (error) {
      const detail = error instanceof Error ? error.message : t('backtest_unknown_error');
      message.error(detail);
    } finally {
      setCnADownloading(false);
    }
  };

  const renderCollection = () => {
    // 判断当前 data_type 是否需要 interval
    const needInterval = INTERVAL_REQUIRED_KINDS.includes(collectionDataType as DataKind);
    // 期货专属数据（标记/指数/溢价 K线 + fundingRate/openInterest）现货市场没有该数据，spot 选项禁用
    const spotDisabled = FUTURES_ONLY_KINDS.includes(collectionDataType as DataKind);
    // 当前默认 kline + spot，保持与旧行为一致
    return (
    // demo 数据采集页签是单列堆叠：批量采集表单卡 → 工具栏 → 采集任务卡
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* A 股日线下载：主 checkout 的 A 股线加的卡，合并时随 renderCollection 迁进本 pane */}
      <Card className="qc-card" size="small" title={t('cn_a_data_entry_title')}>
        <Alert type="info" showIcon style={{ marginBottom: 12 }} title={t('cn_a_data_entry_hint')} />
        <Form form={cnAForm} layout="vertical">
          <Flex gap="middle" wrap align="flex-start">
            <Form.Item
              name="instrumentIds"
              label={t('backtest_instruments')}
              style={{ minWidth: 320, marginBottom: 0 }}
              rules={[{ required: true, message: t('backtest_instruments_required') }]}
            >
              <SymbolSelect
                mode="multiple"
                source={{
                  dataPools: favoriteGroups.map((group) => ({
                    id: group.id,
                    name: group.name,
                    color: group.color,
                    symbols: group.symbolIds ?? [],
                  })),
                  directSymbols: [],
                }}
                instrumentMode={{ market: 'cn_a' }}
                placeholder={t('cn_a_instruments_placeholder')}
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
                loading={cnADownloading}
                onClick={handleCnADownload}
              >
                {t('cn_a_data_download')}
              </Button>
            </Form.Item>
          </Flex>
        </Form>
      </Card>
      <div>
        <Card
          className="qc-card"
          title={t('dm_new_task_title')}
          extra={
            <span className="qc-card-sub qc-mono">
              {t('dm_kinds_ready_plan', {
                ready: ASSET_CLASS_BY_KEY.crypto.kinds.filter((kind) => kind.status !== 'plan').length,
                plan: ASSET_CLASS_BY_KEY.crypto.kinds.filter((kind) => kind.status === 'plan').length,
              })}
            </span>
          }
        >
          <Form
            form={collectionForm}
            layout="vertical"
            className="qc-form"
            onValuesChange={(changed) => {
              // 切到期货专属数据类型时现货市场承载不了，自动纠正为 U本位，
              // 避免用户先选好 spot 再切类型后旧值残留导致提交非法组合
              if (
                changed.dataType &&
                FUTURES_ONLY_KINDS.includes(changed.dataType) &&
                collectionForm.getFieldValue('market') === 'spot'
              ) {
                collectionForm.setFieldsValue({ market: 'um' });
                message.info(t('dm_msg_auto_switch_um'));
              }
            }}
            initialValues={{
              dateRange: [dayjs().subtract(1, 'month'), dayjs()],
              intervals: ['15m'],
              dataType: 'kline',
              market: 'spot',
              mode: 'inc',
            }}
          >
            {/* demo .dm-frm：字段排成可换行的横向表单，宽屏一行铺开、窄屏自然折行 */}
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0 12px', alignItems: 'flex-start' }}>
            {/* 0) 资产类别（只读 chip）：类别是一级维度，采集页签继承页面壳的 ?asset= */}
            <div className="dm-fld" style={{ marginBottom: 12 }}>
              <div style={{ fontSize: 12, color: 'var(--qc-text-tertiary)', marginBottom: 4 }}>
                {t('dm_form_asset_readonly')}
              </div>
              <span className="qc-chip quiet" style={{ height: 30, display: 'inline-flex', alignItems: 'center' }}>
                {t(ASSET_CLASS_BY_KEY.crypto.labelKey)} · {ASSET_CLASS_BY_KEY.crypto.mark}
              </span>
            </div>
            {/* 0b) 交易所（只读）：加密目前固定 Binance，OKX 未接入 —— 不给假下拉 */}
            <div className="dm-fld" style={{ marginBottom: 12 }}>
              <div style={{ fontSize: 12, color: 'var(--qc-text-tertiary)', marginBottom: 4 }}>
                {t('dm_col_venue')}
              </div>
              <Tooltip title={t('dm_venue_okx_planned')}>
                <span className="qc-chip quiet qc-mono" style={{ height: 30, display: 'inline-flex', alignItems: 'center' }}>
                  {SYSTEM_CONFIG.exchange.toUpperCase()}
                </span>
              </Tooltip>
            </div>
            {/* 1) 数据类型（下拉选择，支持分组） */}
            <Form.Item
              name="dataType"
              label={t('dm_form_datatype')}
              style={{ width: 280, marginBottom: 12 }}
              rules={[{ required: true, message: t('dm_msg_select_datatype') }]}
            >
              <Select
                placeholder={t('dm_msg_select_datatype')}
                className="w-full"
                showSearch
                optionFilterProp="label"
                options={dataTypeOptions}
                popupMatchSelectWidth={false}
              />
            </Form.Item>

            {/* 2) 市场选择（spot / um / cm） */}
            <Form.Item
              name="market"
              label={t('dm_form_market')}
              style={{ width: 250, marginBottom: 12 }}
              rules={[{ required: true, message: t('dm_msg_select_market') }]}
              tooltip={spotDisabled ? t('dm_tooltip_futures_only') : undefined}
            >
              <Segmented
                className="qc-seg"
                options={[
                  { label: t('dm_mkt_spot'), value: 'spot', disabled: spotDisabled },
                  { label: t('dm_mkt_um'), value: 'um' },
                  { label: t('dm_mkt_cm'), value: 'cm' },
                ]}
              />
            </Form.Item>

            {/* 3) symbols 多选 */}
            <Form.Item
              name="symbols"
              label={t('select_symbol_or_group')}
              style={{ width: 340, marginBottom: 12 }}
              rules={[{ required: true, message: t('please_select_symbol_or_group') }]}
            >
              <SymbolSelect
                mode="multiple"
                placeholder={t('select_symbol_or_group_placeholder')}
                source={collectionSymbolSource}
              />
            </Form.Item>

            {/* 4) 仅 K 线类显示 intervals */}
            {needInterval && (
              <Form.Item
                name="intervals"
                label={t('interval')}
                style={{ width: 220, marginBottom: 12 }}
                rules={[{ required: true, message: t('please_select_interval') }]}
              >
                <Select
                  mode="multiple"
                  placeholder={t('select_interval_placeholder')}
                  options={[
                    { value: '1m', label: t('interval_1m') },
                    { value: '5m', label: t('interval_5m') },
                    { value: '15m', label: t('interval_15m') },
                    { value: '30m', label: t('interval_30m') },
                    { value: '1h', label: t('interval_1h') },
                    { value: '4h', label: t('interval_4h') },
                    { value: '1d', label: t('interval_1d') },
                  ]}
                />
              </Form.Item>
            )}

            {/* 5) 时间范围 */}
            <Form.Item
              name="dateRange"
              label={t('date_range')}
              style={{ width: 330, marginBottom: 12 }}
              rules={[{ required: true, message: t('please_select_date_range') }]}
            >
              <RangePicker className="w-full" />
            </Form.Item>

            {/* 模式：inc 按水位续传 / full 重置区间（后端 mode 字段，默认 inc） */}
            <Form.Item
              name="mode"
              label={t('dm_form_mode')}
              style={{ width: 200, marginBottom: 12 }}
            >
              <Segmented
                className="qc-seg"
                options={[
                  { label: t('dm_mode_inc'), value: 'inc' },
                  { label: t('dm_mode_full'), value: 'full' },
                ]}
              />
            </Form.Item>

            {/* 并发数：驱动 symbol 层线程数与单 symbol 日期分片并行数（后端夹紧 1-8） */}
            <Form.Item
              name="maxWorkers"
              label={t('dm_concurrency')}
              style={{ width: 120, marginBottom: 12 }}
              initialValue={4}
              tooltip={t('dm_tooltip_workers')}
            >
              <InputNumber min={1} max={8} step={1} precision={0} style={{ width: 120 }} />
            </Form.Item>

            <Form.Item style={{ marginBottom: 12 }}>
              <Button
                type="primary"
                icon={<DownloadOutlined />}
                onClick={handleBatchCollection}
              >
                {t('dm_start_collect_type', { type: DATA_KIND_LABEL[collectionDataType as keyof typeof DATA_KIND_LABEL] || collectionDataType })}
              </Button>
            </Form.Item>
            </div>
          </Form>
          <div className="qc-footnote">
            <span>{t('dm_collect_footnote')}</span>
          </div>
        </Card>
      </div>

      {/* 采集规则三卡（demo .dm-rules）：采集窗口 / 增量水位 / 数据源，内容随资产类别走 descriptor */}
      {(ASSET_CLASS_BY_KEY.crypto.rules ?? []).length > 0 && (
        <div className="dm-rules">
          {(ASSET_CLASS_BY_KEY.crypto.rules ?? []).map((rule) => (
            <div className="dm-rule" key={rule.labelKey}>
              <div className="lb">{t(rule.labelKey)}</div>
              <div className="v">{t(rule.valueKey)}</div>
            </div>
          ))}
        </div>
      )}

      <div>
          {/* 工具栏 §6.6：搜索（已加载行前端过滤） + 状态 ichip + 右侧计数 */}
          <PageToolbar
            search={{
              value: taskSearchText,
              onChange: (value) => {
                setTaskSearchText(value);
                // §6.6 过滤后页码归 1
                setTaskSearchPage(1);
              },
              placeholder: t('dm_search_tasks'),
              ariaLabel: t('dm_search_tasks'),
            }}
            filters={
              <div role="group" aria-label={t('filter_status')} style={{ display: 'contents' }}>
                {[
                  { value: 'all', i18nKey: 'dm_all' },
                  { value: 'completed', i18nKey: 'dm_st_completed' },
                  { value: 'running', i18nKey: 'dm_st_running' },
                  { value: 'failed', i18nKey: 'dm_st_failed' },
                ].map((chip) => (
                  <button
                    key={chip.value}
                    type="button"
                    className={`qc-ichip${taskStatusFilter === chip.value ? ' qc-ichip-on' : ''}`}
                    onClick={() => {
                      setTaskStatusFilter(chip.value);
                      // 服务端状态过滤 + 页码归 1
                      fetchCollectionTasks({ page: 1 });
                    }}
                  >
                    {t(chip.i18nKey)}
                  </button>
                ))}
              </div>
            }
            count={(() => {
              // 与 DataTable 分页条的钳制口径一致；0 条时按 demo 显示「0 / 共 0」
              const total = isTaskSearching ? searchedTasks.length : tasksTotal;
              if (total === 0) return t('shown_range', { start: 0, end: 0, total: 0 });
              const rawPage = isTaskSearching ? taskSearchPage : tasksPage;
              const page = Math.min(Math.max(1, rawPage), Math.max(1, Math.ceil(total / tasksPageSize)));
              return t('shown_range', {
                start: (page - 1) * tasksPageSize + 1,
                end: Math.min(page * tasksPageSize, total),
                total,
              });
            })()}
            actions={
              <Button
                icon={<ReloadOutlined />}
                onClick={() => fetchCollectionTasks({ page: tasksPage })}
                loading={taskListLoading}
              >
                {t('refresh')}
              </Button>
            }
          />
        <Card
          className="qc-card"
          title={t('collection_tasks')}
          extra={
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10 }}>
              <span className="qc-card-sub qc-mono">
                {t('dm_tasks_card_hint', { asset: t(ASSET_CLASS_BY_KEY.crypto.labelKey) })}
              </span>
              <span className="qc-count-chip qc-mono">{t('dm_total_n', { n: tasksTotal })}</span>
            </span>
          }
        >


          <DataTable<Task>
            className="qc-tasks-table"
            columns={taskColumns}
            dataSource={visibleTasks}
            rowKey="task_id"
            loading={taskListLoading}
            remote={!isTaskSearching}
            scroll={{ x: 560 }} // 与左侧表单卡同排（容器常 ≈560px）；合并后固定宽合计 ≈332px（展开 40 + 任务 176 + 状态 72 + 操作 44），备注列吃剩余，480 起窄窗口也能保住操作列不被切
            expandable={{
              columnWidth: 40,
              expandedRowRender: renderTaskDetails,
              onExpand: (expanded, record) => {
                if (expanded && record.task_id !== currentTaskId) {
                  void fetchTaskDetails(record.task_id);
                }
              },
            }}
            pagination={visibleTasks.length > 0 ? {
              current: isTaskSearching ? taskSearchPage : tasksPage,
              pageSize: tasksPageSize,
              total: isTaskSearching ? searchedTasks.length : tasksTotal,
              showSizeChanger: false,
              onChange: (page) => {
                if (isTaskSearching) {
                  setTaskSearchPage(page);
                } else {
                  fetchCollectionTasks({ page });
                }
              },
            } : false}
            emptyTitle={isTaskSearching
              ? t('dm_search_no_match', { q: taskSearchText.trim() })
              : taskStatusFilter !== 'all' ? t('dm_no_tasks_for_status') : t('no_collection_tasks')}
            emptyDescription={isTaskSearching || taskStatusFilter !== 'all' ? undefined : t('dm_tasks_empty_hint')}
          />

          <div className="qc-footnote">
            <span>{t('dm_tasks_footnote')}</span>
          </div>
        </Card>
      </div>
    </div>
    );
  };

  // 质量概览 KPI 计数与占比（分母=已检测数，是纯展示算术；语义=归档覆盖三态）
  // 资产类别切换：保留当前 tab（四个 tab 在各类别下语义一致），
  // 清掉只属于上一个类别的行内展开与勾选，避免串味。

    useImperativeHandle(ref, () => ({ beginTask, startSingle }));

    return renderCollection();
  },
);
