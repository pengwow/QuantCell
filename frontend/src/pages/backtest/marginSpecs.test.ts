import { describe, expect, it } from 'vitest';
import { buildMarginSpecsPayload, pickDirectSymbols } from './marginSpecs';

const BTC = 'BTCUSDT-PERP.BINANCE';
const ETH = 'ETHUSDT-PERP.BINANCE';
const SOL = 'SOLUSDT-PERP.BINANCE';

describe('pickDirectSymbols', () => {
  it('排除数据池占位符，保留完整 instrument_id', () => {
    expect(pickDirectSymbols([BTC, 'pool_12', ETH])).toEqual([BTC, ETH]);
  });

  it('未选择时返回空数组', () => {
    expect(pickDirectSymbols(undefined)).toEqual([]);
  });
});

describe('buildMarginSpecsPayload', () => {
  it('按当前 instrument_id 顺序生成数组并补默认值', () => {
    expect(buildMarginSpecsPayload(undefined, [BTC, ETH])).toEqual([
      { instrument_id: BTC, leverage: 1, margin_mode: 'cross' },
      { instrument_id: ETH, leverage: 1, margin_mode: 'cross' },
    ]);
  });

  it('保留用户已填的杠杆与模式', () => {
    const payload = buildMarginSpecsPayload(
      { [BTC]: { leverage: 20, margin_mode: 'isolated' } },
      [BTC],
    );
    expect(payload).toEqual([{ instrument_id: BTC, leverage: 20, margin_mode: 'isolated' }]);
  });

  it('丢弃已不在本次回测列表里的残留键', () => {
    const payload = buildMarginSpecsPayload(
      { [BTC]: { leverage: 5, margin_mode: 'cross' }, [SOL]: { leverage: 10, margin_mode: 'cross' } },
      [BTC],
    );
    expect(payload).toHaveLength(1);
    expect(payload[0].instrument_id).toBe(BTC);
  });

  it('排除数据池占位符', () => {
    const payload = buildMarginSpecsPayload(undefined, ['pool_3', BTC]);
    expect(payload).toEqual([{ instrument_id: BTC, leverage: 1, margin_mode: 'cross' }]);
  });

  it('杠杆被清空时回退 1', () => {
    const payload = buildMarginSpecsPayload({ [BTC]: { margin_mode: 'isolated' } }, [BTC]);
    expect(payload[0].leverage).toBe(1);
  });
});
