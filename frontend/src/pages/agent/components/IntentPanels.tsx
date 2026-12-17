/**
 * 意图专属渲染组件
 * 根据不同的意图类型展示不同的 UI 面板
 */

import React from 'react';
import {
  Card,
  Button,
  Space,
  Typography,
  Progress,
  Collapse,
  theme,
} from 'antd';
import {
  CodeOutlined,
  BarChartOutlined,
  SafetyOutlined,
  PlayCircleOutlined,
} from '@ant-design/icons';
import type { IntentAction } from '../store/agentStore';
import { SD, intentPanelHasData } from './intentActions';
import { useQuantColors } from '@/utils/colors';
import { useTranslation } from 'react-i18next';

const { Text, Title } = Typography;
const { Panel } = Collapse;

interface IntentPanelProps {
  intent: string;
  roleName: string;
  content: string;
  structuredData: Record<string, unknown>;
  actions: IntentAction[];
  onAction: (actionType: string) => void;
}

// 将结构化数据中的值安全转换为数字，非数字返回 0
const toNumber = (value: unknown): number => {
  const num = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(num) ? num : 0;
};

// 角色主题颜色映射
// ponytail: bgColor 和 color 都从 antd token 动态派生，跟随主题切换。
// icon 保持为静态常量（React 元素引用稳定，不触发重渲染）。
const ROLE_ICONS: Record<string, React.ReactNode> = {
  '策略工程师': <CodeOutlined />,
  '回测分析师': <BarChartOutlined />,
  '风控顾问': <SafetyOutlined />,
  'AI 训练师': <PlayCircleOutlined />,
  'AI 助手': <CodeOutlined />,
};

export interface RoleTheme {
  color: string;
  bgColor: string;
  icon: React.ReactNode;
}

/** 从 antd token 派生角色主题 — 颜色跟随主题切换 */
function deriveRoleTheme(roleName: string, token: ReturnType<typeof theme.useToken>['token']): RoleTheme {
  const fallbackIcon = ROLE_ICONS['AI 助手'];
  const icon = ROLE_ICONS[roleName] ?? fallbackIcon;

  // bgColor 映射到 antd token 的 colorXxxBg 语义色（O2：antd token 恒有定义，无需 hex fallback）
  const bgMap: Record<string, { color: string; bg: string }> = {
    '策略工程师': { color: token.colorInfo,        bg: token.colorInfoBg },
    '回测分析师': { color: token.colorSuccess,     bg: token.colorSuccessBg },
    '风控顾问':   { color: token.colorWarning,     bg: token.colorWarningBg },
    // 三个装饰色角色改用 antd 预设色板 token（原值就是浅色主题下 purple/cyan/magenta 的 1/6 号，
    // 深色主题下 algorithm 会生成对应的暗色变体，避免"浅底浅字"不可读）
    '交易助手':   { color: token.purple,   bg: token.purple1 },
    '数据分析师': { color: token.cyan,     bg: token.cyan1 },
    'AI 训练师':  { color: token.magenta,  bg: token.magenta1 },
    'AI 助手':    { color: token.colorInfo,        bg: token.colorInfoBg },
  };
  const pair = bgMap[roleName] ?? bgMap['AI 助手'];
  return { color: pair.color, bgColor: pair.bg, icon };
}

/** React hook：跟随主题切换自动更新的角色主题 */
function useRoleTheme(roleName: string): RoleTheme {
  const { token } = theme.useToken();
  return deriveRoleTheme(roleName, token);
}

/**
 * 角色/数据徽标：qc-chip 形制 + 色值 tint（§2.3 公式 40% 边 + 8% 底）。
 * 色值来自 antd token（角色主题）或 O2 保留装饰色，此处只做形制统一。
 */
const TintChip = ({ color, children }: { color: string; children: React.ReactNode }) => (
  <span
    className="qc-chip info"
    style={{
      color,
      borderColor: `color-mix(in srgb, ${color} 40%, transparent)`,
      background: `color-mix(in srgb, ${color} 8%, transparent)`,
    }}
  >
    {children}
  </span>
);

// 策略代码面板
export const StrategyCodePanel: React.FC<IntentPanelProps> = ({
  roleName,
  structuredData,
  actions,
  onAction,
}) => {
  const theme = useRoleTheme(roleName);
  const { t } = useTranslation();
  const codeText = typeof structuredData.code === 'string' ? structuredData.code : '';
  const strategyName = typeof structuredData.strategy_name === 'string' ? structuredData.strategy_name : '';

  return (
    <Card
      title={
        <Space>
          <TintChip color={theme.color}>{roleName}</TintChip>
          <span>{t('agent_panel_strategy_code')}</span>
        </Space>
      }
      style={{ marginTop: 12, backgroundColor: theme.bgColor, borderColor: theme.color }}
      className="qc-card"
    >
      {codeText && (
        <Collapse defaultActiveKey={['1']}>
          <Panel header={t('agent_panel_strategy_code')} key="1">
            <pre style={{
              background: '#1f1f1f', // O2: 特殊装饰色，保留（终端风代码块，亮暗恒深底）
              color: '#f0f0f0', // O2: 特殊装饰色，保留（上行的终端风反白字，成对使用）
              padding: 16,
              borderRadius: 8,
              overflowX: 'auto',
              fontSize: 13,
            }}>
              {codeText}
            </pre>
          </Panel>
        </Collapse>
      )}

      {strategyName && (
        <div style={{ marginTop: 12 }}>
          <Text strong>{t('agent_strategy_name_label')}</Text>
          <TintChip color={theme.color}>{strategyName}</TintChip>
        </div>
      )}

      {actions.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <Title level={5}>{t('agent_quick_actions')}</Title>
          <Space wrap>
            {actions.map((action) => (
              <Button
                key={action.type}
                type="primary"
                ghost
                size="small"
                onClick={() => onAction(action.type)}
              >
                {action.label}
              </Button>
            ))}
          </Space>
        </div>
      )}
    </Card>
  );
};

// 回测结果面板
export const BacktestResultPanel: React.FC<IntentPanelProps> = ({
  roleName,
  structuredData,
  actions,
  onAction,
}) => {
  const theme = useRoleTheme(roleName);
  const quant = useQuantColors();
  const { t } = useTranslation();

  // 收益/夏普/回撤等指标色全部走量化语义色（O2），紫色为行业惯例强调色保留
  // key 为后端 structuredData 的中文字段名（见 SD 常量，数据契约不可改），label 为 i18n 显示文案
  const metrics = [
    { key: SD.annualizedReturn, label: t('annual_return'), value: structuredData[SD.annualizedReturn], suffix: '%', color: quant.positive },
    { key: SD.sharpeRatio, label: t('sharpe_ratio'), value: structuredData[SD.sharpeRatio], suffix: '', color: quant.info },
    { key: SD.maxDrawdown, label: t('max_drawdown'), value: structuredData[SD.maxDrawdown], suffix: '%', color: quant.negative },
    { key: SD.totalReturn, label: t('total_profit'), value: structuredData[SD.totalReturn], suffix: '%', color: quant.positive },
    { key: SD.winRate, label: t('win_rate'), value: structuredData[SD.winRate], suffix: '%', color: '#722ed1' }, // O2: 特殊装饰色，保留
  ].filter((m) => m.value !== undefined);

  return (
    <Card
      title={
        <Space>
          <TintChip color={theme.color}>{roleName}</TintChip>
          <span>{t('agent_panel_backtest_result')}</span>
        </Space>
      }
      style={{ marginTop: 12, backgroundColor: theme.bgColor, borderColor: theme.color }}
      className="qc-card"
    >
      {metrics.map((metric) => {
        const metricValue = toNumber(metric.value);
        return (
          <div key={metric.key} style={{ marginBottom: 12 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%' }}>
              <Text>{metric.label}</Text>
              <Text strong style={{ color: metric.color }}>
                {String(metric.value)}{metric.suffix}
              </Text>
            </div>
            {metric.key === SD.maxDrawdown && (
              <Progress
                percent={Math.abs(metricValue)}
                status={metricValue > 20 ? 'exception' : metricValue > 10 ? 'active' : 'success'}
                strokeColor={metric.color}
                style={{ marginTop: 4 }}
              />
            )}
          </div>
        );
      })}

      {actions.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <Title level={5}>{t('agent_analysis_actions')}</Title>
          <Space wrap>
            {actions.map((action) => (
              <Button
                key={action.type}
                type="primary"
                ghost
                size="small"
                onClick={() => onAction(action.type)}
              >
                {action.label}
              </Button>
            ))}
          </Space>
        </div>
      )}
    </Card>
  );
};

// 风险评估面板
export const RiskAssessmentPanel: React.FC<IntentPanelProps> = ({
  roleName,
  structuredData,
  actions,
  onAction,
}) => {
  const theme = useRoleTheme(roleName);
  const quant = useQuantColors();
  const { t } = useTranslation();

  // 后端 risk_level 的值是中文（低风险/中风险/高风险），作为数据值参与映射，不可 i18n
  const riskLevel = typeof structuredData.risk_level === 'string' ? structuredData.risk_level : '';
  const riskColors: Record<string, string> = {
    '低风险': quant.positive,
    '中风险': quant.warning,
    '高风险': quant.negative,
  };

  // 只有后端抽出的风险等级是真实数据；渲染层已挡住无数据场景，
  // 不再显示「评估时间 = 当前时间」这类编造字段
  const riskInfo = [
    { label: t('agent_risk_level'), value: riskLevel, color: riskColors[riskLevel] || quant.neutral },
  ];

  return (
    <Card
      title={
        <Space>
          <TintChip color={theme.color}>{roleName}</TintChip>
          <span>{t('agent_panel_risk_assessment')}</span>
        </Space>
      }
      style={{ marginTop: 12, backgroundColor: theme.bgColor, borderColor: theme.color }}
      className="qc-card"
    >
      <div style={{ marginBottom: 16 }}>
        <Space orientation="vertical" size="middle">
          {riskInfo.map((item) => (
            <Space key={item.label}>
              <Text>{item.label}：</Text>
              <TintChip color={item.color}>{item.value}</TintChip>
            </Space>
          ))}
        </Space>
      </div>

      <div style={{ marginBottom: 16 }}>
        <Title level={5}>{t('agent_risk_warning_title')}</Title>
        <div style={{ padding: 12, background: 'color-mix(in srgb, var(--qc-error) 8%, var(--qc-bg))', borderRadius: 8 }}>
          <Text type="danger">
            {t('agent_risk_disclaimer')}
          </Text>
        </div>
      </div>

      {actions.length > 0 && (
        <div>
          <Title level={5}>{t('agent_risk_actions')}</Title>
          <Space wrap>
            {actions.map((action) => (
              <Button
                key={action.type}
                type="primary"
                ghost
                size="small"
                onClick={() => onAction(action.type)}
              >
                {action.label}
              </Button>
            ))}
          </Space>
        </div>
      )}
    </Card>
  );
};

// 通用面板（默认）。general/rl_training 在后端 build_actions 无映射恒空 actions，
// 空壳卡片只剩标题纯属噪音——整卡不渲染（2026-11-26，此前对话流下出现一张只有「AI 助手 对话」标题的蓝卡）
export const GeneralPanel: React.FC<IntentPanelProps> = ({
  roleName,
  actions,
  onAction,
}) => {
  const theme = useRoleTheme(roleName);
  const { t } = useTranslation();

  if (actions.length === 0) return null;

  return (
    <Card
      title={
        <Space>
          <TintChip color={theme.color}>{roleName}</TintChip>
          <span>{t('agent_panel_general')}</span>
        </Space>
      }
      style={{ marginTop: 12, backgroundColor: theme.bgColor, borderColor: theme.color }}
      className="qc-card"
    >
      {actions.length > 0 && (
        <div>
          <Title level={5}>{t('agent_quick_actions')}</Title>
          <Space wrap>
            {actions.map((action) => (
              <Button
                key={action.type}
                type="primary"
                ghost
                size="small"
                onClick={() => onAction(action.type)}
              >
                {action.label}
              </Button>
            ))}
          </Space>
        </div>
      )}
    </Card>
  );

};

// 根据意图类型选择面板组件。
// trading_decision / data_query 后端没有抽取分支（structuredData 恒 {}），面板只会显示占位文案，
// 已移除映射；未知意图同样不渲染，避免空壳卡。
export const IntentPanelRenderer: React.FC<IntentPanelProps> = ({
  intent,
  ...props
}) => {
  const panelMap: Record<string, React.FC<IntentPanelProps>> = {
    strategy_generation: StrategyCodePanel,
    backtest: BacktestResultPanel,
    risk_assessment: RiskAssessmentPanel,
    rl_training: GeneralPanel,
    general: GeneralPanel,
  };

  const PanelComponent = panelMap[intent];
  if (!PanelComponent) return null;
  // 业务面板必须有真实数据支撑才渲染（general/rl_training 走 actions，actions 空时自身返回 null）
  if (intent !== 'general' && intent !== 'rl_training' && !intentPanelHasData(intent, props.structuredData)) {
    return null;
  }
  return <PanelComponent intent={intent} {...props} />;
};
