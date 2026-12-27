// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { App } from 'antd';
import { I18nextProvider } from 'react-i18next';
import type { ReactNode } from 'react';
import dayjs from 'dayjs';
import i18n from '@/i18n/config';
import type { ModelDetail, UnifiedModelRow } from '@/api/modelApi';
import ModelDetailDrawer from './ModelDetailDrawer';

const dataMocks = vi.hoisted(() => ({ getModelDetail: vi.fn() }));
vi.mock('@/api/modelApi', () => ({ modelApi: dataMocks }));

function renderWithProviders(ui: ReactNode) {
  return render(
    <I18nextProvider i18n={i18n}>
      <App>{ui}</App>
    </I18nextProvider>,
  );
}

const row: UnifiedModelRow = {
  file_name: 'rl_model_ppo_1797300717.zip',
  path: '/data/models/rl_model_ppo_1797300717.zip',
  size_mb: 0.13,
  created: 1797300717.112,
  algorithm: 'ppo',
  registered: true,
  model_id: 'rl_model_ppo_1797300717',
  version: '1.0.0',
  stage: 'staging',
  metrics: {},
  oos: { evaluable: true, n_valid_folds: 1, sharpe_ratio: 2802.115, passed: true },
};

const detail: ModelDetail = {
  name: 'rl_model_ppo_1797300717',
  version: '1.0.0',
  stage: 'staging',
  metadata: {
    instrument_id: 'BTCUSDT.BINANCE',
    interval: '1h',
    candle_type: 'spot',
    data_type: 'kline',
    reward_type: 'pnl',
    reward_terms: { pnl: 1, sharpe: 0 },
    transaction_cost: 0.0001,
    total_timesteps: 100,
    elapsed_seconds: 21.2,
    obs_mode: 'features',
    obs_window: 1,
    obs_features: ['close', 'volume'],
  },
  metrics: {},
  artifact_size_bytes: 135333,
  artifact_hash: 'artifact-hash-abc',
  storage_uri: 'rl_model_ppo_1797300717/1.0.0/model.bin',
  algorithm: 'ppo',
  trained_at: '2026-12-15T10:11:57.112+08:00',
  spec_version: 'v1',
  window_size: 1,
  features: [],
  observation_stats_present: true,
  walk_forward: { mean: { sharpe_ratio: 2802.115 } },
};

beforeAll(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: (query: string) => ({
      matches: false, media: query, onchange: null,
      addListener: () => undefined, removeListener: () => undefined,
      addEventListener: () => undefined, removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }),
  });
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});

beforeEach(() => {
  vi.clearAllMocks();
  dataMocks.getModelDetail.mockResolvedValue(detail);
});

afterEach(() => {
  cleanup();
});

describe('ModelDetailDrawer', () => {
  it('已注册模型：详情包含外层展开面板的全部字段，并补充训练元数据', async () => {
    renderWithProviders(<ModelDetailDrawer row={row} onClose={() => undefined} />);

    // 外层展开面板的字段：模型 ID / 文件名 / 算法 / 版本 / 状态 / OOS Sharpe / 创建时间 / 大小 / 路径
    expect(await screen.findByText('rl_model_ppo_1797300717')).toBeTruthy();
    expect(screen.getByText('rl_model_ppo_1797300717.zip')).toBeTruthy();
    expect(screen.getByText('PPO')).toBeTruthy();
    expect(screen.getByText('1.0.0')).toBeTruthy();
    expect(screen.getByText('staging')).toBeTruthy();
    expect(screen.getByText('2802.11')).toBeTruthy();
    // 组件按浏览器本地时区展示；期望值也按本地时区算，避免 CI(UTC) 与本地(+08) 结果不同
    expect(screen.getByText(dayjs(row.created! * 1000).format('YYYY-MM-DD HH:mm:ss'))).toBeTruthy();
    expect(screen.getByText('0.13 MB')).toBeTruthy();
    expect(screen.getByText('/data/models/rl_model_ppo_1797300717.zip')).toBeTruthy();

    // 接口有的更多细节仍在：文件段 + 训练元数据
    expect(screen.getByText('artifact-hash-abc')).toBeTruthy();
    expect(screen.getByText('135333')).toBeTruthy();
    expect(screen.getByText('训练元数据')).toBeTruthy();
    expect(screen.getByText('total_timesteps')).toBeTruthy();
    expect(screen.getByText('BTCUSDT.BINANCE')).toBeTruthy();
    await waitFor(() => expect(dataMocks.getModelDetail).toHaveBeenCalledWith('rl_model_ppo_1797300717'));
  });

  it('未注册模型：不拉详情，也展示与外层一致的摘要字段', async () => {
    const unregistered: UnifiedModelRow = {
      ...row,
      registered: false,
      model_id: null,
      version: '',
      stage: '',
      oos: { evaluable: true, n_valid_folds: 1, sharpe_ratio: 2793.0469, passed: true },
    };
    renderWithProviders(<ModelDetailDrawer row={unregistered} onClose={() => undefined} />);

    expect(await screen.findByText('rl_model_ppo_1797300717.zip')).toBeTruthy();
    expect(screen.getByText('未注册')).toBeTruthy();
    expect(screen.getByText('2793.05')).toBeTruthy();
    expect(screen.getByText('0.13 MB')).toBeTruthy();
    expect(screen.getByText('/data/models/rl_model_ppo_1797300717.zip')).toBeTruthy();
    expect(dataMocks.getModelDetail).not.toHaveBeenCalled();
  });
});
