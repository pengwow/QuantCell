import { Card, Flex, Progress } from 'antd';
import type { RLTrainTask } from '@/api/rlApi';

interface RLTrainingProgressProps {
  /** async 训练任务快照（GET /rl/train/{task_id}），由工作台轮询驱动 */
  task: RLTrainTask | null;
}

/**
 * 训练进度卡：数据全部来自后端任务快照（真实口径）。
 * 原实现消费同步端点（无进度推送，percent 恒为 null → 进度条永远 0），
 * 改走 async 任务后以 progress/stage/elapsed_ms 驱动。
 */
export default function RLTrainingProgress({ task }: RLTrainingProgressProps) {
  const percent = task?.progress != null ? Math.round(task.progress * 100) : 0;
  const elapsed = ((task?.elapsed_ms ?? 0) / 1000).toFixed(1);

  return (
    <Card className="qc-card">
      <Progress percent={percent} status="active" />
      <Flex gap={12} style={{ marginTop: 16 }}>
        <div className="qc-kpi" style={{ flex: 1 }}>
          <div className="qc-kpi-lb">当前阶段</div>
          <div className="qc-kpi-num">{task?.stage || '排队中'}</div>
        </div>
        <div className="qc-kpi" style={{ flex: 1 }}>
          <div className="qc-kpi-lb">已耗时</div>
          <div className="qc-kpi-num">
            {elapsed}
            <span style={{ fontSize: 13, fontWeight: 400, marginLeft: 2 }}>s</span>
          </div>
        </div>
        <div className="qc-kpi" style={{ flex: 1 }}>
          <div className="qc-kpi-lb">任务状态</div>
          <div className="qc-kpi-num">{task?.status || '-'}</div>
        </div>
      </Flex>
      {task?.message && (
        <div
          style={{
            marginTop: 12,
            fontSize: 12,
            color: 'var(--qc-text-secondary)',
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
          }}
        >
          {task.message}
        </div>
      )}
    </Card>
  );
}
