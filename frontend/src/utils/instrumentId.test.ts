import { describe, expect, it } from 'vitest';
import {
  buildCffexIfInstrumentId,
  buildCnAInstrumentId,
  buildCryptoInstrumentId,
  buildInstrumentIdForMarket,
  buildUsInstrumentId,
  InstrumentIdError,
  instrumentIdToRawSymbol,
  instrumentIdVenue,
  isCffexIfInstrumentId,
  isCnAInstrumentId,
  isSameInstrument,
  isUsInstrumentId,
} from './instrumentId';

describe('instrumentId', () => {
  it('现货与永续分别生成 SYMBOL.VENUE / SYMBOL-PERP.VENUE', () => {
    expect(buildCryptoInstrumentId('BTCUSDT', 'binance', 'spot')).toBe('BTCUSDT.BINANCE');
    expect(buildCryptoInstrumentId('BTC/USDT', 'BINANCE', 'swap')).toBe('BTCUSDT-PERP.BINANCE');
    expect(buildCryptoInstrumentId('BTCUSDT-PERP', 'binance', 'swap')).toBe('BTCUSDT-PERP.BINANCE');
  });

  it('OKX USDT 永续 instId（BTC-USDT-SWAP）归一到 canonical 身份，不把 SWAP 当币种', () => {
    expect(buildCryptoInstrumentId('BTC-USDT-SWAP', 'OKX', 'swap')).toBe('BTCUSDT-PERP.OKX');
    expect(buildInstrumentIdForMarket('BTC-USDT-SWAP', 'crypto', 'OKX', 'swap')).toBe('BTCUSDT-PERP.OKX');
    expect(buildCryptoInstrumentId('BTC-USDT', 'OKX', 'spot')).toBe('BTCUSDT.OKX');
    // 旧衍生标签同样只当市场后缀；Binance 既有紧缩/分隔写法行为不变
    expect(buildCryptoInstrumentId('BTC/USDT:SWAP', 'OKX', 'swap')).toBe('BTCUSDT-PERP.OKX');
    expect(buildCryptoInstrumentId('BTC/USDT-SWAP', 'BINANCE', 'swap')).toBe('BTCUSDT-PERP.BINANCE');
  });

  it('交易所为空时拒绝映射，不硬编码 venue', () => {
    expect(() => buildCryptoInstrumentId('BTCUSDT', undefined, 'spot')).toThrowError(
      new InstrumentIdError('VENUE_REQUIRED', 'BTCUSDT'),
    );
    expect(() => buildCryptoInstrumentId('BTCUSDT', '', 'swap')).toThrowError(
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

  it('美股显式 venue，不推导', () => {
    expect(buildUsInstrumentId('AAPL', 'XNAS')).toBe('AAPL.XNAS');
    expect(buildUsInstrumentId('BRK.B', 'XNYS')).toBe('BRK.B.XNYS');
    expect(buildUsInstrumentId('BRK.B.XNYS', 'XNYS')).toBe('BRK.B.XNYS');
    expect(() => buildUsInstrumentId('AAPL', undefined)).toThrow(InstrumentIdError);
    expect(() => buildUsInstrumentId('AAPL', 'XSHG')).toThrow(InstrumentIdError);
    expect(() => buildUsInstrumentId('AAPL.XNAS', 'XNYS')).toThrow(InstrumentIdError);
    expect(() => buildUsInstrumentId('TOOLONGTICKER', 'XNAS')).toThrow(InstrumentIdError);
    expect(isUsInstrumentId('AAPL.XNAS')).toBe(true);
    expect(isUsInstrumentId('BRK.B.XNYS')).toBe(true);
    expect(isUsInstrumentId('600000.XSHG')).toBe(false);
  });

  it('stock 按 venue 分派 cn_a/us', () => {
    expect(buildInstrumentIdForMarket('AAPL', 'stock', 'XNAS', 'equity')).toBe('AAPL.XNAS');
    expect(buildInstrumentIdForMarket('600000', 'stock', 'XSHG', 'equity')).toBe('600000.XSHG');
    expect(buildInstrumentIdForMarket('600000', 'stock', undefined, 'equity')).toBe('600000.XSHG');
    expect(() => buildInstrumentIdForMarket('AAPL', 'stock', undefined, 'equity')).toThrow(InstrumentIdError);
  });

  it('CFFEX 股指期货接受 IF/IH/IC/IM 四位年月到期合约，裸代码必须显式 CFFEX', () => {
    expect(buildCffexIfInstrumentId('IF2512', 'CFFEX')).toBe('IF2512.CFFEX');
    expect(buildCffexIfInstrumentId('if2601.cffex', undefined)).toBe('IF2601.CFFEX');
    expect(buildInstrumentIdForMarket('IF2512', 'futures', 'CFFEX', 'futures')).toBe('IF2512.CFFEX');
    expect(isCffexIfInstrumentId('IF2512.CFFEX')).toBe(true);
    for (const accepted of ['IH2512.CFFEX', 'IC2512.CFFEX', 'IM2512.CFFEX']) {
      expect(buildCffexIfInstrumentId(accepted, 'CFFEX')).toBe(accepted);
      expect(isCffexIfInstrumentId(accepted)).toBe(true);
    }
    for (const invalid of ['T2512.CFFEX', 'IF0.CFFEX', 'IF888.CFFEX', 'IF2512.SHFE']) {
      expect(() => buildCffexIfInstrumentId(invalid, 'CFFEX')).toThrow(InstrumentIdError);
    }
    expect(() => buildCffexIfInstrumentId('IF2512', undefined)).toThrow(InstrumentIdError);
    expect(() => buildInstrumentIdForMarket('IF2512', 'futures', 'SHFE', 'futures')).toThrow(InstrumentIdError);
  });

  it('完整身份精确比较，不使用包含匹配', () => {
    expect(isSameInstrument('BTCUSDT.BINANCE', 'btcusdt.binance')).toBe(true);
    expect(isSameInstrument('BTCUSDT.BINANCE', 'BTCUSDT.OKX')).toBe(false);
    expect(isSameInstrument('1000PEPEUSDT.BINANCE', 'PEPEUSDT.BINANCE')).toBe(false);
  });
});
