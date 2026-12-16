// @vitest-environment jsdom
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import i18n from '@/i18n/config';
import OkxDemoNotice from './OkxDemoNotice';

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

afterEach(async () => {
  cleanup();
  await i18n.changeLanguage('zh-CN');
});

describe('OkxDemoNotice', () => {
  it('选中 OKX 时显示中文 Demo(testnet) 标识', async () => {
    await i18n.changeLanguage('zh-CN');
    render(<OkxDemoNotice venue="OKX" />);
    expect(screen.getByText(/Demo（testnet）/)).toBeTruthy();
  });

  it('英文环境下显示英文 Demo(testnet) 标识', async () => {
    await i18n.changeLanguage('en-US');
    render(<OkxDemoNotice venue="OKX" />);
    expect(screen.getByText(/Demo \(testnet\)/)).toBeTruthy();
  });

  it('非 OKX 交易所不显示', () => {
    const { container } = render(<OkxDemoNotice venue="BINANCE" />);
    expect(container.textContent).toBe('');
  });
});
