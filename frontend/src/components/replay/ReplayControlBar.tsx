/**
 * ReplayControlBar — 三处回放共用的统一控制条。
 * 两行布局：单步/播放/重置 + 速度 + 跳到时间（可选）；进度徽标 + 滑块 + 时间戳（可选）。
 * 独有动作用 actionsSlot 注入（如组合回放的「跳到下一笔成交」）。
 */
import type React from 'react';
import { Button, Card, Col, DatePicker, Row, Select, Slider, Space, Tooltip } from 'antd';
import {
  CaretRightOutlined,
  PauseOutlined,
  ReloadOutlined,
  StepBackwardOutlined,
  StepForwardOutlined,
} from '@ant-design/icons';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { SPEED_OPTIONS } from '@/hooks/useReplayClock';

export interface ReplayControlBarProps {
  isPlaying: boolean;
  speed: number;
  /** 进度总数（K 线根数 / 组合格数） */
  totalCount: number;
  /** 当前索引（0-based） */
  currentIndex: number;
  /** 整体禁用（数据未就绪时）；单步另有 canStepBack/Forward 细粒度控制 */
  disabled?: boolean;
  /** 单步后退是否可用；默认 currentIndex > 0。块感知场景传显式值 */
  canStepBack?: boolean;
  /** 单步前进是否可用；默认 currentIndex < totalCount - 1 */
  canStepForward?: boolean;
  /** 滑块 tooltip 与右侧时间戳取值；不传则不显示右侧时间戳 */
  timestampAt?: (index: number) => number;
  /** 跳到时间（DatePicker）；传入才显示，收原始毫秒时间戳，定位逻辑归页面 */
  onSeekTime?: (tsMs: number) => void;
  onTogglePlay: () => void;
  /** delta=+1 前进一步 / -1 后退一步 */
  onStep: (delta: number) => void;
  onReset: () => void;
  onChangeSpeed: (speed: number) => void;
  onSeekIndex: (index: number) => void;
  /** Row1 末尾自定义动作位 */
  actionsSlot?: React.ReactNode;
}

const formatTs = (ts?: number) => (ts ? dayjs(ts).format('YYYY-MM-DD HH:mm:ss') : '-');

const ReplayControlBar: React.FC<ReplayControlBarProps> = ({
  isPlaying,
  speed,
  totalCount,
  currentIndex,
  disabled = false,
  canStepBack,
  canStepForward,
  timestampAt,
  onSeekTime,
  onTogglePlay,
  onStep,
  onReset,
  onChangeSpeed,
  onSeekIndex,
  actionsSlot,
}) => {
  const { t } = useTranslation();
  // 未传时按索引推导默认禁用语义
  const backDisabled = disabled || !(canStepBack ?? currentIndex > 0);
  const fwdDisabled = disabled || !(canStepForward ?? currentIndex < totalCount - 1);
  const tooltipFormatter = timestampAt
    ? (v?: number) => formatTs(timestampAt(v ?? 0))
    : undefined;

  return (
    <Card size="small" className="qc-card">
      <Space orientation="vertical" size="small" style={{ display: 'flex', width: '100%' }}>
        <Row align="middle" gutter={[12, 12]}>
          <Col>
            <Space>
              <Tooltip title={t('backtest_step_backward')}>
                <Button icon={<StepBackwardOutlined />} onClick={() => onStep(-1)} disabled={backDisabled} />
              </Tooltip>
              {/* 播放/暂停共用一枚 primary 方形按钮，icon-only 悬浮 Tooltip */}
              <Tooltip title={isPlaying ? t('pause') : t('play')}>
                <Button
                  type="primary"
                  icon={isPlaying ? <PauseOutlined /> : <CaretRightOutlined />}
                  onClick={onTogglePlay}
                  disabled={disabled}
                />
              </Tooltip>
              <Tooltip title={t('backtest_step_forward')}>
                <Button icon={<StepForwardOutlined />} onClick={() => onStep(1)} disabled={fwdDisabled} />
              </Tooltip>
              <Tooltip title={t('backtest_reset_replay')}>
                <Button icon={<ReloadOutlined />} onClick={onReset} disabled={disabled} />
              </Tooltip>
            </Space>
          </Col>
          <Col>
            <Space>
              <span>{t('backtest_speed_label')}</span>
              <Select
                value={speed}
                onChange={onChangeSpeed}
                style={{ width: 90 }}
                options={SPEED_OPTIONS.map((s) => ({ label: `${s}x`, value: s }))}
              />
            </Space>
          </Col>
          {onSeekTime && (
            <Col>
              <Space>
                <span>{t('backtest_jump_to_time')}</span>
                {/* 非受控：选中即回调，值不上屏（与行情回放页原交互一致） */}
                <DatePicker
                  showTime
                  onChange={(v) => v && onSeekTime(v.valueOf())}
                  placeholder={t('backtest_second_precision')}
                  disabled={disabled}
                />
              </Space>
            </Col>
          )}
          {actionsSlot && <Col>{actionsSlot}</Col>}
        </Row>
        <Row align="middle" gutter={[12, 12]}>
          <Col flex="none">
            {/* 回放进度徽标：§6.2 count-chip 口径（mono 10px 全圆），代替 antd Badge */}
            <span className="qc-count-chip qc-mono">
              {currentIndex + 1} / {Math.max(totalCount, 0)}
            </span>
          </Col>
          <Col flex="auto" style={{ padding: '0 12px' }}>
            <Slider
              min={0}
              max={Math.max(totalCount - 1, 0)}
              value={currentIndex}
              onChange={onSeekIndex}
              disabled={disabled || totalCount === 0}
              tooltip={timestampAt ? { formatter: tooltipFormatter } : undefined}
            />
          </Col>
          {timestampAt && (
            <Col flex="none">
              <span className="qc-mono" style={{ fontSize: 12, color: 'var(--qc-text-secondary)' }}>
                {formatTs(timestampAt(currentIndex))}
              </span>
            </Col>
          )}
        </Row>
      </Space>
    </Card>
  );
};

export default ReplayControlBar;
