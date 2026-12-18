// @vitest-environment jsdom
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { GlobalTitleTip } from './GlobalTitleTip';
import { QcTooltip } from './QcTooltip';

beforeAll(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: (query: string) => ({
      matches: false, media: query, onchange: null,
      addListener: () => undefined, removeListener: () => undefined,
      addEventListener: () => undefined, removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }),
  });
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});

afterEach(cleanup);

describe('QcTooltip', () => {
  it('悬浮展示自定义提示，不再残留浏览器原生 title', async () => {
    render(
      <QcTooltip title="完整名称">
        <span>截断名称</span>
      </QcTooltip>,
    );

    const trigger = screen.getByText('截断名称');
    expect(trigger.getAttribute('title')).toBeNull();

    fireEvent.mouseEnter(trigger);
    const tip = await screen.findByText('完整名称', {}, { timeout: 1000 });
    expect(tip).toBeTruthy();
    const container = tip.closest('.ant-tooltip-container') as HTMLElement;
    expect(container).toBeTruthy();
    expect(container.getAttribute('style')).toContain('var(--qc-surface-raised)');
    expect(container.getAttribute('style')).toContain('var(--qc-text)');
    expect(container.getAttribute('style')).toContain('var(--qc-border)');
  });
});

describe('GlobalTitleTip', () => {
  it('接管 antd 内部生成的原生 title，移出后还原', async () => {
    render(
      <>
        <GlobalTitleTip />
        <button type="button" title="上一页"><span>‹</span></button>
      </>,
    );

    const button = screen.getByRole('button', { name: '‹' });
    fireEvent.mouseOver(button);
    expect(button.getAttribute('title')).toBeNull();
    // 真实浏览器在指针进入子节点时还会再发 mouseover；摘掉 title 后不能误判为离开。
    fireEvent.mouseOver(button.querySelector('span')!);

    const tip = await screen.findByRole('tooltip', {}, { timeout: 1000 });
    expect(tip.textContent).toBe('上一页');
    expect(tip.getAttribute('style')).toContain('var(--qc-surface-raised)');
    expect(tip.getAttribute('style')).toContain('var(--qc-text)');

    fireEvent.mouseOut(button.querySelector('span')!, { relatedTarget: document.body });
    expect(button.getAttribute('title')).toBe('上一页');
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
  });
});
