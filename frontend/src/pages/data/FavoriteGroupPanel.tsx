import { useCallback, useEffect, useRef, useState } from 'react';
import { App, Button, Card, Divider, Input, Menu, Modal, Space, Tooltip, Transfer, Typography } from 'antd';
import type { InputRef } from 'antd';
import { DeleteOutlined, FolderOutlined, PlusOutlined, SettingOutlined } from '@ant-design/icons';
import { useTranslation } from 'react-i18next';
import { QUANT_COLORS } from '@/utils/colors';
import { dataApi } from '@/api/dataApi';
import type { DataPoolRecord } from '@/api/dataApi';
import type { AssetClass } from './assetCatalog';
import type { FavoriteGroup } from './dataTypes';

const { Text } = Typography;

// 自选组候选色：会写库的离散标识色（与 SymbolsPane 同一组，改成主题变量会让已存数据变色）
const GROUP_COLOR_OPTIONS = [
  { value: QUANT_COLORS.info, label: 'dm_color_blue' },
  { value: '#13c2c2', label: 'dm_color_cyan' },
  { value: '#52c41a', label: 'dm_color_green' },
  { value: '#faad14', label: 'dm_color_gold' },
  { value: '#f5222d', label: 'dm_color_red' },
  { value: '#722ed1', label: 'dm_color_purple' },
];

const groupSwatchColor = (color: string) =>
  GROUP_COLOR_OPTIONS.some((o) => o.value === color) ? color : QUANT_COLORS.info;

/**
 * 按资产类别加载自选组：`data_pools.type` 就是资产类别，组天然按类别隔离
 * （股票组只装股票代码，期货组只装合约），不用前端再过滤一遍。
 */
export function useFavoriteGroups(asset: AssetClass) {
  const { message } = App.useApp();
  const { t } = useTranslation();
  const [groups, setGroups] = useState<FavoriteGroup[]>([]);
  const [activeGroupId, setActiveGroupId] = useState(0);

  const reload = useCallback(async () => {
    try {
      const response = await dataApi.getDataPools({ type: asset });
      const pools: DataPoolRecord[] = Array.isArray(response)
        ? response
        : ((response?.data ?? response?.pools ?? response?.items ?? []) as DataPoolRecord[]);

      const mapped = await Promise.all(
        pools.map(async (pool) => {
          let symbolIds: string[] = [];
          try {
            const assets = await dataApi.getDataPoolAssets(Number(pool.id));
            if (Array.isArray(assets)) symbolIds = assets;
            else if (assets && Array.isArray(assets.assets)) symbolIds = assets.assets;
          } catch (error) {
            console.error(`Failed to fetch assets for pool ${pool.id}:`, error);
          }
          return {
            id: Number(pool.id),
            name: pool.name,
            description: pool.description,
            color: pool.color || QUANT_COLORS.info,
            symbolIds,
            isDefault: pool.is_default || false,
            sortOrder: Number(pool.id),
            createdAt: pool.created_at || '',
            updatedAt: pool.updated_at || '',
          } satisfies FavoriteGroup;
        }),
      );
      setGroups(mapped);
    } catch (error) {
      console.error('Failed to fetch watchlist groups:', error);
      message.error(t('dm_msg_fetch_groups_failed'));
      setGroups([]);
    }
  }, [asset, message, t]);

  useEffect(() => {
    setActiveGroupId(0);
    void reload();
  }, [reload]);

  return { groups, activeGroupId, setActiveGroupId, reload };
}

export interface FavoriteGroupPanelProps {
  asset: AssetClass;
  groups: FavoriteGroup[];
  activeGroupId: number;
  /** 「全部标的」计数（本类别的目录总数） */
  totalCount: number;
  onSelectGroup: (id: number) => void;
  onReload: () => Promise<void> | void;
  /** 批量添加穿梭框的候选（stock/futures 传 instrument_id） */
  candidates: string[];
  /** 侧栏脚注：本地数据口径说明 */
  note?: string;
}

/**
 * 行情标的页签的左侧自选组：列表 + 管理（重命名 / 改色 / 删除 / 批量添加）+ 新建。
 *
 * demo 三个资产类别共用同一块；加密页走自己的 SymbolsPane 版本（那边还要联动
 * 行内 ★ / 组内过滤），这里给股票 / 期货复用，两边数据都落在 `data_pools`。
 */
export default function FavoriteGroupPanel({
  asset,
  groups,
  activeGroupId,
  totalCount,
  onSelectGroup,
  onReload,
  candidates,
  note,
}: FavoriteGroupPanelProps) {
  const { t } = useTranslation();
  const { message } = App.useApp();
  const [managerOpen, setManagerOpen] = useState(false);
  const [newName, setNewName] = useState('');
  const [newColor, setNewColor] = useState<string>(QUANT_COLORS.info);
  const [batchTarget, setBatchTarget] = useState<FavoriteGroup | null>(null);
  const [transferKeys, setTransferKeys] = useState<string[]>([]);
  const [transferSelected, setTransferSelected] = useState<string[]>([]);
  const newNameRef = useRef<InputRef>(null);
  const focusNewRef = useRef(false);

  const openManager = (fromSidebar = false) => {
    focusNewRef.current = fromSidebar;
    setNewName('');
    setNewColor(QUANT_COLORS.info);
    setManagerOpen(true);
  };

  useEffect(() => {
    if (managerOpen && focusNewRef.current) newNameRef.current?.focus();
  }, [managerOpen]);

  const rename = async (group: FavoriteGroup, rawName: string) => {
    const name = rawName.trim();
    if (!name || name === group.name) return;
    try {
      await dataApi.updateDataPool(group.id, {
        name,
        description: group.description,
        color: group.color,
      });
      message.success(t('dm_msg_group_renamed', { name }));
      await onReload();
    } catch (error) {
      message.error(t('dm_msg_update_failed'));
      console.error('Failed to rename watchlist group:', error);
    }
  };

  const recolor = async (group: FavoriteGroup, color: string) => {
    if (color === group.color) return;
    try {
      await dataApi.updateDataPool(group.id, {
        name: group.name,
        description: group.description,
        color,
      });
      await onReload();
    } catch (error) {
      message.error(t('dm_msg_update_failed'));
      console.error('Failed to update watchlist group color:', error);
    }
  };

  const createGroup = async () => {
    const name = newName.trim();
    if (!name) {
      message.warning(t('dm_msg_group_name_required'));
      return;
    }
    if (groups.some((g) => g.name === name)) {
      message.warning(t('dm_msg_group_name_dup'));
      return;
    }
    try {
      const response = await dataApi.createDataPool({
        name,
        type: asset,
        description: '',
        color: newColor,
        tags: [],
      });
      if (response && response.pool_id) {
        setNewName('');
        message.success(t('dm_msg_group_created'));
        await onReload();
      } else {
        message.error(t('dm_msg_create_failed'));
      }
    } catch (error) {
      message.error(t('dm_msg_save_failed'));
      console.error('Failed to create watchlist group:', error);
    }
  };

  const removeGroup = async (group: FavoriteGroup) => {
    if (group.isDefault) {
      message.warning(t('dm_msg_default_group_cannot_delete'));
      return;
    }
    try {
      await dataApi.deleteDataPool(group.id);
      message.success(t('dm_msg_group_deleted'));
      if (activeGroupId === group.id) onSelectGroup(0);
      await onReload();
    } catch (error) {
      message.error(t('dm_msg_group_delete_failed'));
      console.error('Failed to delete watchlist group:', error);
    }
  };

  const openBatch = (group: FavoriteGroup) => {
    setBatchTarget(group);
    setTransferKeys([...group.symbolIds]);
    setTransferSelected([]);
  };

  const confirmBatch = async () => {
    if (!batchTarget) return;
    try {
      await dataApi.addDataPoolAssets(batchTarget.id, {
        assets: transferKeys,
        asset_type: asset,
      });
      const added = transferKeys.filter((key) => !batchTarget.symbolIds.includes(key)).length;
      const removed = batchTarget.symbolIds.filter((key) => !transferKeys.includes(key)).length;
      if (added && removed) message.success(t('dm_msg_batch_mixed', { added, removed }));
      else if (added) message.success(t('dm_msg_batch_added', { n: added }));
      else if (removed) message.success(t('dm_msg_batch_removed', { n: removed }));
      else message.info(t('dm_msg_no_changes'));
      await onReload();
    } catch (error) {
      message.error(t('dm_msg_batch_add_failed'));
      console.error('Failed to batch-update group assets:', error);
    }
    setBatchTarget(null);
  };

  return (
    <>
      <Card
        size="small"
        className="qc-card"
        title={
          <Space>
            <FolderOutlined />
            <span>{t('favorite_group')}</span>
          </Space>
        }
        extra={
          <Tooltip title={t('manage_watchlist')}>
            <Button
              type="text"
              size="small"
              icon={<SettingOutlined />}
              aria-label={t('manage_watchlist')}
              onClick={() => openManager()}
            />
          </Tooltip>
        }
        styles={{ body: { padding: '8px 0' } }}
      >
        <Menu
          mode="inline"
          selectedKeys={[String(activeGroupId)]}
          onClick={({ key }) => onSelectGroup(key === 'all' ? 0 : Number(key))}
          style={{ border: 'none' }}
          items={[
            {
              key: 'all',
              icon: <FolderOutlined />,
              label: (
                <Space className="w-full justify-between">
                  <span>{t('dm_all_symbols')}</span>
                  <span className="qc-count-chip qc-mono">{totalCount}</span>
                </Space>
              ),
            },
            ...groups.map((group) => ({
              key: String(group.id),
              icon: <FolderOutlined style={{ color: group.color }} />,
              label: (
                <Space className="w-full justify-between">
                  <span>{group.name}</span>
                  <span className="qc-count-chip qc-mono">{group.symbolIds.length}</span>
                </Space>
              ),
            })),
          ]}
        />

        <Divider style={{ margin: 'var(--spacing-qc-2) 0' }} />

        <Button
          type="dashed"
          block
          icon={<PlusOutlined />}
          onClick={() => openManager(true)}
          style={{ width: 'calc(100% - 32px)', margin: '0 16px' }}
        >
          {t('create_watchlist')}
        </Button>

        {note && (
          <div className="qc-footnote" style={{ padding: '10px 16px 0' }}>
            <span>{note}</span>
          </div>
        )}
      </Card>

      <Modal
        open={managerOpen}
        onCancel={() => setManagerOpen(false)}
        title={t('manage_watchlist')}
        footer={null}
        width={560}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {groups.length === 0 && (
            <div className="qc-empty" style={{ padding: 20 }}>
              {t('dm_group_empty_hint')}
            </div>
          )}
          {groups.map((group) => (
            <div
              key={group.id}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 8,
                padding: '6px 8px',
                borderRadius: 8,
                border: '1px solid var(--qc-border)',
              }}
            >
              <span
                style={{ width: 8, height: 8, borderRadius: 4, background: group.color, flex: '0 0 auto' }}
              />
              <Input
                size="small"
                defaultValue={group.name}
                onBlur={(e) => void rename(group, e.target.value)}
                onPressEnter={(e) => void rename(group, (e.target as HTMLInputElement).value)}
                style={{ flex: 1 }}
              />
              <span className="qc-count-chip qc-mono">{group.symbolIds.length}</span>
              {GROUP_COLOR_OPTIONS.map((option) => (
                <button
                  key={option.value}
                  type="button"
                  aria-label={t(option.label)}
                  onClick={() => void recolor(group, option.value)}
                  style={{
                    width: 14,
                    height: 14,
                    borderRadius: 7,
                    border: groupSwatchColor(group.color) === option.value
                      ? '2px solid var(--qc-text)'
                      : '1px solid var(--qc-border)',
                    background: option.value,
                    cursor: 'pointer',
                    padding: 0,
                  }}
                />
              ))}
              <Button size="small" onClick={() => openBatch(group)}>
                {t('dm_batch_add')}
              </Button>
              <Button
                size="small"
                danger
                type="text"
                icon={<DeleteOutlined />}
                aria-label={t('delete')}
                disabled={group.isDefault}
                onClick={() => void removeGroup(group)}
              />
            </div>
          ))}

          <Divider style={{ margin: '8px 0' }} />
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <Input
              ref={newNameRef}
              size="small"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder={t('dm_group_name_ph')}
              onPressEnter={() => void createGroup()}
              style={{ flex: 1 }}
            />
            {GROUP_COLOR_OPTIONS.map((option) => (
              <button
                key={option.value}
                type="button"
                aria-label={t(option.label)}
                onClick={() => setNewColor(option.value)}
                style={{
                  width: 14,
                  height: 14,
                  borderRadius: 7,
                  border: newColor === option.value ? '2px solid var(--qc-text)' : '1px solid var(--qc-border)',
                  background: option.value,
                  cursor: 'pointer',
                  padding: 0,
                }}
              />
            ))}
            <Button size="small" type="primary" onClick={() => void createGroup()}>
              {t('dm_group_create')}
            </Button>
          </div>
        </div>
      </Modal>

      <Modal
        open={!!batchTarget}
        onCancel={() => setBatchTarget(null)}
        onOk={() => void confirmBatch()}
        title={batchTarget ? `${t('dm_batch_add')} · ${batchTarget.name}` : t('dm_batch_add')}
        okText={t('dm_batch_confirm')}
        cancelText={t('cancel')}
        width={720}
      >
        <Text type="secondary" className="text-xs" style={{ display: 'block', marginBottom: 8 }}>
          {t('dm_batch_hint', { n: candidates.length })}
        </Text>
        <Transfer
          dataSource={candidates.map((id) => ({ key: id, title: id }))}
          titles={[t('dm_batch_source'), t('dm_batch_target')]}
          targetKeys={transferKeys}
          selectedKeys={transferSelected}
          onChange={(next) => setTransferKeys(next.map(String))}
          onSelectChange={(source, target) =>
            setTransferSelected([...source, ...target].map(String))
          }
          showSearch
          styles={{ section: { width: 300, height: 340 } }}
          render={(item) => item.title}
        />
      </Modal>
    </>
  );
}
