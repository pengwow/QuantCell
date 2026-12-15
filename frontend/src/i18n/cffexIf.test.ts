import { describe, expect, it } from 'vitest';
import { cffexIfMessages } from './cffexIf';

describe('CFFEX IF i18n resources', () => {
  it('中英文 key 完全一致，且新词条没有空文案', () => {
    const zh = cffexIfMessages['zh-CN'] as Record<string, string>;
    const en = cffexIfMessages['en-US'] as Record<string, string>;
    expect(Object.keys(zh).sort()).toEqual(Object.keys(en).sort());
    for (const [key, value] of Object.entries(zh)) {
      expect(value.trim().length, `zh ${key}`).toBeGreaterThan(0);
      expect(en[key]?.trim().length, `en ${key}`).toBeGreaterThan(0);
    }
  });
});
