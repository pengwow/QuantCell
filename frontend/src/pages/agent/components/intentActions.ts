/**
 * 意图面板的入口白名单与数据门槛（纯函数，vitest 直接跑）。
 *
 * action.type 只有能映射到 DynamicRouter 里真实存在的页面才渲染；其余是
 * 「点了只弹提示」的空壳按钮（后端 build_actions 静态映射，与回复内容无关），一律不渲染。
 */
import type { IntentAction } from '../store/agentStore';
import { SD } from '@/constants/agentContract';

export { SD };

/** 意图 action.type → 现有路由（路径均取自 router/DynamicRouter.tsx，勿造新页面） */
export const INTENT_ACTION_ROUTES: Record<string, string> = {
  view_chart: '/chart',                   // 行情图表
  view_kline: '/chart',                   // K 线看图（无独立 K 线路由，图表页承载）
  backtest_strategy: '/backtest/config',  // 回测配置
  optimize_params: '/backtest/config',    // 参数优化在本轮回测配置里做
  view_code: '/strategy-editor',          // 策略编辑器
  deploy_strategy: '/strategy-worker',    // 创建/启动 worker 即部署
};

export const filterIntentActions = (actions: IntentAction[]): IntentAction[] =>
  actions.filter(action => INTENT_ACTION_ROUTES[action.type] !== undefined);

const nonEmptyString = (value: unknown): boolean =>
  typeof value === 'string' && value.trim() !== '';

/**
 * 意图面板是否有真实数据支撑。
 * false = 整卡不渲染：trading_decision / data_query 在后端 extract_structured_data
 * 没有抽取分支（恒返回 {}），保留面板只会恒显示「等待信号 / 暂无结构化数据」占位。
 */
export const intentPanelHasData = (
  intent: string,
  data: Record<string, unknown>,
): boolean => {
  switch (intent) {
    case 'strategy_generation':
      return nonEmptyString(data.code) || nonEmptyString(data.strategy_name);
    case 'backtest':
      return Object.values(SD).some(key => data[key] !== undefined && data[key] !== null);
    case 'risk_assessment':
      return nonEmptyString(data.risk_level);
    default:
      return false;
  }
};
