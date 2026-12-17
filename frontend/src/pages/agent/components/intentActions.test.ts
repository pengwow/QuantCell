import { describe, expect, it } from 'vitest';
import { filterIntentActions, intentPanelHasData, INTENT_ACTION_ROUTES } from './intentActions';
import type { IntentAction } from '../store/agentStore';

/** backend/agent/api/routes.py build_actions 的静态映射（每类 3 个，共 15 个） */
const BACKEND_ACTIONS: IntentAction[] = [
  { type: 'view_positions', label: '查看持仓' },
  { type: 'place_order', label: '下单交易' },
  { type: 'view_history', label: '历史交易' },
  { type: 'view_chart', label: '查看图表' },
  { type: 'export_report', label: '导出报告' },
  { type: 'optimize_params', label: '参数优化' },
  { type: 'view_code', label: '查看代码' },
  { type: 'deploy_strategy', label: '部署策略' },
  { type: 'backtest_strategy', label: '回测策略' },
  { type: 'view_kline', label: '查看K线' },
  { type: 'export_data', label: '导出数据' },
  { type: 'compare_symbols', label: '对比分析' },
  { type: 'view_risk_report', label: '风险报告' },
  { type: 'set_stop_loss', label: '设置止损' },
  { type: 'adjust_position', label: '调整仓位' },
];

describe('filterIntentActions', () => {
  it('15 个静态建议按钮里只保留 6 个有真实路由的入口，9 个空壳按钮不渲染', () => {
    const kept = filterIntentActions(BACKEND_ACTIONS);
    expect(kept).toHaveLength(6);
    expect(kept.map(a => a.type)).toEqual([
      'view_chart',
      'optimize_params',
      'view_code',
      'deploy_strategy',
      'backtest_strategy',
      'view_kline',
    ]);
    expect(BACKEND_ACTIONS.length - kept.length).toBe(9);
  });

  it('所有保留项都映射到真实路由，未映射项一律过滤', () => {
    for (const action of filterIntentActions(BACKEND_ACTIONS)) {
      expect(INTENT_ACTION_ROUTES[action.type]).toMatch(/^\//);
    }
    expect(filterIntentActions([{ type: 'unknown_future_action', label: 'x' }])).toEqual([]);
  });
});

describe('intentPanelHasData', () => {
  it('trading_decision / data_query 后端无抽取分支，恒不渲染面板', () => {
    expect(intentPanelHasData('trading_decision', {})).toBe(false);
    expect(intentPanelHasData('trading_decision', { direction: '买入' })).toBe(false);
    expect(intentPanelHasData('data_query', {})).toBe(false);
    expect(intentPanelHasData('data_query', { '年化收益率': 12.3 })).toBe(false);
  });

  it('策略/回测/风控只认后端真实抽出的字段', () => {
    expect(intentPanelHasData('strategy_generation', {})).toBe(false);
    expect(intentPanelHasData('strategy_generation', { code: '  ' })).toBe(false);
    expect(intentPanelHasData('strategy_generation', { code: 'class A: pass' })).toBe(true);
    expect(intentPanelHasData('strategy_generation', { strategy_name: 'dual_ma' })).toBe(true);

    expect(intentPanelHasData('backtest', {})).toBe(false);
    expect(intentPanelHasData('backtest', { 夏普比率: 1.8 })).toBe(true);

    expect(intentPanelHasData('risk_assessment', {})).toBe(false);
    expect(intentPanelHasData('risk_assessment', { risk_level: '低风险' })).toBe(true);
  });
});
