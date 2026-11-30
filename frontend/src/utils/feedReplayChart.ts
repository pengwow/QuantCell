import type { ChartShellHandle } from '@/components/chart/ChartShell';

/**
 * 回放统一喂数四连：
 * 1. refreshData           — 重载截断后的 bars（图表 getBars 只暴露已播放区间）
 * 2. recalculateIndicators — 本地指标在截断数组上重算（避免未来函数偷看）
 * 3. recalcBackendIndicators — 需后端执行的自定义指标重算（内部 1s 节流 + 在途门闩）
 * 4. getChart().scrollToDataIndex — klinecharts 重载后可见区不锚定游标，显式滚回当前 bar
 */
export function feedReplayChart(shell: ChartShellHandle | null, index: number): void {
  if (!shell) return;
  shell.refreshData();
  shell.recalculateIndicators();
  shell.recalcBackendIndicators();
  shell.getChart()?.scrollToDataIndex(index);
}
