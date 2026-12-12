// @vitest-environment jsdom
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { I18nextProvider } from 'react-i18next';
import i18n from '@/i18n/config';
import OrderStats from './OrderStats';

beforeAll(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }),
  });
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

afterEach(cleanup);

function renderStats(element: React.ReactElement) {
  return render(<I18nextProvider i18n={i18n}>{element}</I18nextProvider>);
}

describe('OrderStats', () => {
  it('非零计数展示接受/拒绝/撤销与已分类原因', () => {
    renderStats(
      <OrderStats
        accepted={12}
        rejected={3}
        cancelled={2}
        reasons={{ insufficient_margin: 2, invalid_quantity: 1, other: 0 }}
      />,
    );
    expect(screen.getByText(/已接受 12|12 accepted/)).toBeTruthy();
    expect(screen.getByText(/已拒绝 3|3 rejected/)).toBeTruthy();
    expect(screen.getByText(/已撤销 2|2 cancelled/)).toBeTruthy();
    expect(screen.getByText(/保证金不足 × 2|Insufficient margin × 2/)).toBeTruthy();
    expect(screen.getByText(/非法数量或手数 × 1|Invalid quantity or lot size × 1/)).toBeTruthy();
    expect(screen.queryByText(/other × 0/)).toBeNull();
  });

  it('全零且无原因时不渲染，避免旧任务噪声', () => {
    const { container } = renderStats(<OrderStats accepted={0} rejected={0} cancelled={0} />);
    expect(container.innerHTML).toBe('');
  });

  it('字段缺失时不渲染', () => {
    const { container } = renderStats(<OrderStats />);
    expect(container.innerHTML).toBe('');
  });

  it('只有原因映射时仍展示原因，未知码原样保留', () => {
    renderStats(<OrderStats reasons={{ future_new_reason: 4 }} />);
    expect(screen.getByText('future_new_reason × 4')).toBeTruthy();
  });

  it('showReasons=false 时隐藏原因区（期货面板已展示），但保留计数', () => {
    renderStats(
      <OrderStats accepted={5} rejected={1} reasons={{ other: 1 }} showReasons={false} />,
    );
    expect(screen.getByText(/已接受 5|5 accepted/)).toBeTruthy();
    expect(screen.queryByText(/拒单原因|Rejection reasons/)).toBeNull();
    expect(screen.queryByText(/other × 1/)).toBeNull();
  });
});
