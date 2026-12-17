/**
 * 智能体模块的数据契约字面量（不是 UI 文案，不参与 i18n 迁移）。
 * 中文值是后端契约：结构化指标名来自 backend/agent/api/routes.py 的正则抽取，
 * 工具失败前缀来自 backend/agent/tools/registry.py 的统一返回格式。
 */

/** structuredData 中的中文指标字段名（后端按中文名抽取，**不可改**） */
export const SD = {
  annualizedReturn: '年化收益率',
  sharpeRatio: '夏普比率',
  maxDrawdown: '最大回撤',
  totalReturn: '总收益',
  winRate: '胜率',
} as const;

/** registry 失败统一返回 `错误[<code>]: <message>`，据此判定节点失败 */
export const AGENT_TOOL_ERROR_PREFIX = '错误[';
