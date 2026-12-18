import { useEffect, useState, useMemo, useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import {
  Button,
  Card,
  Spin,
  Tooltip,
  Popconfirm,
  Row,
  Col,
  Space,
  Alert,
  Select,
  Modal,
  App,
  Dropdown,
  Checkbox,
  Flex,
  Pagination,
  type TablePaginationConfig,
} from 'antd';
import {
  PlusOutlined,
  ReloadOutlined,
  PlayCircleOutlined,
  StopOutlined,
  EditOutlined,
  DeleteOutlined,
  CaretRightOutlined,
  FileTextOutlined,
  EyeOutlined,
  MoreOutlined,
  CheckSquareOutlined,
  BorderOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import { useWorkerStore } from '../../store/workerStore';
import { WorkerCreateModal, WorkerEditModal, WorkerLogsPanel, WorkerPnlChart } from '../../components/worker';
import StartPlanConfirm from '../../components/worker/StartPlanConfirm';
import { triggerOptimize } from '../../api/workerApi';
import { strategyApi } from '../../api';
import type { Worker as WorkerType, ApiResponse } from '../../types/worker';
import { WorkerStatusText } from '../../types/worker';
import PageContainer from '@/components/PageContainer';
import PageToolbar from '@/components/ui/PageToolbar';
import DataTable, { QcEmpty } from '@/components/ui/DataTable';
import { ExpandableCardGrid } from '@/components/ui/ExpandableCardGrid';
import { setPageTitle } from '@/utils/pageTitle';
import { QUANT_COLORS } from '@/utils/colors';
import { useGlobalPageSize } from '../../hooks/useGlobalPageSize';
import { useViewType } from '../../hooks/useViewType';
import { PAGE_SIZE_OPTIONS } from '../../constants/pagination';
import { workerStatusChip } from '../../components/worker/statusChip';
import { formatLeverage, formatTimestamp } from '../../utils/format';
import { formatWorkerRuntime } from './workerRuntime';
import { PlanSummaryChips } from './WorkerPricePlanTab';
import { QcTooltip } from '@/components/ui/QcTooltip';

const Worker = () => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { message: apiMessage, modal } = App.useApp();

  // Store state and actions
  // 注意：详情展示已移交 /strategy-worker/:id 独立页（WorkerDetail），
  // 本页不再维护 selectedWorker / performance / trades 等右侧面板数据
  const {
    workers,
    loading,
    error,
    fetchWorkers,
    deleteWorker,
    startWorker,
    stopWorker,
    restartWorker,
    batchStartWorkers,
    batchStopWorkers,
    batchRestartWorkers,
    clearErrors,
  } = useWorkerStore();

  // Local state
  const [createModalVisible, setCreateModalVisible] = useState(false);
  const [editModalVisible, setEditModalVisible] = useState(false);
  const [workerToEdit, setWorkerToEdit] = useState<WorkerType | null>(null);
  const [searchKeyword, setSearchKeyword] = useState('');
  const [statusFilter, setStatusFilter] = useState<string>('');
  // 视图类型：跟随系统设置「默认展示类型」，页面不提供切换
  const viewType = useViewType();
  // 列表/卡片共用一份分页状态（与策略管理一致）；pageSize 来自全局配置（条数切换器即全站开关）
  const [pageSize, setPageSize] = useGlobalPageSize();
  const [pagination, setPagination] = useState<TablePaginationConfig>(() => ({
    current: 1,
    pageSize,
    showSizeChanger: true,
    pageSizeOptions: PAGE_SIZE_OPTIONS,
    showTotal: (total) => t('total_items', { total }),
  }));

  // 全局条数变化（设置页/其他页面改动）实时同步到本页分页状态
  useEffect(() => {
    setPagination((p) => ({ ...p, pageSize }));
  }, [pageSize]);

  // 批量操作状态
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([]);
  const [batchOperationLoading, setBatchOperationLoading] = useState(false);

  // 单个 Worker 操作提交状态（防重复点击 + loading 反馈）
  const [submittingWorkerIds, setSubmittingWorkerIds] = useState<Set<number>>(new Set());

  // 日志面板状态
  const [logsPanelVisible, setLogsPanelVisible] = useState(false);
  const [logsWorkerId, setLogsWorkerId] = useState<number | null>(null);

  // 行内展开：单键（同一时刻只展开一行），初始 null = 初次加载不自动展开
  const [expandedId, setExpandedId] = useState<number | null>(null);
  // 失败原因直接来自列表接口的 _error_message（后端已随状态快照带出，无需展开时单查详情）
  const errorMessages = useMemo(() => {
    const map: Record<number, string> = {};
    for (const w of workers) {
      if (w.status === 'error' && w._error_message) map[w.id] = w._error_message;
    }
    return map;
  }, [workers]);

  const toggleExpand = useCallback((worker: WorkerType) => {
    setExpandedId(expandedId === worker.id ? null : worker.id);
  }, [expandedId]);

  // 策略详情：跳策略管理并定位展开该策略（与回测中心「查看策略」跳转同一交互闭环）
  const gotoStrategy = useCallback((worker: WorkerType) => {
    const name = worker.strategy_info?.name;
    if (!name) return;
    navigate(`/strategy-management?focus=${encodeURIComponent(name)}`);
  }, [navigate]);

  // 筛选 / 搜索 / 翻页变化 → 收起（面板与已被筛掉的行否则会失联）
  // 取原始值做依赖：pagination.current 是对象成员，eslint 的 exhaustive-deps 不把它当合法依赖
  const pageCurrent = (pagination.current as number) || 1;
  const pageSizeCurrent = (pagination.pageSize as number) || pageSize;

  useEffect(() => {
    setExpandedId(null);
  }, [searchKeyword, statusFilter, pageCurrent, pageSizeCurrent]);

  // Esc 收起：行/面板内的焦点节点不一定冒泡到行 onKeyDown，挂文档级兜底
  useEffect(() => {
    if (expandedId === null) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setExpandedId(null);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [expandedId]);

  // Set page title
  useEffect(() => {
    setPageTitle(t('strategy_agent'));
  }, [t]);

  // Initial data fetch
  useEffect(() => {
    fetchWorkers();
    // Set up auto-refresh interval
    const interval = setInterval(() => {
      // 轮询静默刷新：整页 Spin 只留给显式操作，周期性拉数据不遮页面
      fetchWorkers(undefined, true);
    }, 30000); // Refresh every 30 seconds
    return () => clearInterval(interval);
  }, [fetchWorkers]);

  // Filter workers based on search and status
  const filteredWorkers = useMemo(() => {
    return workers.filter((worker) => {
      const matchesSearch = !searchKeyword ||
        worker.name.toLowerCase().includes(searchKeyword.toLowerCase()) ||
        worker.trading_config?.instruments_config?.instrument_ids?.some(
          (instrumentId) => instrumentId.toLowerCase().includes(searchKeyword.toLowerCase())
        );
      const matchesStatus = !statusFilter || worker.status === statusFilter;
      return matchesSearch && matchesStatus;
    });
  }, [workers, searchKeyword, statusFilter]);

  // Status statistics
  const statusStats = useMemo(() => {
    const totalProfit = workers.reduce((sum, w) => sum + (w.total_profit || 0), 0);
    return {
      total: workers.length,
      running: workers.filter(w => w.status === 'running').length,
      // paused 是后端真实状态（worker_state.py PAUSED），不计入任何一档会让四项之和 ≠ 任务数
      paused: workers.filter(w => w.status === 'paused').length,
      stopped: workers.filter(w => w.status === 'stopped').length,
      error: workers.filter(w => w.status === 'error').length,
      totalProfit,
    };
  }, [workers]);

  // 筛选条件变化时回到第一页（避免过滤后停留在超出范围的页码）
  const gotoPage1 = () => setPagination((p) => ({ ...p, current: 1 }));

  // ============================================
  // 单个 Worker 启动：价格计划探测 → 确认弹窗 → 实际启动
  // ============================================

  // 实际启动动作（原 handleStart 主体，防抖/错误分类/成功提示原样保留）：
  // refPrice 有值时随启动请求固化价格计划锚点（无计划策略不传，行为不变）；
  // 多标的场景传 { symbol: price } 映射，由后端按标的各落一份固化快照
  const doStart = useCallback(
    async (worker: WorkerType, refPrice?: number | Record<string, number | null>) => {
      // 防重复点击
      if (submittingWorkerIds.has(worker.id)) return;
      setSubmittingWorkerIds((prev) => new Set(prev).add(worker.id));

      try {
        await startWorker(worker.id, refPrice);
        apiMessage.success(t('worker_start_success'));
      } catch (error) {
        const errorMsg = error instanceof Error ? error.message || error.toString() : error != null ? String(error) : t('unknown_error');

        if (
          errorMsg.includes('非法状态转换') ||
          errorMsg.includes('can_transition') ||
          errorMsg.includes('cannot transition')
        ) {
          apiMessage.warning({
            content: (
              <div>
                <div><strong>{worker.name}</strong> {t('worker_cannot_start_now')}</div>
                <div style={{ fontSize: 12, color: 'var(--qc-text-secondary)', marginTop: 4 }}>
                  {t('worker_reason_label', { message: errorMsg })}
                </div>
              </div>
            ),
            duration: 5,
          });
        } else if (errorMsg.includes('already running') || errorMsg.includes('已在运行')) {
          apiMessage.info(t('worker_already_running', { name: worker.name }));
        } else {
          apiMessage.error(t('worker_start_failed', { message: errorMsg }));
        }
      } finally {
        setSubmittingWorkerIds((prev) => {
          const next = new Set(prev);
          next.delete(worker.id);
          return next;
        });
      }
    },
    [startWorker, t, apiMessage, submittingWorkerIds],
  );

  const handleStart = useCallback(
    async (worker: WorkerType) => {
      if (submittingWorkerIds.has(worker.id)) return;

      // 价格计划探测：拉策略详情看 has_price_plan（POST /strategy/detail）；
      // 探测失败按无计划处理——预览层故障不得阻断启动，直接走原行为
      const name = worker.strategy_info?.name;
      let hasPlan = false;
      if (name) {
        try {
          const detail = (await strategyApi.getStrategyDetail(name)) as {
            has_price_plan?: boolean;
          } | null;
          hasPlan = !!detail?.has_price_plan;
        } catch {
          hasPlan = false;
        }
      }
      if (!hasPlan) {
        await doStart(worker);
        return;
      }

      // 有计划：确认弹窗。onOk 返回 rejection 时 antd 保持弹窗打开，形成「必须填参考价才能启动」闭环。
      // 取价标的 = worker 全量标的；确认弹窗逐个静默取价写入 refPricesRef，onOk 按标的上报。
      // params：worker 创建时的策略参数覆盖（config.strategy_params），预览仅展示；启动固化走后端完整合并。
      const instrumentIds = worker.trading_config?.instruments_config?.instrument_ids ?? [];
      const workerParams = (worker.config?.strategy_params ?? {}) as Record<string, unknown>;
      const refPricesRef: { current: Record<string, number | null> } = {
        current: Object.fromEntries(instrumentIds.map((instrumentId) => [instrumentId, null])),
      };
      modal.confirm({
        title: t('pricePlan.worker_confirm_title', { name: worker.name }),
        width: 520,
        icon: null,
        content: (
          <StartPlanConfirm
            strategyName={name as string}
            instrumentIds={instrumentIds}
            venue={worker.trading_config?.venue ?? null}
            instrumentClass={worker.trading_config?.instrument_class ?? null}
            params={workerParams}
            paramsByInstrument={
              (worker.config?.strategy_params_by_instrument ?? {}) as Record<string, Record<string, unknown>>
            }
            refPricesRef={refPricesRef}
          />
        ),
        onOk: async () => {
          // 首标的参考价缺失即阻断（与后端「必须有锚点才固化」契约一致）
          const first = instrumentIds[0];
          if (!first || refPricesRef.current[first] == null) {
            apiMessage.warning(t('pricePlan.worker_ref_price_required'));
            throw new Error('ref_price required');
          }
          await doStart(worker, refPricesRef.current);
        },
      });
    },
    [submittingWorkerIds, doStart, modal, t, apiMessage],
  );

  const handleStop = useCallback(async (worker: WorkerType) => {
    if (submittingWorkerIds.has(worker.id)) return;
    setSubmittingWorkerIds((prev) => new Set(prev).add(worker.id));

    try {
      await stopWorker(worker.id);
      apiMessage.success(t('worker_stop_success'));
    } catch (error) {
      const errorMsg = error instanceof Error ? error.message || error.toString() : error != null ? String(error) : t('unknown_error');

      if (
        errorMsg.includes('非法状态转换') ||
        errorMsg.includes('can_transition') ||
        errorMsg.includes('cannot transition')
      ) {
        apiMessage.warning({
          content: (
            <div>
              <div><strong>{worker.name}</strong> {t('worker_cannot_stop_now')}</div>
              <div style={{ fontSize: 12, color: 'var(--qc-text-secondary)', marginTop: 4 }}>
                {t('worker_reason_label', { message: errorMsg })}
              </div>
            </div>
          ),
          duration: 5,
        });
      } else if (errorMsg.includes('already stopped') || errorMsg.includes('已停止')) {
        apiMessage.info(t('worker_already_stopped', { name: worker.name }));
      } else {
        apiMessage.error(t('worker_stop_failed', { message: errorMsg }));
      }
    } finally {
      setSubmittingWorkerIds((prev) => {
        const next = new Set(prev);
        next.delete(worker.id);
        return next;
      });
    }
  }, [stopWorker, t, apiMessage, submittingWorkerIds]);

  const handleRestart = useCallback(async (worker: WorkerType) => {
    // 行级防抖 loading：重启是后台异步编排（接口立即返回 stopping），
    // 转圈只应出现在该 Worker 的按钮上，不得遮罩整个列表
    if (submittingWorkerIds.has(worker.id)) return;
    setSubmittingWorkerIds((prev) => new Set(prev).add(worker.id));
    try {
      const success = await restartWorker(worker.id);
      if (success) {
        apiMessage.success(t('worker_restart_success'));
      }
    } finally {
      setSubmittingWorkerIds((prev) => {
        const next = new Set(prev);
        next.delete(worker.id);
        return next;
      });
    }
  }, [restartWorker, t, apiMessage, submittingWorkerIds]);

  const handleOptimize = useCallback(async (worker: WorkerType) => {
    try {
      const result = await triggerOptimize(worker.id);
      const data = result as ApiResponse<{ strategy_type?: string }>;
      apiMessage.success(t('worker_optimize_success', { type: data?.data?.strategy_type || 'rule' }));
      fetchWorkers();
    } catch (error) {
      apiMessage.error(t('worker_optimize_failed', { message: error instanceof Error ? error.message : t('unknown_error') }));
    }
  }, [apiMessage, fetchWorkers, t]);

  // ============================================
  // 批量操作处理函数
  // ============================================

  const handleBatchStart = useCallback(async () => {
    if (selectedRowKeys.length === 0) return;
    setBatchOperationLoading(true);
    try {
      const result = await batchStartWorkers(selectedRowKeys.map(Number));
      const successCount = result?.success?.length || 0;
      const failCount = Object.keys(result?.failed || {}).length;

      if (failCount === 0) {
        apiMessage.success(t('worker_batch_start_success', { total: successCount }));
      } else {
        apiMessage.warning(
          t('worker_batch_start_partial', { success: successCount, fail: failCount }),
          5
        );
        // 注：BatchOperationResponse 仅含 success/failed/total，无 results 明细字段，
        // 失败详情由 failed 映射 (workerId -> 错误信息) 提供
      }
      setSelectedRowKeys([]);
    } catch (error) {
        apiMessage.error(t('worker_batch_start_failed', { message: error instanceof Error ? error.message : String(error) }));
    } finally {
      setBatchOperationLoading(false);
    }
  }, [selectedRowKeys, batchStartWorkers, apiMessage, t]);

  const handleBatchStop = useCallback(async () => {
    if (selectedRowKeys.length === 0) return;
    setBatchOperationLoading(true);
    try {
      const result = await batchStopWorkers(selectedRowKeys.map(Number));
      const successCount = result?.success?.length || 0;
      const failCount = Object.keys(result?.failed || {}).length;

      if (failCount === 0) {
        apiMessage.success(t('worker_batch_stop_success', { total: successCount }));
      } else {
        apiMessage.warning(
          t('worker_batch_stop_partial', { success: successCount, fail: failCount }),
          5
        );
      }
      setSelectedRowKeys([]);
    } catch (error) {
      apiMessage.error(t('worker_batch_stop_failed', { message: error instanceof Error ? error.message : String(error) }));
    } finally {
      setBatchOperationLoading(false);
    }
  }, [selectedRowKeys, batchStopWorkers, apiMessage, t]);

  const handleBatchRestart = useCallback(async () => {
    if (selectedRowKeys.length === 0) return;
    setBatchOperationLoading(true);
    try {
      const result = await batchRestartWorkers(selectedRowKeys.map(Number));
      const successCount = result?.success?.length || 0;
      const failCount = Object.keys(result?.failed || {}).length;

      if (failCount === 0) {
        apiMessage.success(t('worker_batch_restart_success', { total: successCount }));
      } else {
        apiMessage.warning(
          t('worker_batch_restart_partial', { success: successCount, fail: failCount }),
          5
        );
      }
      setSelectedRowKeys([]);
    } catch (error) {
      apiMessage.error(t('worker_batch_restart_failed', { message: error instanceof Error ? error.message : String(error) }));
    } finally {
      setBatchOperationLoading(false);
    }
  }, [selectedRowKeys, batchRestartWorkers, apiMessage, t]);

  const handleDelete = useCallback(async (worker: WorkerType) => {
    const success = await deleteWorker(worker.id);
    if (success) {
      apiMessage.success(t('worker_delete_success'));
    }
  }, [deleteWorker, t, apiMessage]);

  const handleEdit = useCallback((worker: WorkerType) => {
    setWorkerToEdit(worker);
    setEditModalVisible(true);
  }, []);

  const handleRefresh = useCallback(() => {
    fetchWorkers();
    apiMessage.success(t('refresh_success'));
  }, [fetchWorkers, t, apiMessage]);

  const handleCreateSuccess = useCallback(() => {
    setCreateModalVisible(false);
    fetchWorkers();
  }, [fetchWorkers]);

  const handleEditSuccess = useCallback(() => {
    setEditModalVisible(false);
    setWorkerToEdit(null);
    fetchWorkers();
  }, [fetchWorkers]);

  // 查看日志
  const handleViewLogs = useCallback((worker: WorkerType) => {
    setLogsWorkerId(worker.id);
    setLogsPanelVisible(true);
  }, []);

  // 关闭日志面板
  const handleCloseLogsPanel = useCallback(() => {
    setLogsPanelVisible(false);
    setLogsWorkerId(null);
  }, []);

  // 卡片批量勾选
  const toggleSelectRow = (id: number, checked: boolean) => {
    setSelectedRowKeys((prev) =>
      checked ? [...prev, id] : prev.filter((key) => key !== id),
    );
  };

  // Render statistics cards — §6.4 KPI：label 11 fg-4 → mono 22/650 → 真值副标；
  // 计数类恒中性，仅「总盈亏」按方向染涨跌色（幅度/计数不染色）
  const renderStatistics = () => (
    <div className="qc-kpi-grid" style={{ marginBottom: 12 }}>
      <div className="qc-kpi">
        <div className="qc-kpi-top"><span className="qc-kpi-lb">{t('total_tasks')}</span></div>
        <div className="qc-kpi-num">{statusStats.total}</div>
        <div className="qc-kpi-sub">
          {t('wt_kpi_sub_tasks', { running: statusStats.running, paused: statusStats.paused, stopped: statusStats.stopped, error: statusStats.error })}
        </div>
      </div>
      <div className="qc-kpi">
        <div className="qc-kpi-top"><span className="qc-kpi-lb">{t('running')}</span></div>
        <div className="qc-kpi-num">{statusStats.running}</div>
      </div>
      <div className="qc-kpi">
        <div className="qc-kpi-top"><span className="qc-kpi-lb">{t('stopped')}</span></div>
        <div className="qc-kpi-num">{statusStats.stopped}</div>
      </div>
      <div className="qc-kpi">
        <div className="qc-kpi-top"><span className="qc-kpi-lb">{t('total_profit')}</span></div>
        <div className={`qc-kpi-num${statusStats.totalProfit > 0 ? ' up' : statusStats.totalProfit < 0 ? ' down' : ''}`}>
          {statusStats.totalProfit > 0 ? '+' : ''}${statusStats.totalProfit.toFixed(2)}
        </div>
        <div className="qc-kpi-sub">{t('wt_kpi_sub_pnl', { total: workers.length })}</div>
      </div>
    </div>
  );

  // 状态 → §6.2 chip（映射收口在 ./statusChip，详情页/交易 tab 共用）
  const renderStatusChip = (status: WorkerType['status']) =>
    workerStatusChip(status, t(WorkerStatusText[status]));

  // 策略类型：列表接口的 strategy_type 在根层常为空，真值收在 strategy_info 里 —— 两处都读
  const workerKind = (worker: WorkerType) => worker.strategy_type || worker.strategy_info?.strategy_type;

  // 策略类型 chip：rule/rl 两档与卡片视图、回测列表同形制（info/pri）；
  // 取不到（策略已删/字段缺）显示占位 —— 不按策略名猜类型
  // small=true：列表名称格内的 9px 徽章（类型不再独占一列）
  const TYPE_CHIP_SM: React.CSSProperties = { fontSize: 9, padding: '2px 5px' };

  const renderTypeChip = (worker: WorkerType, small = false) => {
    const kind = workerKind(worker);
    const style = small ? TYPE_CHIP_SM : undefined;
    if (kind === 'rl') return <span className="qc-chip pri" style={style}>{t('bt_kind_rl')}</span>;
    if (kind === 'rule') return <span className="qc-chip info" style={style}>{t('worker_rule_tag')}</span>;
    return <span className="qc-mono qc-cell-none">—</span>;
  };

  // 工具栏：§6.6 PageToolbar（搜索 + 状态筛选 + 计数 + 操作）
  const renderToolbar = () => {
    const current = (pagination.current as number) || 1;
    const currentSize = (pagination.pageSize as number) || pageSize;
    const start = filteredWorkers.length === 0 ? 0 : (current - 1) * currentSize + 1;
    const end = Math.min(current * currentSize, filteredWorkers.length);
    return (
      <PageToolbar
        search={{
          value: searchKeyword,
          onChange: (value) => {
            setSearchKeyword(value);
            gotoPage1();
          },
          placeholder: t('search_worker'),
          ariaLabel: t('search_worker'),
        }}
        filters={
          <Select
            style={{ width: 120 }}
            aria-label={t('filter_by_status')}
            placeholder={t('filter_by_status')}
            allowClear
            value={statusFilter || undefined}
            onChange={(v) => {
              setStatusFilter(v || '');
              gotoPage1();
            }}
            options={[
              { value: 'running', label: t('running') },
              // paused 为后端真实状态（worker_state.py PAUSED='paused'），机制与现有档一致：worker.status 精确匹配
              { value: 'paused', label: t('paused') },
              { value: 'stopped', label: t('stopped') },
              { value: 'error', label: t('error') },
            ]}
          />
        }
        count={t('shown_range', { start, end, total: filteredWorkers.length })}
        actions={
          <>
            <Button icon={<ReloadOutlined />} onClick={handleRefresh} style={{ height: 30 }}>
              {t('refresh')}
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateModalVisible(true)} style={{ height: 30 }}>
              {t('create_worker')}
            </Button>
          </>
        }
      />
    );
  };

  // 批量操作工具栏 - 仅在选中 Worker 时显示
  // 形制：选中态 primary 5% tint 底 + 45% 边（§2.3 表格选中行同源公式），不再用渐变信息蓝
  const renderBatchBar = () => (
    <div
      style={{
        marginBottom: 12,
        padding: '10px 14px',
        background: 'color-mix(in srgb, var(--qc-primary) 5%, var(--qc-surface))',
        border: '1px solid color-mix(in srgb, var(--qc-primary) 45%, transparent)',
        borderRadius: 10,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: 8,
        flexWrap: 'wrap',
      }}
    >
      <span style={{ fontSize: 12.5, color: 'var(--qc-text-secondary)', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
        <CheckSquareOutlined style={{ color: 'var(--qc-primary)' }} />
        {t('worker_selected_prefix')}
        <span className="qc-count-chip">{selectedRowKeys.length}</span>
        {t('worker_selected_suffix')}
      </span>
      <Space size="small" wrap>
        <Button
          type="primary"
          size="small"
          icon={<PlayCircleOutlined />}
          loading={batchOperationLoading}
          onClick={handleBatchStart}
        >
          {t('worker_batch_start')}
        </Button>
        <Button
          danger
          size="small"
          icon={<StopOutlined />}
          loading={batchOperationLoading}
          onClick={handleBatchStop}
        >
          {t('worker_batch_stop')}
        </Button>
        <Button
          size="small"
          icon={<ReloadOutlined />}
          loading={batchOperationLoading}
          onClick={handleBatchRestart}
        >
          {t('worker_batch_restart')}
        </Button>
        <Button
          size="small"
          icon={<BorderOutlined />}
          onClick={() => setSelectedRowKeys([])}
        >
          {t('worker_cancel_selection')}
        </Button>
      </Space>
    </div>
  );

  // 卡片右上角操作：勾选 + 编辑 + 删除（所有视图通用）
  // 卡片整卡可点（展开详情），操作区自行吃掉冒泡，避免勾选/编辑/删除连带展开
  const renderCardExtra = (worker: WorkerType) => (
    <Space size={4} onClick={(e) => e.stopPropagation()}>
      <Checkbox
        checked={selectedRowKeys.includes(worker.id)}
        onChange={(e) => toggleSelectRow(worker.id, e.target.checked)}
      />
      <Tooltip title={t('edit')}>
        <Button
          type="text"
          size="small"
          icon={<EditOutlined />}
          onClick={() => handleEdit(worker)}
        />
      </Tooltip>
      <Popconfirm
        title={t('confirm_delete_worker')}
        onConfirm={() => handleDelete(worker)}
        okText={t('yes')}
        cancelText={t('no')}
      >
        <Tooltip title={t('delete')}>
          <Button type="text" size="small" danger icon={<DeleteOutlined />} />
        </Tooltip>
      </Popconfirm>
    </Space>
  );

  // 卡片操作按钮：启停/详情/优化/重启/日志（§6.1 danger 变体：tint 描边而非实色填充）
  const renderCardActions = (worker: WorkerType) => (
    <Row gutter={[8, 8]} onClick={(e) => e.stopPropagation()}>
      <Col span={12}>
        {worker.status === 'stopped' ? (
          <Button
            type="primary"
            size="small"
            icon={<CaretRightOutlined />}
            loading={submittingWorkerIds.has(worker.id)}
            disabled={submittingWorkerIds.has(worker.id)}
            onClick={() => handleStart(worker)}
            style={{ width: '100%' }}
          >
            {t('start')}
          </Button>
        ) : (
          <Popconfirm
            title={t('confirm_stop_worker')}
            onConfirm={() => handleStop(worker)}
            okText={t('yes')}
            cancelText={t('no')}
            disabled={submittingWorkerIds.has(worker.id)}
          >
            <Button
              danger
              size="small"
              icon={<StopOutlined />}
              loading={submittingWorkerIds.has(worker.id)}
              style={{ width: '100%' }}
            >
              {t('stop')}
            </Button>
          </Popconfirm>
        )}
      </Col>
      <Col span={12}>
        <Button
          size="small"
          icon={<EyeOutlined />}
          onClick={() => navigate(`/strategy-worker/${worker.id}`)}
          style={{ width: '100%' }}
        >
          {t('detail')}
        </Button>
      </Col>
      {worker.status === 'running' && (
        <Col span={24}>
          <Button
            size="small"
            type="dashed"
            icon={<ThunderboltOutlined />}
            onClick={() => handleOptimize(worker)}
            style={{ width: '100%' }}
          >
            {t('auto_optimize')}
          </Button>
        </Col>
      )}
      {worker.status === 'running' ? (
        <>
          <Col span={12}>
            <Button
              size="small"
              icon={<ReloadOutlined />}
              loading={submittingWorkerIds.has(worker.id)}
              onClick={() => handleRestart(worker)}
              style={{ width: '100%' }}
            >
              {t('restart')}
            </Button>
          </Col>
          <Col span={12}>
            <Button
              size="small"
              icon={<FileTextOutlined />}
              onClick={() => handleViewLogs(worker)}
              style={{ width: '100%' }}
            >
              {t('logs')}
            </Button>
          </Col>
        </>
      ) : (
        <Col span={24}>
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={submittingWorkerIds.has(worker.id)}
            onClick={() => handleRestart(worker)}
            style={{ width: '100%' }}
          >
            {t('restart')}
          </Button>
        </Col>
      )}
    </Row>
  );

  // 信息行：左标签（12px fg-3）右 mono 值（§6.5 标识 mono）
  const infoRow = (label: string, node: React.ReactNode) => (
    <Flex justify="space-between" align="center" gap={8}>
      <span style={{ color: 'var(--qc-text-tertiary)', fontSize: 12 }}>{label}</span>
      {node}
    </Flex>
  );

  // 卡片视图 — §6.3 卡片 + §6.2 chip + §6.7 分页条
  const renderCardView = () => {
    const current = (pagination.current as number) || 1;
    const currentSize = (pagination.pageSize as number) || pageSize;
    const pageData = filteredWorkers.slice((current - 1) * currentSize, current * currentSize);
    const pgChange = (page: number, size: number) => {
      if (size !== pageSize) setPageSize(size);
      setPagination((p) => ({ ...p, current: page, pageSize: size }));
    };

    if (!pageData.length) {
      return (
        <QcEmpty
          title={t('no_workers')}
          action={
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateModalVisible(true)}>
              {t('create_worker')}
            </Button>
          }
        />
      );
    }

    return (
      <>
        {/* 卡片与列表共用同一块详情面板：ExpandableCardGrid 把面板插到被点卡片所在视觉行之后（跨全宽） */}
        <ExpandableCardGrid<WorkerType>
          items={pageData}
          getKey={(worker) => worker.id}
          expandedKey={expandedId}
          gutter={[16, 16]}
          renderCard={(worker) => {
            const isOpen = expandedId === worker.id;
            return (
              <Card
                size="small"
                className={`qc-card${isOpen ? ' qc-card-selected' : ''}`}
                role="button"
                tabIndex={0}
                aria-expanded={isOpen}
                style={{ cursor: 'pointer' }}
                onClick={() => toggleExpand(worker)}
                onKeyDown={(e) => {
                  // 卡内按钮自己吃键盘事件，避免 Enter 同时触发按钮与展开
                  if (e.target !== e.currentTarget) return;
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggleExpand(worker);
                  }
                }}
                title={
                  <QcTooltip title={worker.name}><span
                    className="qc-mono"
                    style={{
                      display: 'inline-block',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                      maxWidth: '100%',
                      verticalAlign: 'bottom',
                    }}
                  >
                    {worker.name}
                  </span></QcTooltip>
                }
                extra={renderCardExtra(worker)}
              >
                <Space orientation="vertical" size={8} style={{ display: 'flex' }}>
                  <Space size={4} wrap style={{ rowGap: 4 }}>
                    {/* 卡片不显示未知类型的占位（列表才显示「—」） */}
                    {workerKind(worker) && renderTypeChip(worker)}
                    {renderStatusChip(worker.status)}
                  </Space>
                  {infoRow(t('exchange'), <span className="qc-mono" style={{ fontSize: 12 }}>{worker.trading_config?.venue || '—'}</span>)}
                  {infoRow(t('timeframe'), <span className="qc-mono" style={{ fontSize: 12 }}>{worker.trading_config?.interval || '—'}</span>)}
                  {infoRow(
                    t('total_profit'),
                    <span
                      className="qc-mono"
                      style={{
                        fontSize: 12.5,
                        fontWeight: 600,
                        color: (worker.total_profit || 0) > 0 ? QUANT_COLORS.positive : (worker.total_profit || 0) < 0 ? QUANT_COLORS.negative : 'var(--qc-text)',
                      }}
                    >
                      {(worker.total_profit || 0) > 0 ? '+' : ''}
                      ${(worker.total_profit || 0).toFixed(2)}
                    </span>,
                  )}
                  <div style={{ borderTop: '1px solid var(--qc-border)' }} />
                  {renderCardActions(worker)}
                </Space>
              </Card>
            );
          }}
          // ExpandableCardGrid 把面板插到「本行最后一张卡」之后，但回调参数是该行的 card；
          // 这里按 expandedId 反查真正被点开的那张卡，避免同排非末尾卡看到别人的详情
          renderExpanded={() => {
            const opened = pageData.find((w) => w.id === expandedId);
            return opened ? renderExpanded(opened) : null;
          }}
        />
        <div className="qc-pg-bar">
          <div className="qc-pg-info">
            <span>{t('total_items', { total: filteredWorkers.length })}</span>
            <span className="qc-pg-sep">·</span>
            <span>{t('per_page')}</span>
            <Select
              size="small"
              className="qc-pg-size"
              value={currentSize}
              popupMatchSelectWidth={false}
              aria-label={t('per_page')}
              onChange={(size) => pgChange(1, size)}
              options={PAGE_SIZE_OPTIONS.map((n) => ({ value: Number(n), label: n }))}
            />
          </div>
          <Pagination
            size="small"
            className="qc-pagination"
            showLessItems
            showQuickJumper
            showSizeChanger={false}
            current={current}
            pageSize={currentSize}
            total={filteredWorkers.length}
            onChange={pgChange}
            itemRender={(pg, type, node) =>
              type === 'jump-prev' || type === 'jump-next' ? (
                <span className="qc-pg-ellipsis">…</span>
              ) : (
                node
              )
            }
          />
        </div>
      </>
    );
  };

  // 列表操作列：眼睛图标进 Worker 详情页 + 更多下拉（启停/重启/编辑/删除）
  // 就地展开只保留行点击入口（行首三角/行本体）；眼睛不再承担展开，语义固定为「查看详情」
  // 策略档案入口在展开面板首行（对齐回测中心「查看策略」），不放操作列
  const renderListActions = (worker: WorkerType) => {
    return (
      <div className="qc-row-actions" onClick={(e) => e.stopPropagation()}>
        <Tooltip title={t('detail')}>
          <Button
            type="text"
            size="small"
            icon={<EyeOutlined />}
            aria-label={t('detail')}
            onClick={() => navigate(`/strategy-worker/${worker.id}`)}
          />
        </Tooltip>
        <Dropdown
          menu={{
            items: [
              ...(worker.status === 'stopped' ? [{
                key: 'start',
                label: t('start'),
                icon: <CaretRightOutlined />,
                disabled: submittingWorkerIds.has(worker.id),
              }] : []),
              ...(worker.status === 'running' ? [{
                key: 'stop',
                label: t('stop'),
                icon: <StopOutlined />,
                disabled: submittingWorkerIds.has(worker.id),
              }] : []),
              {
                key: 'restart',
                label: t('restart'),
                icon: <ReloadOutlined />,
                disabled: submittingWorkerIds.has(worker.id),
              },
              {
                key: 'edit',
                label: t('edit'),
                icon: <EditOutlined />,
              },
              {
                key: 'delete',
                label: t('delete'),
                icon: <DeleteOutlined />,
                danger: true,
              },
            ],
            onClick: ({ key, domEvent }) => {
              // 菜单挂在表格行内，阻止事件冒泡污染表格行为
              domEvent.stopPropagation();
              if (key === 'start') handleStart(worker);
              else if (key === 'stop') handleStop(worker);
              else if (key === 'restart') handleRestart(worker);
              else if (key === 'edit') handleEdit(worker);
              else if (key === 'delete') {
                modal.confirm({
                  title: t('confirm_delete_worker'),
                  okText: t('yes'),
                  cancelText: t('no'),
                  okType: 'danger',
                  onOk: () => handleDelete(worker),
                });
              }
            },
          }}
          trigger={['click']}
        >
          <Button type="text" size="small" icon={<MoreOutlined />} />
        </Dropdown>
      </div>
    );
  };

  // 行内展开面板（轻摘要）：只取真实字段，完整详情仍走 /strategy-worker/:id
  const renderExpanded = (worker: WorkerType) => {
    const kind = workerKind(worker);
    const kindLabel = kind === 'rl' ? t('bt_kind_rl') : kind === 'rule' ? t('worker_rule_tag') : null;
    const mode = worker.trading_config?.trading_mode;
    const modeLabel =
      mode === 'live'
        ? t('worker_trading_mode_live')
        : mode === 'testnet'
          ? t('worker_trading_mode_testnet')
          : mode === 'paper'
            ? t('worker_trading_mode_paper')
            : null;
    const cfg = (worker.config ?? {}) as Record<string, unknown>;
    const profit = worker.total_profit || 0;
    const errorMessage = errorMessages[worker.id];

    const kv = (label: string, value: React.ReactNode, mono = true) => (
      <div key={label} style={{ display: 'flex', alignItems: 'baseline', gap: 6, minWidth: 0 }}>
        <span style={{ fontSize: 11.5, color: 'var(--qc-text-tertiary)', flexShrink: 0 }}>{label}</span>
        <span
          className={mono ? 'qc-mono' : undefined}
          style={{ fontSize: 12, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
        >
          {value}
        </span>
      </div>
    );

    // 配置摘要：只列 worker.config / trading_config 里真实存在的字段（缺即整行不渲染）
    const configRows: React.ReactNode[] = [];
    if (typeof cfg.initial_capital === 'number') {
      configRows.push(kv(t('initial_capital'), `$${cfg.initial_capital.toFixed(2)}`));
    }
    if (typeof cfg.leverage === 'number') {
      configRows.push(kv(t('leverage'), formatLeverage(cfg.leverage)));
    }
    if (typeof cfg.max_position_size === 'number') {
      configRows.push(kv(t('max_position_size'), String(cfg.max_position_size)));
    }
    const instrumentClass = worker.trading_config?.instrument_class;
    if (instrumentClass) {
      const classLabel =
        instrumentClass === 'swap' ? t('futures')
          : instrumentClass === 'spot' ? t('spot')
            : instrumentClass === 'equity' ? t('backtest_contract_equity')
              : instrumentClass;
      configRows.push(kv(t('market_instrument_class'), classLabel));
    }

    return (
      <div className="qc-exp-panel">
        <Flex justify="space-between" align="center" gap={8} wrap>
          <Flex align="center" gap={6} wrap>
            <span style={{ fontSize: 12, fontWeight: 600 }}>{worker.name}</span>
            <span className="qc-mono" style={{ fontSize: 11, color: 'var(--qc-text-quaternary)' }}>#{worker.id}</span>
            {renderStatusChip(worker.status)}
          </Flex>
          {/* 策略档案入口：形制对齐回测中心「查看策略 →」，跳策略管理 focus 定位展开该策略 */}
          <Flex align="center" gap={12} wrap>
            <span className="qc-mono" style={{ fontSize: 11.5, color: 'var(--qc-text-tertiary)' }}>
              {t('total_profit')}{' '}
              <b
                style={{
                  fontWeight: 600,
                  color: profit > 0 ? QUANT_COLORS.positive : profit < 0 ? QUANT_COLORS.negative : 'var(--qc-text)',
                }}
              >
                {profit > 0 ? '+' : ''}${profit.toFixed(2)}
              </b>
            </span>
            {worker.strategy_info?.name && (
              <Button size="small" onClick={() => gotoStrategy(worker)}>
                {t('sm_detail_title')} →
              </Button>
            )}
          </Flex>
        </Flex>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))',
            gap: '6px 20px',
            marginTop: 8,
          }}
        >
          {kindLabel || modeLabel
            ? kv(`${t('bt_col_kind')} · ${t('trading_mode')}`, [kindLabel, modeLabel].filter(Boolean).join(' · '), false)
            : null}
          {worker.strategy_info?.name ? kv(t('strategy_name'), worker.strategy_info.name) : null}
          {kv(t('exchange'), worker.trading_config?.venue || '—')}
          {kv(t('interval'), worker.trading_config?.interval || '—')}
          {kv(t('worker_runtime'), formatWorkerRuntime(worker))}
          {worker.started_at ? kv(t('worker_started_at'), formatTimestamp(worker.started_at)) : null}
          {worker.stopped_at ? kv(t('worker_stopped_at'), formatTimestamp(worker.stopped_at)) : null}
        </div>

        {/* 累计盈亏迷你图：数据源/口径与详情页总览一致（getOverview 30d），hover 有数据点提示 */}
        <WorkerPnlChart workerId={worker.id} />

        {/* 价格计划摘要：固化状态 + 触发比例（无计划 / 未固化自动隐藏整段） */}
        <PlanSummaryChips workerId={worker.id} />

        {/* 异常行：error_message 只在详情接口有，展开时单查（KPI 卡承诺的「展开行可见」） */}
        {worker.status === 'error' && errorMessage && (
          <div
            style={{
              marginTop: 10,
              border: '1px solid color-mix(in srgb, var(--qc-error) 35%, transparent)',
              background: 'color-mix(in srgb, var(--qc-error) 7%, transparent)',
              borderRadius: 8,
              padding: '8px 10px',
            }}
          >
            <div style={{ fontSize: 11, fontWeight: 600, color: 'var(--qc-error)' }}>{t('error_reason')}</div>
            <div
              className="qc-mono"
              style={{ marginTop: 4, fontSize: 11.5, lineHeight: 1.7, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}
            >
              {errorMessage}
            </div>
          </div>
        )}

        {configRows.length > 0 && (
          <>
            <div style={{ marginTop: 11, fontSize: 11, color: 'var(--qc-text-tertiary)' }}>{t('capital_config')}</div>
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))',
                gap: '6px 20px',
                marginTop: 4,
              }}
            >
              {configRows}
            </div>
          </>
        )}

        {/* demo 动作行 margin-top:11px */}
        <Flex gap={8} wrap align="center" style={{ marginTop: 11 }}>
          <Button type="primary" size="small" onClick={() => navigate(`/strategy-worker/${worker.id}`)}>
            {t('worker_enter_full_detail')}
          </Button>
          {worker.status === 'stopped' && (
            <Button
              size="small"
              icon={<CaretRightOutlined />}
              loading={submittingWorkerIds.has(worker.id)}
              disabled={submittingWorkerIds.has(worker.id)}
              onClick={() => handleStart(worker)}
            >
              {t('start')}
            </Button>
          )}
          {worker.status === 'running' && (
            <Popconfirm
              title={t('confirm_stop_worker')}
              onConfirm={() => handleStop(worker)}
              okText={t('yes')}
              cancelText={t('no')}
              disabled={submittingWorkerIds.has(worker.id)}
            >
              <Button danger size="small" icon={<StopOutlined />} loading={submittingWorkerIds.has(worker.id)}>
                {t('stop')}
              </Button>
            </Popconfirm>
          )}
          <Button size="small" icon={<ReloadOutlined />} onClick={() => handleRestart(worker)}>
            {t('restart')}
          </Button>
        </Flex>
      </div>
    );
  };

  // 列表视图 — §6.5/§6.6：DataTable（qc-table + 自绘 §6.7 分页条），名称 mono、状态 chip、盈亏涨跌色
  // 列序（demo #view-sagent）：名称（含 #id / 状态 / 类型徽章 / 策略·交易所·周期次级行）→ 累计盈亏 → 运行时长 → 操作
  const renderListView = () => (
    <DataTable<WorkerType>
      dataSource={filteredWorkers}
      rowKey="id"
      emptyTitle={t('no_workers')}
      // 分页由共享 pagination 状态控制，卡片视图复用同一份页码；条数变化写回全局配置
      pagination={{
        current: (pagination.current as number) || 1,
        pageSize: (pagination.pageSize as number) || pageSize,
        showSizeChanger: true,
        pageSizeOptions: PAGE_SIZE_OPTIONS,
        onChange: (page, size) => {
          if (size !== pageSize) setPageSize(size);
          setPagination((p) => ({ ...p, current: page, pageSize: size }));
        },
      }}
      rowSelection={{
        selectedRowKeys,
        onChange: (keys) => setSelectedRowKeys(keys),
      }}
      expandable={{
        // 单键展开（同一时刻一行）；initial [] = 初次加载不自动展开
        expandedRowKeys: expandedId === null ? [] : [expandedId],
        expandedRowRender: renderExpanded,
        // 行点击即展开/收起；三角自绘在名称列（不渲染 antd 展开列）
        // 勾选列 checkbox 自带 stopPropagation（antd useSelection），勾选不会误触发展开
        expandRowByClick: true,
        showExpandColumn: false,
        onExpand: (expanded, worker) => {
          setExpandedId(expanded ? worker.id : null);
        },
      }}
      onRow={(worker) => ({
        tabIndex: 0,
        'aria-expanded': expandedId === worker.id,
        style: { cursor: 'pointer' },
        onKeyDown: (e) => {
          // 行内按钮/下拉自己吃键盘事件，避免 Enter 同时触发按钮与展开
          if (e.target !== e.currentTarget) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            toggleExpand(worker);
          } else if (e.key === 'Escape') {
            setExpandedId(null);
          }
        },
      })}
      columns={[
        {
          title: t('worker_name'),
          dataIndex: 'name',
          key: 'name',
          width: 300,
          render: (text: string, worker: WorkerType) => {
            // 次级行：策略名 · 交易所 · 周期（真实字段拼装，缺项省略；单行省略 + title 看全文）
            const secondary = [
              worker.strategy_info?.name,
              worker.trading_config?.venue,
              worker.trading_config?.interval,
            ]
              .filter(Boolean)
              .join(' · ');
            return (
              <div style={{ display: 'flex', alignItems: 'flex-start', gap: 6, minWidth: 0 }}>
                <svg
                  className={`qc-cell-caret${expandedId === worker.id ? ' is-open' : ''}`}
                  viewBox="0 0 12 12"
                  aria-hidden="true"
                  style={{ cursor: 'pointer', flexShrink: 0, marginTop: 1 }}
                  onClick={(e) => {
                    // 自绘三角：吃掉冒泡，避免与 expandRowByClick 双触发
                    e.stopPropagation();
                    toggleExpand(worker);
                  }}
                >
                  <path d="M3.2 2.2 9 6l-5.8 3.8z" fill="currentColor" />
                </svg>
                <div style={{ minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
                    <QcTooltip title={text}><span
                      className="qc-mono qc-cell-strat"
                      style={{ minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                    >
                      {text}
                    </span></QcTooltip>
                    {/* demo 名称后紧跟弱化 #id：同名 worker 的唯一区分手段 */}
                    <span className="qc-mono" style={{ flexShrink: 0, fontSize: 10.5, color: 'var(--qc-text-quaternary)' }}>#{worker.id}</span>
                    <span style={{ flexShrink: 0 }}>{renderStatusChip(worker.status)}</span>
                    <span style={{ flexShrink: 0 }}>{renderTypeChip(worker, true)}</span>
                  </div>
                  <QcTooltip title={secondary || undefined}><div
                    className="qc-cell-id"
                    style={{ marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                  >
                    {secondary || '—'}
                  </div></QcTooltip>
                </div>
              </div>
            );
          },
        },
        {
          title: t('total_profit'),
          dataIndex: 'total_profit',
          key: 'total_profit',
          width: 110,
          align: 'right',
          render: (profit: number | undefined) => {
            const p = profit || 0;
            // 0 归中性：盈亏才染色，不是「非负即绿」
            return (
              <span className={`qc-mono${p > 0 ? ' qc-cell-up' : p < 0 ? ' qc-cell-down' : ''}`}>
                {p > 0 ? '+' : ''}${p.toFixed(2)}
              </span>
            );
          },
        },
        {
          title: t('worker_runtime'),
          key: 'runtime',
          width: 110,
          render: (_: unknown, worker: WorkerType) => (
            <span className="qc-mono" style={{ color: 'var(--qc-text-tertiary)' }}>{formatWorkerRuntime(worker)}</span>
          ),
        },
        {
          title: t('action'),
          key: 'action',
          width: 130,
          fixed: 'right',
          render: (_: unknown, worker: WorkerType) => renderListActions(worker),
        },
      ]}
    />
  );

  // 页头副标（§5 page-sub）：mono 11 真值口径行——任务分布 + 累计盈亏（正负号带出）
  const pnlText = `${statusStats.totalProfit > 0 ? '+' : ''}$${statusStats.totalProfit.toFixed(2)}`;
  const pageSubtitle = t('wt_sub_list', {
    total: statusStats.total,
    running: statusStats.running,
    paused: statusStats.paused,
    stopped: statusStats.stopped,
    error: statusStats.error,
    pnl: pnlText,
  });

  return (
    // 一级列表页无返回箭头（2026-11-25 用户裁定删除）：与其他一级页头几何一致；
    // 「← 返回首页」是 demo 956 原型演示形制，不要复刻回列表页（详情页 W2 的返回箭头不受影响）
    <PageContainer title={t('strategy_agent')} subtitle={pageSubtitle}>
      <Spin spinning={loading}>
        {/* Error Alert */}
        {error && (
          <Alert
            title={error}
            type="error"
            showIcon
            closable
            onClose={clearErrors}
            style={{ marginBottom: 16 }}
          />
        )}

        {/* Statistics */}
        {renderStatistics()}

        {/* Toolbar */}
        {renderToolbar()}

        {/* 批量操作工具栏 - 仅在选中 Worker 时显示 */}
        {selectedRowKeys.length > 0 && renderBatchBar()}

        {/* Main Content：全宽列表/卡片（详情入口跳转独立页） */}
        {viewType === 'list' ? renderListView() : renderCardView()}
      </Spin>

      {/* Create Modal */}
      <WorkerCreateModal
        visible={createModalVisible}
        onCancel={() => setCreateModalVisible(false)}
        onSuccess={handleCreateSuccess}
      />

      {/* Edit Modal */}
      <WorkerEditModal
        visible={editModalVisible}
        worker={workerToEdit}
        onCancel={() => {
          setEditModalVisible(false);
          setWorkerToEdit(null);
        }}
        onSuccess={handleEditSuccess}
      />

      {/* Logs Panel Modal */}
      {logsWorkerId && (
        <Modal
          className="qc-modal"
          title={t('worker_logs')}
          open={logsPanelVisible}
          onCancel={handleCloseLogsPanel}
          footer={null}
          width={900}
          destroyOnHidden
        >
          <WorkerLogsPanel workerId={logsWorkerId} maxHeight={500} />
        </Modal>
      )}
    </PageContainer>
  );
};

export default Worker;
