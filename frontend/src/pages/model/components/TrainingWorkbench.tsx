import { useEffect, useRef, useState } from 'react';
import { Alert, App as AntdApp, Button, Card, Flex, Space } from 'antd';
import { ExperimentOutlined } from '@ant-design/icons';
import { useTranslation } from 'react-i18next';
import RLTrainConfigForm, { type RLTrainConfig } from './RLTrainConfigForm';
import RLTrainingProgress from './RLTrainingProgress';
import RLTrainingResult, { type TrainingResult } from './RLTrainingResult';
import { rlApi, type RLTrainTask } from '@/api/rlApi';

interface TrainingWorkbenchProps {
  // 训练成功 → ModelHub 切到模型总表 Tab 并刷新列表
  onTrainSuccess: () => void;
}

// 训练工作台：迁自 RLTrainingPage 的主训练流程（去掉模型列表 / 回测区，那两块职责归统一模型总表）
export default function TrainingWorkbench({ onTrainSuccess }: TrainingWorkbenchProps) {
  const { message } = AntdApp.useApp();
  const { t } = useTranslation();
  const [training, setTraining] = useState(false);
  const [task, setTask] = useState<RLTrainTask | null>(null);
  const [result, setResult] = useState<TrainingResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  // 任务 id 供取消按钮使用；mounted 防止卸载后继续轮询写状态
  const taskIdRef = useRef<string | null>(null);
  const cancelledRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

  /**
   * 发起训练：走 async 任务端点（提交拿 task_id → 轮询快照），不再调同步 /rl/train。
   * 根因修复：「取消训练」此前只 abort 前端 fetch，后端同步训练无感知、
   * 继续跑完并把模型落库；async 任务的取消经后端 cancel_event 在阶段边界
   * 协作生效，终态 cancelled/error 均不落模型文件。
   */
  const handleStartTraining = async (values: RLTrainConfig) => {
    setTraining(true);
    setTask(null);
    setResult(null);
    setError(null);
    cancelledRef.current = false;

    try {
      const { task_id } = await rlApi.trainAsync({
        algorithm: values.algorithm,
        instrument_id: values.instrument_id,
        interval: values.interval,
        total_timesteps: values.timesteps,
        reward_type: values.reward,
        walk_forward: values.walk_forward,
      });
      taskIdRef.current = task_id;

      // 轮询任务快照驱动进度 UI；比 SSE 简单且断线自愈
      while (mountedRef.current) {
        const snap = await rlApi.getTrainTask(task_id);
        if (!mountedRef.current) return;
        setTask(snap);
        if (snap.status === 'done') {
          const trained: TrainingResult = {
            model_id: snap.result?.model_id || snap.model_path || '',
            status: 'completed',
            metrics: snap.result?.metrics ?? {},
          };
          setResult(trained);
          message.success(t('rlwb_msg_success', { id: trained.model_id }));
          onTrainSuccess();
          break;
        }
        if (snap.status === 'cancelled') {
          setError(t('rlwb_msg_cancelled'));
          break;
        }
        if (snap.status === 'error') {
          throw new Error(snap.error || t('rlwb_msg_failed'));
        }
        await sleep(2000);
      }
    } catch (err) {
      const e = err as { message?: string };
      // 主动取消后残余报错按取消口径展示，不弹「训练失败」误导用户
      const msg = cancelledRef.current
        ? t('rlwb_msg_cancelled')
        : e.message || t('rlwb_msg_failed');
      setError(msg);
      if (!cancelledRef.current) {
        message.error(msg);
      }
    } finally {
      taskIdRef.current = null;
      if (mountedRef.current) {
        setTraining(false);
      }
    }
  };

  /** 取消训练：调后端 cancel 端点，任务在阶段边界协作取消（秒级生效） */
  const handleCancelTraining = async () => {
    cancelledRef.current = true;
    const taskId = taskIdRef.current;
    if (!taskId) return;
    try {
      await rlApi.cancelTrainTask(taskId);
    } catch {
      // 任务已终态/已完成：忽略，轮询会拿到终态并收尾
    }
    message.info(t('rlwb_msg_cancelled'));
  };

  return (
    <Space orientation="vertical" size="middle" style={{ display: 'flex' }} className="w-full">
      <Card
        className="qc-card"
        title={
          <span>
            <ExperimentOutlined /> {t('rlwb_title_config')}
          </span>
        }
      >
        <RLTrainConfigForm
          onSubmit={handleStartTraining}
          training={training}
          backtesting={false}
          onCancel={handleCancelTraining}
        />
      </Card>

      {error && (
        <Alert
          type="error"
          showIcon
          title={t('rlwb_msg_failed')}
          description={error}
          closable
          onClose={() => setError(null)}
        />
      )}

      {training && <RLTrainingProgress task={task} />}

      {result && (
        <Flex vertical gap={12}>
          <RLTrainingResult result={result} />
          <Alert
            type="success"
            showIcon
            title={t('rlwb_title_done')}
            action={
              <Button size="small" type="primary" onClick={onTrainSuccess}>
                {t('rlwb_goto_hub')}
              </Button>
            }
          />
        </Flex>
      )}
    </Space>
  );
}
