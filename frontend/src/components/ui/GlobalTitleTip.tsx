import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';

/** antd 内部（表头省略、分页、选择器等）仍会写原生 title；统一用同一套主题样式兜底。 */
const ENTER_DELAY = 50;
const VIEWPORT_GAP = 16;
const MAX_WIDTH = 320;

type ActiveTitle = { el: HTMLElement; text: string };
type TipState = { text: string; x: number; y: number; above: boolean };

function placeTip(el: HTMLElement, text: string): TipState {
  const rect = el.getBoundingClientRect();
  const halfWidth = Math.min(MAX_WIDTH, window.innerWidth - VIEWPORT_GAP * 2) / 2;
  const x = Math.min(Math.max(rect.left + rect.width / 2, halfWidth + VIEWPORT_GAP), window.innerWidth - halfWidth - VIEWPORT_GAP);
  const above = rect.top >= 56;
  return { text, x, y: above ? rect.top - 8 : rect.bottom + 8, above };
}

const tipStyle = (tip: TipState): CSSProperties => ({
  position: 'fixed',
  left: tip.x,
  top: tip.y,
  transform: tip.above ? 'translate(-50%, -100%)' : 'translate(-50%, 0)',
  zIndex: 1080,
  maxWidth: 'min(320px, calc(100vw - 32px))',
  padding: '5px 10px',
  borderRadius: 8,
  border: '1px solid var(--qc-border)',
  background: 'var(--qc-surface-raised)',
  boxShadow: 'var(--qc-shadow-bubble)',
  color: 'var(--qc-text)',
  fontSize: 12,
  lineHeight: 1.5,
  whiteSpace: 'pre-wrap',
  overflowWrap: 'anywhere',
  pointerEvents: 'none',
});

/**
 * 挂在应用根部的原生 title 兜底：悬停时临时摘掉 title，阻止浏览器慢提示，
 * 50ms 后弹出自绘提示；移出后还原 title，不影响无障碍语义与后续悬停。
 * 页面显式提示优先用 QcTooltip；这里只接管未改造的原生属性（含 antd 内部生成）。
 */
export function GlobalTitleTip() {
  const [tip, setTip] = useState<TipState | null>(null);
  const timer = useRef<number | null>(null);
  const active = useRef<ActiveTitle | null>(null);
  const shown = useRef(false);

  useEffect(() => {
    const clearTimer = () => {
      if (timer.current !== null) {
        window.clearTimeout(timer.current);
        timer.current = null;
      }
    };
    const close = (restoreTitle = true) => {
      clearTimer();
      shown.current = false;
      setTip(null);
      const current = active.current;
      active.current = null;
      if (restoreTitle && current && current.el.isConnected) {
        current.el.setAttribute('title', current.text);
      }
    };
    const schedule = (el: HTMLElement, text: string) => {
      if (timer.current !== null || shown.current) return;
      timer.current = window.setTimeout(() => {
        timer.current = null;
        if (!el.isConnected || active.current?.el !== el) return;
        shown.current = true;
        setTip(placeTip(el, text));
      }, ENTER_DELAY);
    };
    const onMouseOver = (event: MouseEvent) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      const current = active.current;
      // title 已被摘掉的当前元素仍要认出来：指针在其子节点间移动时不能当成「无提示」关掉。
      if (current && current.el.contains(target)) {
        schedule(current.el, current.text);
        return;
      }
      const el = target.closest<HTMLElement>('[title]');
      if (!el) {
        if (current) close();
        return;
      }
      if (current) close();
      const text = el.getAttribute('title');
      if (!text) return;
      // 先摘掉原生 title，浏览器就不会在 ~0.5s 后再弹一遍。
      el.removeAttribute('title');
      active.current = { el, text };
      schedule(el, text);
    };
    const onMouseOut = (event: MouseEvent) => {
      const current = active.current;
      if (!current) return;
      const target = event.target;
      const related = event.relatedTarget;
      if (target instanceof Node && current.el.contains(target)
        && !(related instanceof Node && current.el.contains(related))) {
        close();
      }
    };
    const onViewportChange = () => {
      // 滚动/缩放后跟随锚点重定位；未到点的 pending 定时器在触发时也会重算坐标。
      const current = active.current;
      if (current && shown.current) setTip(placeTip(current.el, current.text));
    };

    document.addEventListener('mouseover', onMouseOver, true);
    document.addEventListener('mouseout', onMouseOut, true);
    window.addEventListener('scroll', onViewportChange, true);
    window.addEventListener('resize', onViewportChange);
    window.addEventListener('blur', onViewportChange);
    return () => {
      clearTimer();
      const current = active.current;
      active.current = null;
      if (current && current.el.isConnected) current.el.setAttribute('title', current.text);
      document.removeEventListener('mouseover', onMouseOver, true);
      document.removeEventListener('mouseout', onMouseOut, true);
      window.removeEventListener('scroll', onViewportChange, true);
      window.removeEventListener('resize', onViewportChange);
      window.removeEventListener('blur', onViewportChange);
    };
  }, []);

  if (!tip) return null;
  return createPortal(
    <div className="qc-native-title-tip" role="tooltip" style={tipStyle(tip)}>
      {tip.text}
    </div>,
    document.body,
  );
}
