import type { CSSProperties, ReactNode } from 'react';
import { Tooltip, type TooltipProps } from 'antd';

/** 原生 title 约 0.5–1s 才出现；公共提示统一压到 50ms，移出即收起。 */
export const QC_TOOLTIP_ENTER_DELAY = 0.05;

// 颜色只引用主题 CSS 变量，切换 .dark 时 --qc-* 会更新，提示立即跟随亮暗。
const rootStyle = {
  '--ant-tooltip-arrow-background-color': 'var(--qc-surface-raised)',
} as CSSProperties;

const containerStyle: CSSProperties = {
  background: 'var(--qc-surface-raised)',
  color: 'var(--qc-text)',
  border: '1px solid var(--qc-border)',
  boxShadow: 'var(--qc-shadow-bubble)',
};

type QcTooltipProps = Omit<
  TooltipProps,
  'title' | 'mouseEnterDelay' | 'mouseLeaveDelay' | 'styles' | 'color'
> & {
  title: ReactNode;
};

/**
 * 站内统一悬浮提示：替代原生 title 的慢延迟，颜色随亮暗主题切换。
 * 搜索/卡片等被截断的文字可把完整内容传给 title；无内容时 antd 不弹提示。
 * 原生 disabled 元素不派发鼠标事件；调用方需用 span 包住禁用按钮再作为 children。
 */
export function QcTooltip({ title, children, ...rest }: QcTooltipProps) {
  return (
    <Tooltip
      {...rest}
      title={title}
      mouseEnterDelay={QC_TOOLTIP_ENTER_DELAY}
      mouseLeaveDelay={0}
      styles={{ root: rootStyle, container: containerStyle }}
    >
      {children}
    </Tooltip>
  );
}
