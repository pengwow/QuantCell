import { describe, expect, it } from 'vitest';
import {
  buildFuturesBacktestConfig,
  buildFuturesCreateRequest,
  FUTURES_DEFAULT_ACCOUNT,
  marketSpecificFormReset,
  validateFuturesForm,
} from './futuresConfig';

const valid = {
  instrumentIds: ['IF2512.CFFEX'],
  venue: 'CFFEX',
  interval: '1d',
  capitalMode: 'per_symbol',
  runner: 'kernel',
  initialCash: 1_000_000,
  startTime: '2025-11-01',
  endTime: '2025-12-19',
  account: FUTURES_DEFAULT_ACCOUNT,
};

describe('futures payload mapper', () => {
  it('发送完整 IF 身份、kernel/1d/独立资金/CNY 与 futures_account 白名单', () => {
    const payload = buildFuturesBacktestConfig({
      instrumentIds: ['IF2512.CFFEX', 'IF2601.CFFEX'],
      startTime: '2025-11-01 00:00:00',
      endTime: '2025-12-19 00:00:00',
      initialCash: 1_000_000,
      factorNames: [],
      account: {
        marginRate: 0.12,
        maintenanceMarginRate: 0.11,
        openFeeRate: 0.00002,
        closeFeeRate: 0.000021,
        closeTodayFeeRate: 0.0002,
        deliveryFeeRate: 0.00003,
      },
    });

    expect(payload).toEqual({
      asset_class: 'futures',
      instrument_class: 'futures',
      market: 'cffex_if',
      venue: 'CFFEX',
      instrument_ids: ['IF2512.CFFEX', 'IF2601.CFFEX'],
      start_time: '2025-11-01 00:00:00',
      end_time: '2025-12-19 00:00:00',
      interval: '1d',
      initial_cash: 1_000_000,
      capital_mode: 'per_symbol',
      currency: 'CNY',
      runner: 'kernel',
      factor_names: null,
      futures_account: {
        margin_rate: 0.12,
        maintenance_margin_rate: 0.11,
        open_fee_rate: 0.00002,
        close_fee_rate: 0.000021,
        close_today_fee_rate: 0.0002,
        delivery_fee_rate: 0.00003,
      },
    });
    expect(payload).not.toHaveProperty('commission');
    expect(payload).not.toHaveProperty('commission_rate');
    expect(payload).not.toHaveProperty('stamp_duty_rate');
    expect(payload).not.toHaveProperty('transfer_fee_rate');
    expect(payload).not.toHaveProperty('regulatory_fee_rate');
    expect(payload).not.toHaveProperty('margin_specs');
    expect(payload).not.toHaveProperty('leverage');
  });

  it('当前 schema 适配仅剔除三个由后端推导的 extra=forbid 字段，其余契约不变', () => {
    const request = buildFuturesCreateRequest({
      instrumentIds: ['IF2512.CFFEX'],
      startTime: '2025-11-01 00:00:00',
      endTime: '2025-12-19 00:00:00',
      initialCash: 1_000_000,
      account: FUTURES_DEFAULT_ACCOUNT,
    });
    expect(request).not.toHaveProperty('market');
    expect(request).not.toHaveProperty('currency');
    expect(request).not.toHaveProperty('instrument_class');
    expect(request).toMatchObject({
      asset_class: 'futures',
      venue: 'CFFEX',
      interval: '1d',
      runner: 'kernel',
      capital_mode: 'per_symbol',
      futures_account: {
        margin_rate: 0.1,
        maintenance_margin_rate: 0.1,
        open_fee_rate: 0.000023,
        close_fee_rate: 0.000023,
        close_today_fee_rate: 0.00023,
        delivery_fee_rate: 0.000023,
      },
    });
  });

  it('校验非法合约、市场、区间、资金、周期、资金模式、runner 与费率', () => {
    expect(validateFuturesForm(valid)).toBeNull();
    expect(validateFuturesForm({ ...valid, venue: 'SHFE' })).toBe('cffex_if_venue_required');
    expect(validateFuturesForm({ ...valid, instrumentIds: ['IC2512.CFFEX'] })).toBeNull();
    expect(validateFuturesForm({ ...valid, instrumentIds: ['T2512.CFFEX'] })).toBe('cffex_if_invalid_instrument');
    expect(validateFuturesForm({ ...valid, instrumentIds: ['IF888.CFFEX'] })).toBe('cffex_if_invalid_instrument');
    // 主力连续是品种级 ID（rb.SHFE），不可作为回测标的
    expect(validateFuturesForm({ ...valid, instrumentIds: ['rb.SHFE'] })).toBe('cffex_if_invalid_instrument');
    expect(validateFuturesForm({ ...valid, startTime: '2025-12-20', endTime: '2025-12-19' })).toBe('cffex_if_invalid_range');
    expect(validateFuturesForm({ ...valid, initialCash: 0 })).toBe('cffex_if_initial_cash_invalid');
    expect(validateFuturesForm({ ...valid, initialCash: Number.NaN })).toBe('cffex_if_initial_cash_invalid');
    expect(validateFuturesForm({ ...valid, interval: '1h' })).toBe('cffex_if_interval_only');
    expect(validateFuturesForm({ ...valid, capitalMode: 'shared' })).toBe('cffex_if_capital_per_symbol');
    expect(validateFuturesForm({ ...valid, runner: 'python' })).toBe('cffex_if_runner_kernel');
    expect(validateFuturesForm({ ...valid, account: { ...valid.account, marginRate: 0 } })).toBe('cffex_if_margin_rate_invalid');
    expect(validateFuturesForm({ ...valid, account: { ...valid.account, maintenanceMarginRate: 1.1 } })).toBe('cffex_if_maintenance_rate_invalid');
    expect(validateFuturesForm({ ...valid, account: { ...valid.account, openFeeRate: -1 } })).toBe('cffex_if_open_fee_invalid');
    expect(validateFuturesForm({ ...valid, account: { ...valid.account, closeFeeRate: null } })).toBe('cffex_if_close_fee_invalid');
    expect(validateFuturesForm({ ...valid, account: { ...valid.account, closeTodayFeeRate: 2 } })).toBe('cffex_if_close_today_fee_invalid');
    expect(validateFuturesForm({ ...valid, account: { ...valid.account, deliveryFeeRate: undefined } })).toBe('cffex_if_delivery_fee_invalid');
  });

  it('切换市场清理股票/加密/期货专属残留，不把旧费率带到下一市场', () => {
    const fromFutures = marketSpecificFormReset('crypto');
    expect(fromFutures).toMatchObject({
      marginRate: undefined,
      maintenanceMarginRate: undefined,
      openFeeRate: undefined,
      closeFeeRate: undefined,
      closeTodayFeeRate: undefined,
      deliveryFeeRate: undefined,
      commissionRate: null,
      stampDutyRate: 0,
      transferFeeRate: 0,
      regulatoryFeeRate: 0,
      margin_specs: {},
    });

    const stock = marketSpecificFormReset('stock');
    expect(stock).toMatchObject({ commissionRate: 0.00025, stampDutyRate: 0.0005, transferFeeRate: 0.00001 });
    expect(stock.marginRate).toBeUndefined();

    const futures = marketSpecificFormReset('futures');
    expect(futures).toMatchObject(FUTURES_DEFAULT_ACCOUNT);
    expect(futures.commissionRate).toBeNull();
    expect(futures.stampDutyRate).toBe(0);
    expect(futures.margin_specs).toEqual({});
  });
});
