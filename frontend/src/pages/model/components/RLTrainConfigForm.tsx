import { Form, Select, InputNumber, Button, Space, Switch } from 'antd';
import { ExperimentOutlined } from '@ant-design/icons';
import { useTranslation } from 'react-i18next';
import InstrumentSelect from '@/components/InstrumentSelect';
import MarketSelectionFields from '@/market/MarketSelectionFields';
import { buildCryptoInstrumentId } from '@/utils/instrumentId';
import { SYSTEM_CONFIG } from '@/pages/data/dataConfig';
import type { AssetClass, InstrumentClass } from '@/market/types';

const { Option } = Select;

export interface RLTrainConfig {
  /** 完整标的身份 SYMBOL.VENUE；raw symbol 由后端派生 */
  instrument_id: string;
  /** 仅表单态：驱动标的候选与校验，不提交 */
  asset_class?: AssetClass;
  venue?: string;
  instrument_class?: InstrumentClass;
  interval: string;
  algorithm: string;
  timesteps: number;
  reward: string;
  learning_rate: number;
  initial_capital: number;
  transaction_cost: number;
  lookback_days: number;
  walk_forward: boolean;
  hpo: boolean;
}

interface RLTrainConfigFormProps {
  onSubmit: (values: RLTrainConfig) => void;
  training: boolean;
  backtesting: boolean;
  onCancel?: () => void;
}

export default function RLTrainConfigForm({
  onSubmit,
  training,
  backtesting,
  onCancel,
}: RLTrainConfigFormProps) {
  const [form] = Form.useForm<RLTrainConfig>();
  const { t } = useTranslation();
  // 市场三元组：决定标的候选；改市场即清空已选标的，避免旧身份残留
  const assetClass = (Form.useWatch('asset_class', form) as AssetClass | undefined) ?? 'crypto';
  const venue = Form.useWatch('venue', form) as string | undefined;
  const instrumentClass = Form.useWatch('instrument_class', form) as InstrumentClass | undefined;

  return (
    <Form
      form={form}
      layout="vertical"
      initialValues={{
        algorithm: 'ppo',
        // 与改造前「默认 BTCUSDT」等价：系统交易所 + 现货拼完整身份，用户可改
        asset_class: 'crypto',
        venue: SYSTEM_CONFIG.exchange.toUpperCase(),
        instrument_class: 'spot',
        instrument_id: buildCryptoInstrumentId('BTCUSDT', SYSTEM_CONFIG.exchange, 'spot'),
        interval: '1h',
        timesteps: 10000,
        reward: 'pnl',
        learning_rate: 3e-4,
        initial_capital: 100000,
        transaction_cost: 0.001,
        lookback_days: 90,
        walk_forward: false,
        hpo: false,
      }}
      onFinish={onSubmit}
    >
      <Form.Item label={t('rlcf_label_algorithm')} name="algorithm" rules={[{ required: true }]}>
        <Select>
          <Option value="ppo">PPO (Proximal Policy Optimization)</Option>
          <Option value="sac">SAC (Soft Actor-Critic)</Option>
          <Option value="a2c">A2C (Advantage Actor-Critic)</Option>
        </Select>
      </Form.Item>

      {/* 市场三元组独占一行：训练标的的 Venue/合约类别必须显式给出，不做默认猜测 */}
      <div style={{ marginBottom: 4 }}>
        <MarketSelectionFields
          feature="research"
          layout="row"
          onSelectionChange={(_selection, reason) => {
            if (reason === 'user') form.setFieldValue('instrument_id', undefined);
          }}
        />
      </div>

      <Form.Item
        label={t('rlcf_label_symbol')}
        name="instrument_id"
        rules={[{ required: true }]}
      >
        {/* 统一身份下拉：值是完整 SYMBOL.VENUE，后端据此定位数据与模型身份 */}
        <InstrumentSelect
          assetClass={assetClass}
          venue={venue}
          instrumentClass={instrumentClass}
          query={
            venue ? { exchange: venue, type: instrumentClass === 'swap' ? 'future' : 'spot' } : undefined
          }
        />
      </Form.Item>

      <Form.Item label={t('rlcf_label_interval')} name="interval">
        <Select>
          <Option value="15m">{t('rlcf_opt_15m')}</Option>
          <Option value="1h">{t('rlcf_opt_1h')}</Option>
          <Option value="4h">{t('rlcf_opt_4h')}</Option>
          <Option value="1d">{t('rlcf_opt_1d')}</Option>
        </Select>
      </Form.Item>

      <Form.Item label={t('rlcf_label_timesteps')} name="timesteps" rules={[{ required: true }]}>
        <InputNumber min={100} max={1000000} step={1000} style={{ width: '100%' }} />
      </Form.Item>

      <Form.Item label={t('rlcf_label_reward')} name="reward">
        <Select>
          <Option value="pnl">{t('rlcf_opt_pnl')}</Option>
          <Option value="sharpe">{t('rlcf_opt_sharpe')}</Option>
          <Option value="sortino">{t('rlcf_opt_sortino')}</Option>
        </Select>
      </Form.Item>

      <Form.Item label={t('rlcf_label_learning_rate')} name="learning_rate">
        <InputNumber min={1e-6} max={1e-2} step={1e-5} style={{ width: '100%' }} />
      </Form.Item>

      <Form.Item label={t('rlcf_label_initial_capital')} name="initial_capital">
        <InputNumber min={1000} max={10000000} step={1000} style={{ width: '100%' }} />
      </Form.Item>

      <Form.Item label={t('rlcf_label_fee')} name="transaction_cost">
        <InputNumber min={0} max={0.1} step={0.0001} style={{ width: '100%' }} />
      </Form.Item>

      <Form.Item label={t('rlcf_label_lookback')} name="lookback_days">
        <InputNumber min={1} max={365} step={1} style={{ width: '100%' }} />
      </Form.Item>

      <Form.Item label={t('rlcf_label_walk_forward')} name="walk_forward" valuePropName="checked">
        <Switch disabled />
      </Form.Item>

      <Form.Item label={t('rlcf_label_hpo')} name="hpo" valuePropName="checked">
        <Switch disabled />
      </Form.Item>

      <Form.Item>
        <Space style={{ width: '100%' }}>
          <Button
            type="primary"
            htmlType="submit"
            icon={<ExperimentOutlined />}
            loading={training}
            disabled={backtesting}
            style={{ flex: 1 }}
          >
            {training ? t('rlcf_btn_training') : t('rlcf_btn_start')}
          </Button>
          {training && onCancel && (
            <Button onClick={onCancel}>{t('rlcf_btn_cancel')}</Button>
          )}
        </Space>
      </Form.Item>
    </Form>
  );
}
