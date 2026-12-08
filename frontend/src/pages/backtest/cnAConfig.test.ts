import { describe, expect, it } from 'vitest';
import { cnAFormPayload, cryptoFormPayload, validateCnAForm } from './cnAConfig';

describe('cnAConfig', () => {
  it('生成独立资金所需的 A 股费用字段（资产类别/venue 不属于费用）', () => {
    expect(cnAFormPayload({ commissionRate: 0.00025, stampDutyRate: 0.0005, transferFeeRate: 0.00001 })).toEqual({
      commission_rate: 0.00025,
      stamp_duty_rate: 0.0005,
      transfer_fee_rate: 0.00001,
    });
  });

  it('校验 1d、独立资金、非法板块、跨 venue 与所选 venue 不一致', () => {
    expect(validateCnAForm({ instrumentIds: ['600000.XSHG'], interval: '1d', capitalMode: 'per_symbol', venue: 'XSHG' })).toBeNull();
    expect(validateCnAForm({ instrumentIds: ['600000.XSHG'], interval: '1h', capitalMode: 'per_symbol' })).toBe('cn_a_interval');
    expect(validateCnAForm({ instrumentIds: ['600000.XSHG'], interval: '1d', capitalMode: 'shared' })).toBe('cn_a_capital_mode');
    expect(validateCnAForm({ instrumentIds: ['688001.XSHG'], interval: '1d', capitalMode: 'per_symbol' })).toBe('cn_a_invalid_instrument');
    expect(validateCnAForm({
      instrumentIds: ['600000.XSHG', '000001.XSHE'], interval: '1d', capitalMode: 'per_symbol',
    })).toBe('cn_a_single_venue');
    expect(validateCnAForm({
      instrumentIds: ['600000.XSHG'], interval: '1d', capitalMode: 'per_symbol', venue: 'XSHE',
    })).toBe('cn_a_venue_mismatch');
  });

  it('切回加密时清空 A 股专属字段', () => {
    expect(cryptoFormPayload()).toEqual({
      commission_rate: null,
      stamp_duty_rate: 0,
      transfer_fee_rate: 0,
    });
  });
});
