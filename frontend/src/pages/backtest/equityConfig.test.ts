import { describe, expect, it } from 'vitest';
import { cryptoFormPayload, equityFormPayload, isUsVenue, validateEquityForm } from './equityConfig';

describe('equityConfig', () => {
  it('生成独立资金所需的 A 股费用字段（资产类别/venue 不属于费用）', () => {
    expect(equityFormPayload({ commissionRate: 0.00025, stampDutyRate: 0.0005, transferFeeRate: 0.00001 }, 'XSHG')).toEqual({
      commission_rate: 0.00025,
      stamp_duty_rate: 0.0005,
      transfer_fee_rate: 0.00001,
    });
  });

  it('美股费用只含佣金与监管费，不携带 A 股印花税/过户费', () => {
    expect(equityFormPayload({ commissionRate: 0.0001, regulatoryFeeRate: 0.00002, stampDutyRate: 0.0005 }, 'XNAS')).toEqual({
      commission_rate: 0.0001,
      regulatory_fee_rate: 0.00002,
    });
    expect(equityFormPayload({}, 'XNYS')).toEqual({
      commission_rate: null,
      regulatory_fee_rate: 0,
    });
  });

  it('venue → market 判别', () => {
    expect(isUsVenue('XNYS')).toBe(true);
    expect(isUsVenue('xnas')).toBe(true);
    expect(isUsVenue('XSHG')).toBe(false);
    expect(isUsVenue(undefined)).toBe(false);
  });

  it('校验 1d、独立资金、非法板块、跨 venue 与所选 venue 不一致', () => {
    expect(validateEquityForm({ instrumentIds: ['600000.XSHG'], interval: '1d', capitalMode: 'per_symbol', venue: 'XSHG' })).toBeNull();
    expect(validateEquityForm({ instrumentIds: ['600000.XSHG'], interval: '1h', capitalMode: 'per_symbol' })).toBe('cn_a_interval');
    expect(validateEquityForm({ instrumentIds: ['600000.XSHG'], interval: '1d', capitalMode: 'shared' })).toBe('cn_a_capital_mode');
    expect(validateEquityForm({ instrumentIds: ['688001.XSHG'], interval: '1d', capitalMode: 'per_symbol' })).toBe('cn_a_invalid_instrument');
    expect(validateEquityForm({
      instrumentIds: ['600000.XSHG', '000001.XSHE'], interval: '1d', capitalMode: 'per_symbol',
    })).toBe('cn_a_single_venue');
    expect(validateEquityForm({
      instrumentIds: ['600000.XSHG'], interval: '1d', capitalMode: 'per_symbol', venue: 'XSHE',
    })).toBe('cn_a_venue_mismatch');
  });

  it('美股校验：显式 venue、份额类 ticker、非法 ticker 与跨 venue', () => {
    expect(validateEquityForm({ instrumentIds: ['AAPL.XNAS'], interval: '1d', capitalMode: 'per_symbol', venue: 'XNAS' })).toBeNull();
    expect(validateEquityForm({ instrumentIds: ['BRK.B.XNYS'], interval: '1d', capitalMode: 'per_symbol', venue: 'XNYS' })).toBeNull();
    expect(validateEquityForm({ instrumentIds: ['AAPL.XNAS'], interval: '1h', capitalMode: 'per_symbol', venue: 'XNAS' })).toBe('us_interval');
    expect(validateEquityForm({ instrumentIds: ['AAPL.XNAS'], interval: '1d', capitalMode: 'shared', venue: 'XNAS' })).toBe('us_capital_mode');
    expect(validateEquityForm({ instrumentIds: ['AAPL.XSHG'], interval: '1d', capitalMode: 'per_symbol', venue: 'XNAS' })).toBe('us_invalid_instrument');
    expect(validateEquityForm({
      instrumentIds: ['AAPL.XNAS', 'MSFT.XNAS'], interval: '1d', capitalMode: 'per_symbol', venue: 'XNYS',
    })).toBe('us_venue_mismatch');
    expect(validateEquityForm({
      instrumentIds: ['AAPL.XNAS', 'MSFT.XNYS'], interval: '1d', capitalMode: 'per_symbol', venue: 'XNAS',
    })).toBe('us_single_venue');
  });

  it('切回加密时清空股票专属字段', () => {
    expect(cryptoFormPayload()).toEqual({
      commission_rate: null,
      stamp_duty_rate: 0,
      transfer_fee_rate: 0,
      regulatory_fee_rate: 0,
    });
  });
});
