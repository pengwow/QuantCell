import { isCffexIfInstrumentId } from '@/utils/instrumentId';
import type {
  AnyMarketMetadata,
  CffexIfMarketMetadata,
  FuturesAccountAssumptions,
  FuturesResult,
} from '@/types/backtest';

type MetadataInput = AnyMarketMetadata | Record<string, AnyMarketMetadata> | null | undefined;
type FuturesInput = FuturesResult | Record<string, FuturesResult> | null | undefined;

export interface FuturesResultView {
  key: string;
  instrumentId?: string;
  metadata?: CffexIfMarketMetadata;
  result: FuturesResult;
}

const FUTURES_RESULT_KEYS = [
  'multiplier',
  'last_trade_date',
  'margin_used',
  'available_margin',
  'settlement_pnl',
  'realized_trade_pnl',
  'total_fees',
  'effective_start',
  'effective_end',
  'settlements',
  'deliveries',
  'liquidations',
  'risk_events',
  'accounts',
  'config',
  'assumptions',
  'account',
  'fee_model',
] as const;

export function isCffexMetadata(value: unknown): value is CffexIfMarketMetadata {
  if (!value || typeof value !== 'object') return false;
  const item = value as Record<string, unknown>;
  return (
    item.market === 'cffex_if' ||
    item.instrument_class === 'futures' ||
    isCffexIfInstrumentId(typeof item.instrument_id === 'string' ? item.instrument_id : undefined)
  );
}

function metadataEntries(metadata: MetadataInput): Array<[string, CffexIfMarketMetadata]> {
  if (!metadata || typeof metadata !== 'object') return [];
  const single = metadata as Record<string, unknown>;
  if (
    typeof single.instrument_id === 'string' ||
    single.market === 'cffex_if' ||
    single.instrument_class === 'futures'
  ) {
    return isCffexMetadata(single) ? [[String(single.instrument_id ?? ''), single]] : [];
  }
  return Object.entries(metadata as Record<string, AnyMarketMetadata>).flatMap(([key, value]) =>
    value && isCffexMetadata(value) ? [[value.instrument_id || key, value] as const] : [],
  );
}

function looksLikeFuturesResult(value: unknown): value is FuturesResult {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const item = value as Record<string, unknown>;
  return FUTURES_RESULT_KEYS.some((key) => key in item)
    || Object.keys(item).some((key) => key.endsWith('_occupied'))
    || typeof item.instrument_id === 'string';
}

function reportRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

/** Rust FutureReport：accounts 是独立资金池，风险事件必须按完整 ID 归属。 */
function flattenFuturesReport(key: string, report: FuturesResult): Array<[string, FuturesResult]> {
  const raw = report as Record<string, unknown>;
  const accounts = Array.isArray(raw.accounts) ? raw.accounts.map(reportRecord) : [];
  const settlements = Array.isArray(raw.settlements) ? raw.settlements : [];
  const riskEvents = Array.isArray(raw.risk_events) ? raw.risk_events.map(reportRecord) : [];
  const config = reportRecord(raw.config);
  const splitEvents = (instrumentId: string, eventType: string) =>
    riskEvents.filter((event) => event.instrument_id === instrumentId && event.event_type === eventType);
  const settleEvents = (instrumentId: string) =>
    settlements.filter((event) => reportRecord(event).instrument_id === instrumentId);

  if (accounts.length > 0) {
    return accounts.map((account) => {
      const id = typeof account.instrument_id === 'string' ? account.instrument_id : key;
      return [id, {
        ...account,
        instrument_id: id,
        assumptions: { ...config, currency: account.currency, multiplier: account.multiplier },
        settlements: settleEvents(id),
        deliveries: splitEvents(id, 'delivery'),
        liquidations: splitEvents(id, 'liquidation'),
        risk_events: riskEvents.filter((event) => event.instrument_id === id),
      } as FuturesResult];
    });
  }

  const id = typeof raw.instrument_id === 'string' ? raw.instrument_id : key;
  return [[id, {
    ...report,
    assumptions: Object.keys(config).length > 0 ? config : report.assumptions,
    deliveries: report.deliveries ?? riskEvents.filter((event) => event.event_type === 'delivery'),
    liquidations: report.liquidations ?? riskEvents.filter((event) => event.event_type === 'liquidation'),
  }]];
}

function futuresEntries(futures: FuturesInput): Array<[string, FuturesResult]> {
  if (!futures || typeof futures !== 'object') return [];
  if (looksLikeFuturesResult(futures)) {
    const id = typeof futures.instrument_id === 'string' ? futures.instrument_id : '';
    return flattenFuturesReport(id, futures);
  }
  return Object.entries(futures as Record<string, FuturesResult>).flatMap(([key, value]) =>
    looksLikeFuturesResult(value) ? flattenFuturesReport(key, value) : [],
  );
}

/** 兼容单品种对象与 {instrument_id: payload} 组合视图；旧结果缺字段时生成空视图。 */
export function buildFuturesResultViews(params: {
  metadata?: MetadataInput;
  futures?: FuturesInput;
  forceFutures?: boolean;
  instrumentIds?: string[];
  selectedInstrument?: string;
}): FuturesResultView[] {
  const metadata = metadataEntries(params.metadata);
  const futures = futuresEntries(params.futures);
  const byKey = new Map<string, FuturesResultView>();

  const put = (key: string, instrumentId: string | undefined, item: Partial<FuturesResultView>) => {
    const normalizedKey = key || instrumentId || '__single__';
    const previous = byKey.get(normalizedKey) ?? { key: normalizedKey, result: {} };
    byKey.set(normalizedKey, {
      ...previous,
      ...item,
      key: normalizedKey,
      instrumentId: instrumentId || previous.instrumentId,
      result: item.result ?? previous.result,
    });
  };

  for (const [key, item] of metadata) {
    put(key, item.instrument_id || key, { metadata: item });
  }
  for (const [key, result] of futures) {
    const id = typeof result.instrument_id === 'string' ? result.instrument_id : key;
    put(key || id, id, { result });
  }

  if (byKey.size === 0 && params.forceFutures) {
    const ids = params.instrumentIds?.length ? params.instrumentIds : [undefined];
    for (const id of ids) put(id ?? '', id, { result: {} });
  }

  let views = [...byKey.values()];
  if (params.selectedInstrument && params.selectedInstrument !== 'all') {
    views = views.filter((view) => view.instrumentId === params.selectedInstrument || view.key === params.selectedInstrument);
  }
  return views;
}

export function firstDefined<T>(...values: Array<T | null | undefined>): T | undefined {
  return values.find((value) => value !== null && value !== undefined);
}

/** 占用担保资金：优先 canonical margin_used，兼容后端 *_occupied 原生键。 */
export function occupiedCollateral(record: object | null | undefined): unknown {
  if (!record || typeof record !== 'object') return undefined;
  const source = record as Record<string, unknown>;
  const occupiedKey = Object.keys(source).find((key) => key === 'occupied' || key.endsWith('_occupied'));
  return firstDefined(source.margin_used, occupiedKey ? source[occupiedKey] : undefined);
}

export function valueOrDash(value: unknown, digits = 2): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'number') {
    return Number.isFinite(value)
      ? value.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
      : '—';
  }
  if (typeof value === 'string' || typeof value === 'bigint') return String(value);
  return '—';
}

export function rateOrDash(value: number | string | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  const rate = Number(value);
  return Number.isFinite(rate) ? `${(rate * 100).toFixed(4)}%` : '—';
}

export function eventTime(event: Record<string, unknown>): string {
  return valueOrDash(event.formatted_time ?? event.trade_date ?? event.trading_date ?? event.date ?? event.timestamp);
}

export function eventQuantity(event: Record<string, unknown>): unknown {
  return firstDefined(event.quantity, event.qty);
}

export function eventPrice(event: Record<string, unknown>): unknown {
  return firstDefined(event.settle_price, event.delivery_price, event.price);
}

export function effectiveRange(
  metadata: CffexIfMarketMetadata | undefined,
  result: FuturesResult,
): { start: unknown; end: unknown } {
  return {
    start: firstDefined(result.effective_start, metadata?.effective_start, metadata?.effective_start_date),
    end: firstDefined(result.effective_end, metadata?.effective_end, metadata?.effective_end_date),
  };
}

/** start_date/end_date 只表示实际行情覆盖，不能冒充截断后的有效回测区间。 */
export function coverageRange(metadata?: CffexIfMarketMetadata): { start: unknown; end: unknown } {
  return {
    start: firstDefined(metadata?.first_trade_date, metadata?.start_date),
    end: firstDefined(metadata?.last_trade_date_in_data, metadata?.end_date),
  };
}

export function requestedRange(
  metadata: CffexIfMarketMetadata | undefined,
  result: FuturesResult,
  fallbackStart?: string,
  fallbackEnd?: string,
): { start: unknown; end: unknown } {
  return {
    start: firstDefined(
      result.requested_start,
      metadata?.requested_start,
      metadata?.requested_start_date,
      fallbackStart,
    ),
    end: firstDefined(
      result.requested_end,
      metadata?.requested_end,
      metadata?.requested_end_date,
      fallbackEnd,
    ),
  };
}

export function assumptionsFor(
  result: FuturesResult,
  fallback?: FuturesAccountAssumptions | object | null,
): FuturesAccountAssumptions {
  const raw = result.assumptions ?? result.account ?? result.fee_model ?? fallback;
  if (!raw || typeof raw !== 'object') return {};
  const source = raw as Record<string, unknown>;
  const keys = [
    'margin_rate',
    'maintenance_margin_rate',
    'open_fee_rate',
    'close_fee_rate',
    'close_today_fee_rate',
    'delivery_fee_rate',
    'currency',
    'multiplier',
  ] as const;
  return Object.fromEntries(keys.filter((key) => key in source).map((key) => [key, source[key]]));
}

export function limitationsFor(metadata?: CffexIfMarketMetadata, result?: FuturesResult): string[] {
  const raw = [metadata?.limitations, result?.limitations].flatMap((value) =>
    Array.isArray(value) ? value : [],
  );
  return [...new Set(raw.filter((item): item is string => typeof item === 'string' && item.length > 0))];
}
