import { describe, expect, it } from 'vitest';
import {
  buildCnAInstrumentId,
  buildCryptoInstrumentId,
  InstrumentIdError,
  instrumentIdToRawSymbol,
  instrumentIdVenue,
  isCnAInstrumentId,
  isSameInstrument,
} from './instrumentId';

describe('instrumentId', () => {
  it('现货与永续分别生成 SYMBOL.VENUE / SYMBOL-PERP.VENUE', () => {
    expect(buildCryptoInstrumentId('BTCUSDT', 'binance', 'spot')).toBe('BTCUSDT.BINANCE');
    expect(buildCryptoInstrumentId('BTC/USDT', 'BINANCE', 'futures')).toBe('BTCUSDT-PERP.BINANCE');
    expect(buildCryptoInstrumentId('BTCUSDT-PERP', 'binance', 'futures')).toBe('BTCUSDT-PERP.BINANCE');
  });

  it('交易所为空时拒绝映射，不硬编码 venue', () => {
    expect(() => buildCryptoInstrumentId('BTCUSDT', undefined, 'spot')).toThrowError(
      new InstrumentIdError('VENUE_REQUIRED', 'BTCUSDT'),
    );
    expect(() => buildCryptoInstrumentId('BTCUSDT', '', 'futures')).toThrowError(
      InstrumentIdError,
    );
  });

  it('完整 ID 不被当前表单交易所覆盖', () => {
    expect(buildCryptoInstrumentId('ETHUSDT.OKX', 'binance', 'spot')).toBe('ETHUSDT.OKX');
  });

  it('只在行情/采集边界反解 raw symbol，展示值仍保留完整 ID', () => {
    expect(instrumentIdToRawSymbol('BTCUSDT-PERP.BINANCE')).toBe('BTCUSDT');
    expect(instrumentIdToRawSymbol('BTCUSDT.BINANCE')).toBe('BTCUSDT');
    expect(instrumentIdVenue('BTCUSDT-PERP.BINANCE')).toBe('BINANCE');
  });

  it('A 股按代码段构造显式 XSHG/XSHE，不复用 BINANCE 推断', () => {
    expect(buildCnAInstrumentId('600000')).toBe('600000.XSHG');
    expect(buildCnAInstrumentId('000001')).toBe('000001.XSHE');
    expect(buildCnAInstrumentId('601318.XSHG')).toBe('601318.XSHG');
    expect(isCnAInstrumentId('600000.XSHG')).toBe(true);
    expect(isCnAInstrumentId('BTCUSDT.BINANCE')).toBe(false);
  });

  it('A 股拒绝科创/创业/北交所代码及 venue 冲突', () => {
    expect(() => buildCnAInstrumentId('688001')).toThrow(InstrumentIdError);
    expect(() => buildCnAInstrumentId('300001')).toThrow(InstrumentIdError);
    expect(() => buildCnAInstrumentId('600000.XSHE')).toThrow(InstrumentIdError);
  });

  it('完整身份精确比较，不使用包含匹配', () => {
    expect(isSameInstrument('BTCUSDT.BINANCE', 'btcusdt.binance')).toBe(true);
    expect(isSameInstrument('BTCUSDT.BINANCE', 'BTCUSDT.OKX')).toBe(false);
    expect(isSameInstrument('1000PEPEUSDT.BINANCE', 'PEPEUSDT.BINANCE')).toBe(false);
  });
});
