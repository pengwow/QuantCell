/**
 * 工具管理面板（spec: unify-agent-tool-integration Task 10）。
 *
 * 嵌在工具抽屉「工具管理」页签内，承载动态工具注册表的完整管理视图：
 * - 动态工具列表（agent_tools 表）：状态徽标 + 风险徽标 + 生命周期操作（激活/禁用/废弃/归档/回滚/删除）；
 * - 内置工具只读列表（GET /agent/tools，来源区分即两张表本身）；
 * - 选中动态工具展示近 7 天调用指标（GET /agent/tools/metrics）；
 * - 创建表单（Modal）：adapter=cli 时从 GET /agent/tools/cli-commands 选命令并预览反射参数 Schema。
 *
 * 间距遵循项目规范：antd 组件纵向排列一律 Space/Flex，不用 space-y-*。
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  App,
  Button,
  Descriptions,
  Dropdown,
  Empty,
  Flex,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Typography,
} from 'antd';
import type { TableColumnsType } from 'antd';
import {
  DownOutlined,
  PlusOutlined,
  ReloadOutlined,
} from '@ant-design/icons';
import { useTranslation } from 'react-i18next';
import {
  toolRegistryApi,
  type BuiltinToolInfo,
  type CliCommandCandidate,
  type ToolAdapterType,
  type ToolManifestPayload,
  type ToolMetricsItem,
  type ToolRegistryRecord,
  type ToolRegistryStatus,
} from '@/api/agentApi';

const { Text } = Typography;

/** 状态 → §6.2 qc-chip 语义档位 */
const STATUS_CHIP: Record<ToolRegistryStatus, string> = {
  draft: 'info',
  active: 'ok',
  disabled: 'quiet',
  deprecated: 'warn',
  archived: 'quiet',
};
/** 风险 → 徽标色（read 绿 / write 橙 / dangerous 红） */
const RISK_CHIP: Record<string, string> = { read: 'ok', write: 'warn', dangerous: 'down' };

const RiskChip = ({ level }: { level: string }) => {
  const { t } = useTranslation();
  return <span className={`qc-chip ${RISK_CHIP[level] ?? 'quiet'}`}>{t(`tm_risk_${level}`)}</span>;
};

const StatusChip = ({ status }: { status: ToolRegistryStatus }) => {
  const { t } = useTranslation();
  return <span className={`qc-chip ${STATUS_CHIP[status] ?? 'quiet'}`}>{t(`tm_status_${status}`)}</span>;
};

/** adapter=cli 时表单内部扩展字段（提交前折算进 entry/parameters，不发给后端） */
interface CreateFormValues {
  name: string;
  version: string;
  category: string;
  description: string;
  adapter: ToolAdapterType;
  risk_level: 'read' | 'write' | 'dangerous';
  override: boolean;
  timeout_s: number;
  cli_index?: number;
  module?: string;
  func?: string;
  http_method?: string;
  http_url?: string;
}

const ToolManagePanel = ({ onToolsChanged }: { onToolsChanged?: () => void }) => {
  const { t } = useTranslation();
  const { message, modal } = App.useApp();
  const [form] = Form.useForm<CreateFormValues>();

  const [registry, setRegistry] = useState<ToolRegistryRecord[]>([]);
  const [builtin, setBuiltin] = useState<BuiltinToolInfo[]>([]);
  const [cliCommands, setCliCommands] = useState<CliCommandCandidate[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [metrics, setMetrics] = useState<ToolMetricsItem[]>([]);
  const [metricsLoading, setMetricsLoading] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  const adapter = Form.useWatch('adapter', form);
  const cliIndex = Form.useWatch('cli_index', form);
  const selectedCommand =
    adapter === 'cli' && cliIndex != null ? cliCommands[cliIndex] : undefined;

  const loadRegistry = useCallback(async () => {
    setLoading(true);
    try {
      setRegistry(await toolRegistryApi.listRegistryTools());
    } catch (err) {
      message.error(t('tm_load_failed', { message: (err as Error).message }));
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- message/t 稳定，仅挂载与手动刷新触发
  }, []);

  useEffect(() => {
    loadRegistry();
    toolRegistryApi.getBuiltinTools().then(setBuiltin).catch(() => setBuiltin([]));
  }, [loadRegistry]);

  const selected = useMemo(
    () => registry.find((r) => r.id === selectedId) ?? null,
    [registry, selectedId],
  );

  // 选中工具 → 拉近 7 天指标；取消选中清空
  useEffect(() => {
    if (!selected) {
      setMetrics([]);
      return;
    }
    let cancelled = false;
    setMetricsLoading(true);
    toolRegistryApi
      .getToolMetrics(selected.name, 7)
      .then((items) => !cancelled && setMetrics(items))
      .catch(() => !cancelled && setMetrics([]))
      .finally(() => !cancelled && setMetricsLoading(false));
    return () => {
      cancelled = true;
    };
  }, [selected]);

  // 打开创建弹窗时才拉 CLI 命令清单（反射含模块 import，首次较慢，缓存复用）
  const openCreate = async () => {
    form.resetFields();
    setCreateOpen(true);
    if (cliCommands.length === 0) {
      try {
        setCliCommands(await toolRegistryApi.listCliCommands());
      } catch (err) {
        message.error(t('tm_load_cli_failed', { message: (err as Error).message }));
      }
    }
  };

  /** 状态流转统一入口：成功后刷新列表；active 相关变化会改变会话工具集，需回刷 */
  const runTransition = async (record: ToolRegistryRecord, status: ToolRegistryStatus) => {
    try {
      await toolRegistryApi.setRegistryToolStatus(record.id, status);
      message.success(t('tm_status_changed', { name: record.name, status: t(`tm_status_${status}`) }));
      await loadRegistry();
      onToolsChanged?.();
    } catch (err) {
      message.error((err as Error).message);
    }
  };

  const confirmThen = (title: string, run: () => void) =>
    modal.confirm({ title, okText: t('confirm'), cancelText: t('cancel'), onOk: run });

  const handleRollback = (record: ToolRegistryRecord) =>
    confirmThen(t('tm_rollback_confirm', { name: record.name }), async () => {
      try {
        await toolRegistryApi.rollbackRegistryTool(record.id);
        message.success(t('tm_rolled_back', { name: record.name }));
        await loadRegistry();
        onToolsChanged?.();
      } catch (err) {
        message.error((err as Error).message);
      }
    });

  const handleDelete = (record: ToolRegistryRecord) =>
    confirmThen(t('tm_delete_confirm', { name: record.name }), async () => {
      try {
        await toolRegistryApi.deleteRegistryTool(record.id);
        message.success(t('tm_deleted', { name: record.name }));
        if (selectedId === record.id) setSelectedId(null);
        await loadRegistry();
        onToolsChanged?.();
      } catch (err) {
        message.error((err as Error).message);
      }
    });

  /** 操作菜单按状态机（ALLOWED_TRANSITIONS）过滤，非法流转不出现在 UI 层 */
  const menuItems = (record: ToolRegistryRecord) => {
    const items: { key: string; label: React.ReactNode; danger?: boolean }[] = [];
    if (record.status === 'draft' || record.status === 'disabled') {
      items.push({ key: 'active', label: t('tm_activate') });
    }
    if (record.status === 'active') {
      items.push({ key: 'disabled', label: t('tm_disable') });
      items.push({ key: 'deprecated', label: t('tm_deprecate') });
    }
    if (record.status === 'deprecated') {
      items.push({ key: 'archived', label: t('tm_archive') });
    }
    if (record.status === 'draft') {
      items.push({ key: 'archived', label: t('tm_archive') });
    }
    if (record.has_snapshot && record.status !== 'active') {
      items.push({ key: 'rollback', label: t('tm_rollback') });
    }
    if (record.status !== 'active') {
      items.push({ key: 'delete', label: t('delete'), danger: true });
    }
    return items;
  };

  const onMenuClick = (record: ToolRegistryRecord, key: string) => {
    if (key === 'rollback') return handleRollback(record);
    if (key === 'delete') return handleDelete(record);
    if (key === 'archived') {
      return confirmThen(t('tm_archive_confirm', { name: record.name }), () =>
        runTransition(record, 'archived'),
      );
    }
    return runTransition(record, key as ToolRegistryStatus);
  };

  const registryColumns: TableColumnsType<ToolRegistryRecord> = [
    {
      title: t('name'),
      dataIndex: 'name',
      render: (v: string) => <span className="qc-mono">{v}</span>,
    },
    { title: t('version'), dataIndex: 'version', width: 80, render: (v: string) => <span className="qc-mono">{v}</span> },
    { title: t('tm_col_adapter'), dataIndex: 'adapter', width: 80, render: (v: string | null) => v ?? '-' },
    {
      title: t('tm_col_risk'),
      dataIndex: 'risk_level',
      width: 90,
      render: (v: string) => <RiskChip level={v} />,
    },
    {
      title: t('status'),
      dataIndex: 'status',
      width: 90,
      render: (v: ToolRegistryStatus) => <StatusChip status={v} />,
    },
    { title: t('tm_col_source'), dataIndex: 'id', width: 70, render: () => <span className="qc-chip pri">{t('tm_source_dynamic')}</span> },
    {
      title: t('tm_col_actions'),
      key: 'actions',
      width: 90,
      render: (_, record) => (
        <Dropdown
          menu={{ items: menuItems(record), onClick: ({ key }) => onMenuClick(record, key) }}
          trigger={['click']}
        >
          <Button size="small" type="text">
            {t('tm_col_actions')} <DownOutlined />
          </Button>
        </Dropdown>
      ),
    },
  ];

  const builtinColumns: TableColumnsType<BuiltinToolInfo> = [
    {
      title: t('name'),
      dataIndex: 'name',
      render: (v: string) => <span className="qc-mono">{v}</span>,
    },
    {
      title: t('tm_col_risk'),
      dataIndex: 'risk_level',
      width: 90,
      render: (v: string) => <RiskChip level={v} />,
    },
    { title: t('tm_col_source'), dataIndex: 'name', key: 'source', width: 70, render: () => <span className="qc-chip quiet">{t('tm_source_builtin')}</span> },
    { title: t('description'), dataIndex: 'description', ellipsis: true },
  ];

  const metricsColumns: TableColumnsType<ToolMetricsItem> = [
    { title: t('tm_col_date'), dataIndex: 'date', width: 110 },
    { title: t('tm_col_calls'), dataIndex: 'calls', width: 80 },
    {
      title: t('tm_col_success'),
      dataIndex: 'success_rate',
      width: 90,
      render: (v: number) => `${(v * 100).toFixed(1)}%`,
    },
    { title: t('tm_col_blocked'), dataIndex: 'blocked', width: 70 },
    {
      title: 'P50(ms)',
      dataIndex: 'p50_ms',
      width: 90,
      render: (v: number | null) => (v == null ? '-' : <span className="qc-mono">{v.toFixed(0)}</span>),
    },
    {
      title: 'P95(ms)',
      dataIndex: 'p95_ms',
      width: 90,
      render: (v: number | null) => (v == null ? '-' : <span className="qc-mono">{v.toFixed(0)}</span>),
    },
  ];

  // 近 7 天汇总：调用量求和，成功率按调用量加权
  const metricsSummary = useMemo(() => {
    const calls = metrics.reduce((s, m) => s + m.calls, 0);
    const success = metrics.reduce((s, m) => s + m.success_rate * m.calls, 0);
    return { calls, successRate: calls ? success / calls : null };
  }, [metrics]);

  const handleSubmit = async () => {
    const values = await form.validateFields();
    let entry: Record<string, unknown> = {};
    let parameters: Record<string, unknown> = { type: 'object', properties: {} };
    if (values.adapter === 'cli') {
      const cmd = cliCommands[values.cli_index ?? -1];
      if (!cmd) {
        message.error(t('tm_cli_command_required'));
        return;
      }
      entry = { module: cmd.module, func: cmd.func };
      parameters = cmd.parameters;
    } else if (values.adapter === 'function') {
      entry = { module: values.module, func: values.func };
    } else {
      entry = { method: values.http_method, url: values.http_url };
    }
    const payload: ToolManifestPayload = {
      name: values.name,
      version: values.version,
      category: values.category,
      adapter: values.adapter,
      entry,
      parameters,
      risk_level: values.risk_level,
      timeout_s: values.timeout_s,
      description: values.description,
      override: values.override,
    };
    setSubmitting(true);
    try {
      await toolRegistryApi.createRegistryTool(payload);
      message.success(t('tm_created'));
      setCreateOpen(false);
      await loadRegistry();
    } catch (err) {
      message.error((err as Error).message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Space orientation="vertical" size="middle" style={{ display: 'flex' }}>
      {/* 动态工具区头部：说明 + 刷新/创建 */}
      <Flex justify="space-between" align="center">
        <Text type="secondary">{t('tm_registry_note')}</Text>
        <Space>
          <Button size="small" icon={<ReloadOutlined />} onClick={loadRegistry}>
            {t('refresh')}
          </Button>
          <Button size="small" type="primary" icon={<PlusOutlined />} onClick={openCreate}>
            {t('tm_create_tool')}
          </Button>
        </Space>
      </Flex>

      <Table<ToolRegistryRecord>
        rowKey="id"
        size="small"
        loading={loading}
        columns={registryColumns}
        dataSource={registry}
        pagination={false}
        locale={{
          emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('tm_empty_registry')} />,
        }}
        onRow={(record) => ({
          onClick: () => setSelectedId(record.id === selectedId ? null : record.id),
          className: record.id === selectedId ? 'tm-row-selected' : undefined,
        })}
      />

      {/* 指标区：仅在选中动态工具后出现 */}
      {selected && (
        <Space orientation="vertical" size="small" style={{ display: 'flex' }}>
          <Flex justify="space-between" align="center">
            <Text strong>
              {t('tm_metrics_title')} · <span className="qc-mono">{selected.name}</span>
            </Text>
            <Space size="small">
              <span className="qc-chip quiet">
                {t('tm_total_calls')}: <b className="qc-mono">{metricsSummary.calls}</b>
              </span>
              <span className="qc-chip quiet">
                {t('tm_avg_success')}: <b className="qc-mono">
                  {metricsSummary.successRate == null ? '-' : `${(metricsSummary.successRate * 100).toFixed(1)}%`}
                </b>
              </span>
            </Space>
          </Flex>
          {metricsLoading ? (
            <Spin size="small" />
          ) : (
            <Table<ToolMetricsItem>
              rowKey={(m) => `${m.tool}-${m.date}`}
              size="small"
              columns={metricsColumns}
              dataSource={metrics}
              pagination={false}
              locale={{
                emptyText: (
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description={<span style={{ fontSize: 12 }}>{t('tm_no_metrics')}</span>}
                  />
                ),
              }}
            />
          )}
        </Space>
      )}

      {/* 内置工具只读列表 */}
      <Text strong>{t('tm_builtin_tools')}</Text>
      <Table<BuiltinToolInfo>
        rowKey="name"
        size="small"
        columns={builtinColumns}
        dataSource={builtin}
        pagination={false}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} /> }}
      />

      {/* 创建动态工具 */}
      <Modal
        title={t('tm_create_tool')}
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={handleSubmit}
        okText={t('create')}
        cancelText={t('cancel')}
        confirmLoading={submitting}
        width={640}
        destroyOnHidden
      >
        <Form
          form={form}
          layout="vertical"
          initialValues={{
            version: '1.0.0',
            category: 'general',
            adapter: 'cli',
            risk_level: 'read',
            override: false,
            timeout_s: 60,
            http_method: 'GET',
          }}
        >
          <Flex gap="middle" wrap>
            <Form.Item
              name="name"
              label={t('name')}
              rules={[
                { required: true },
                { pattern: /^[a-z][a-z0-9_]*$/, message: t('tm_name_rule') },
              ]}
              style={{ flex: 1, minWidth: 200 }}
            >
              <Input placeholder="list_xxx" />
            </Form.Item>
            <Form.Item
              name="version"
              label={t('version')}
              rules={[{ required: true, pattern: /^\d+\.\d+\.\d+$/, message: t('tm_semver_rule') }]}
              style={{ width: 120 }}
            >
              <Input />
            </Form.Item>
            <Form.Item name="category" label={t('tm_col_category')} style={{ width: 140 }}>
              <Input />
            </Form.Item>
          </Flex>

          <Form.Item
            name="description"
            label={t('description')}
            rules={[{ required: true, min: 10, message: t('tm_desc_min') }]}
          >
            <Input.TextArea rows={2} placeholder={t('tm_desc_placeholder')} />
          </Form.Item>

          <Flex gap="middle" wrap>
            <Form.Item name="adapter" label={t('tm_col_adapter')} style={{ flex: 1, minWidth: 140 }}>
              <Select
                options={[
                  { value: 'cli', label: 'cli' },
                  { value: 'function', label: 'function' },
                  { value: 'http', label: 'http' },
                ]}
              />
            </Form.Item>
            <Form.Item name="risk_level" label={t('tm_col_risk')} style={{ flex: 1, minWidth: 140 }}>
              <Select
                options={[
                  { value: 'read', label: t('tm_risk_read') },
                  { value: 'write', label: t('tm_risk_write') },
                  { value: 'dangerous', label: t('tm_risk_dangerous') },
                ]}
              />
            </Form.Item>
            <Form.Item name="timeout_s" label={t('tm_timeout_s')} style={{ width: 120 }}>
              <InputNumber min={1} max={3600} style={{ width: '100%' }} />
            </Form.Item>
            <Form.Item
              name="override"
              label={t('tm_override')}
              tooltip={t('tm_override_hint')}
              valuePropName="checked"
            >
              <Switch />
            </Form.Item>
          </Flex>

          {/* adapter 相关的 entry 输入 */}
          {adapter === 'cli' && (
            <Form.Item
              name="cli_index"
              label={t('tm_cli_command')}
              rules={[{ required: true, message: t('tm_cli_command_required') }]}
            >
              <Select
                showSearch
                placeholder={t('tm_cli_command_placeholder')}
                optionFilterProp="label"
                options={cliCommands.map((c, i) => ({
                  value: i,
                  label: c.help ? `${c.path} — ${c.help}` : c.path,
                }))}
              />
            </Form.Item>
          )}
          {adapter === 'function' && (
            <Flex gap="middle">
              <Form.Item
                name="module"
                label={t('tm_entry_module')}
                extra={t('tm_function_whitelist_hint')}
                rules={[{ required: true }]}
                style={{ flex: 2 }}
              >
                <Input placeholder="factor.service" />
              </Form.Item>
              <Form.Item name="func" label={t('tm_entry_func')} rules={[{ required: true }]} style={{ flex: 1 }}>
                <Input placeholder="list_factors" />
              </Form.Item>
            </Flex>
          )}
          {adapter === 'http' && (
            <Flex gap="middle">
              <Form.Item name="http_method" label={t('tm_http_method')} style={{ width: 120 }}>
                <Select
                  options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => ({ value: m, label: m }))}
                />
              </Form.Item>
              <Form.Item
                name="http_url"
                label={t('tm_http_url')}
                rules={[{ required: true, pattern: /^https?:\/\//, message: t('tm_url_rule') }]}
                style={{ flex: 1 }}
              >
                <Input placeholder="https://api.example.com/x" />
              </Form.Item>
            </Flex>
          )}

          {/* CLI 选中命令后自动带出的参数 Schema 预览 */}
          {selectedCommand && (
            <Space orientation="vertical" size="small" style={{ display: 'flex' }}>
              <Text strong>{t('tm_params_preview')}</Text>
              {Object.keys((selectedCommand.parameters.properties as object) ?? {}).length === 0 ? (
                <Text type="secondary">{t('tm_no_params')}</Text>
              ) : (
                <Descriptions
                  size="small"
                  bordered
                  column={1}
                  items={Object.entries(
                    (selectedCommand.parameters.properties ?? {}) as Record<string, Record<string, unknown>>,
                  ).map(([pname, schema]) => ({
                    key: pname,
                    label: (
                      <span className="qc-mono">
                        {pname}
                        {((selectedCommand.parameters.required as string[]) ?? []).includes(pname) ? ' *' : ''}
                      </span>
                    ),
                    children: (
                      <Space size="small" wrap>
                        <span className="qc-chip quiet">{String(schema.type ?? 'string')}</span>
                        {schema.default !== undefined && (
                          <Text type="secondary">= {JSON.stringify(schema.default)}</Text>
                        )}
                        {schema.description ? String(schema.description) : null}
                      </Space>
                    ),
                  }))}
                />
              )}
            </Space>
          )}
        </Form>
      </Modal>
    </Space>
  );
};

export default ToolManagePanel;
