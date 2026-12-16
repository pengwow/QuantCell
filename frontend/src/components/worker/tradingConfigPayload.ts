/**
 * Worker 创建/编辑共用的 trading_config 构造：字段与后端 `worker.schemas.TradingConfig` 一致，
 * 旧扁平字段（exchange / market_type / timeframe）已不再提交。
 */
import type { TradingConfig } from '../../types/worker';
import type { InstrumentId } from '@/utils/instrumentId';

export type WorkerTradingConfigPayload = Pick<
  TradingConfig,
  'asset_class' | 'venue' | 'instrument_class' | 'instruments_config' | 'interval' | 'trading_mode'
>;

export function buildWorkerTradingConfig(
  values: Pick<
    WorkerTradingConfigPayload,
    'asset_class' | 'venue' | 'instrument_class' | 'interval' | 'trading_mode'
  >,
  instrumentIds: InstrumentId[],
): WorkerTradingConfigPayload {
  return {
    asset_class: values.asset_class,
    venue: values.venue,
    instrument_class: values.instrument_class,
    instruments_config: { type: 'instruments', instrument_ids: instrumentIds },
    interval: values.interval,
    trading_mode: values.trading_mode,
  };
}
