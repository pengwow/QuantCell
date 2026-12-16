/**
 * 统一合约身份工具：instrument_id = SYMBOL.VENUE。
 *
 * 数据池、采集接口和 K 线原始数据仍是 raw symbol（如 BTCUSDT）；只有回测、
 * Worker、订单/成交/持仓等统一身份链路才使用这里的映射。venue 必须来自当前
 * 表单显式选择的交易所，绝不默认 BINANCE，也不从 raw symbol 猜测。
 */
export type InstrumentId = string;

export class InstrumentIdError extends Error {
  constructor(
    readonly code: 'VENUE_REQUIRED' | 'INVALID_INSTRUMENT_ID',
    readonly value?: string,
  ) {
    super(code);
    this.name = 'InstrumentIdError';
  }
}

export function normalizeInstrumentId(value: string): InstrumentId {
  const text = String(value ?? '').trim().toUpperCase();
  const separator = text.lastIndexOf('.');
  if (separator <= 0 || separator === text.length - 1 || /\s/.test(text)) {
    throw new InstrumentIdError('INVALID_INSTRUMENT_ID', value);
  }
  const venue = text.slice(separator + 1);
  if (venue.includes('.')) {
    throw new InstrumentIdError('INVALID_INSTRUMENT_ID', value);
  }
  return `${text.slice(0, separator)}.${venue}`;
}

export function isInstrumentId(value: unknown): value is InstrumentId {
  if (typeof value !== 'string') return false;
  try {
    normalizeInstrumentId(value);
    return true;
  } catch {
    return false;
  }
}

// OKX 永续原生 instId 形如 BTC-USDT-SWAP；旧衍生标签还有 :SWAP / -PERP。
// 这些都是市场后缀，不属于币种代码（与后端 instrument_migration 同口径）。
const CRYPTO_DERIVATIVE_SUFFIXES = ['-PERP', '-SWAP', ':SWAP'] as const;

/**
 * 当前加密市场的显式边界映射。instrument_class=swap 表示加密永续，canonical
 * symbol 追加 -PERP；spot 保持 raw symbol。
 *
 * 已经是完整 ID 的输入只做规范化，不用当前交易所覆盖其原有 venue。
 */
export function buildCryptoInstrumentId(
  rawSymbol: string,
  exchange: string | undefined | null,
  instrumentClass: 'spot' | 'swap',
): InstrumentId {
  const raw = String(rawSymbol ?? '').trim().toUpperCase();
  if (raw.includes('.')) return normalizeInstrumentId(raw);

  const venue = String(exchange ?? '').trim().toUpperCase();
  if (!venue) throw new InstrumentIdError('VENUE_REQUIRED', raw);
  if (!raw || /\s/.test(raw)) throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);

  const derivativeSuffix = CRYPTO_DERIVATIVE_SUFFIXES.find((suffix) => raw.endsWith(suffix));
  const code = derivativeSuffix ? raw.slice(0, -derivativeSuffix.length) : raw;
  const compact = code.replace(/[/_-]/g, '');
  if (!compact) throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);
  const suffix = derivativeSuffix || instrumentClass === 'swap' ? '-PERP' : '';
  return `${compact}${suffix}.${venue}`;
}

/** 按市场三元组的显式边界把 raw 转成完整 ID；市场参数不足时抛错，不猜 venue。 */
export function buildInstrumentIdForMarket(
  rawSymbol: string,
  assetClass: 'crypto' | 'stock' | 'futures',
  venue: string | undefined,
  instrumentClass: 'spot' | 'swap' | 'equity' | 'futures' | undefined,
): InstrumentId {
  const raw = String(rawSymbol ?? '').trim();
  if (!raw) throw new InstrumentIdError('INVALID_INSTRUMENT_ID', rawSymbol);
  if (assetClass === 'stock') {
    const v = String(venue ?? '').trim().toUpperCase();
    if (US_VENUES.includes(v as 'XNYS' | 'XNAS')) {
      return buildUsInstrumentId(raw, v);
    }
    const id = buildCnAInstrumentId(raw);
    if (venue && instrumentIdVenue(id) !== v) {
      throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);
    }
    return id;
  }
  if (assetClass === 'crypto') {
    if (instrumentClass !== 'spot' && instrumentClass !== 'swap') {
      throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);
    }
    return buildCryptoInstrumentId(raw, venue, instrumentClass);
  }
  if (assetClass === 'futures') {
    if (instrumentClass !== 'futures') {
      throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);
    }
    return buildCffexIfInstrumentId(raw, venue);
  }
  throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);
}

const CN_A_SSE_PREFIXES = ['600', '601', '603', '605'] as const;
const CN_A_SZSE_PREFIXES = ['000', '001', '002', '003'] as const;

/** 沪深主板普通 A 股：与后端 market/cn_a_share.py 的代码段保持同一显式边界。 */
export function buildCnAInstrumentId(rawSymbol: string): InstrumentId {
  const raw = String(rawSymbol ?? '').trim().toUpperCase();
  if (raw.includes('.')) {
    const normalized = normalizeInstrumentId(raw);
    const [code, venue] = [
      normalized.slice(0, normalized.lastIndexOf('.')),
      instrumentIdVenue(normalized),
    ];
    const derived = cnAVenueForCode(code);
    if (venue !== derived) {
      throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);
    }
    return normalized;
  }
  return `${raw}.${cnAVenueForCode(raw)}`;
}

export function cnAVenueForCode(code: string): 'XSHG' | 'XSHE' {
  if (!/^\d{6}$/.test(code)) {
    throw new InstrumentIdError('INVALID_INSTRUMENT_ID', code);
  }
  if (CN_A_SSE_PREFIXES.some((prefix) => code.startsWith(prefix))) return 'XSHG';
  if (CN_A_SZSE_PREFIXES.some((prefix) => code.startsWith(prefix))) return 'XSHE';
  throw new InstrumentIdError('INVALID_INSTRUMENT_ID', code);
}

export function isCnAInstrumentId(value: string | null | undefined): boolean {
  if (!value || !isInstrumentId(value)) return false;
  try {
    buildCnAInstrumentId(value);
    return true;
  } catch {
    return false;
  }
}

const US_VENUES = ['XNYS', 'XNAS'] as const;
// ticker：1-5 位大写字母，允许 .B/-B 份额类后缀（BRK.B、BF.B），与后端 market/us/share.py 同边界
const US_TICKER_RE = /^[A-Z]{1,5}([.-][A-Z]{1,2})?$/;

/** 美股：venue 必须显式（ticker 无法推导交易所），不猜测。 */
export function buildUsInstrumentId(rawSymbol: string, venue: string | undefined | null): InstrumentId {
  const raw = String(rawSymbol ?? '').trim().toUpperCase();
  const v = String(venue ?? '').trim().toUpperCase();
  if (!US_VENUES.includes(v as 'XNYS' | 'XNAS')) {
    throw new InstrumentIdError('VENUE_REQUIRED', raw);
  }
  const suffix = raw.includes('.') ? raw.slice(raw.lastIndexOf('.') + 1) : '';
  if (US_VENUES.includes(suffix as 'XNYS' | 'XNAS')) {
    // 已是完整 ID：规范化并校验 venue 一致
    const normalized = normalizeInstrumentId(raw);
    if (instrumentIdVenue(normalized) !== v) throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);
    return normalized;
  }
  // 份额类 ticker（BRK.B）内部含点但后缀不是 venue，走 ticker 校验后追加显式 venue
  if (!US_TICKER_RE.test(raw)) throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);
  return `${raw}.${v}`;
}

export function isUsInstrumentId(value: string | null | undefined): boolean {
  if (!value || !isInstrumentId(value)) return false;
  return US_VENUES.includes(instrumentIdVenue(value) as 'XNYS' | 'XNAS');
}

const CFFEX_INDEX_FUTURES_RE = /^(IF|IH|IC|IM)\d{4}$/;

/** CFFEX 股指期货到期合约（IF/IH/IC/IM）：裸代码必须显式给 CFFEX，完整 ID 不覆盖原 venue。 */
export function buildCffexIfInstrumentId(
  rawSymbol: string,
  venue: string | undefined | null,
): InstrumentId {
  const raw = String(rawSymbol ?? '').trim().toUpperCase();
  if (raw.includes('.')) {
    const normalized = normalizeInstrumentId(raw);
    const code = normalized.slice(0, normalized.lastIndexOf('.'));
    if (instrumentIdVenue(normalized) !== 'CFFEX' || !CFFEX_INDEX_FUTURES_RE.test(code)) {
      throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);
    }
    return normalized;
  }
  if (String(venue ?? '').trim().toUpperCase() !== 'CFFEX') {
    throw new InstrumentIdError('VENUE_REQUIRED', raw);
  }
  if (!CFFEX_INDEX_FUTURES_RE.test(raw)) throw new InstrumentIdError('INVALID_INSTRUMENT_ID', raw);
  return `${raw}.CFFEX`;
}

export function isCffexIfInstrumentId(value: string | null | undefined): boolean {
  if (!value || !isInstrumentId(value)) return false;
  try {
    buildCffexIfInstrumentId(value, 'CFFEX');
    return true;
  } catch {
    return false;
  }
}

/**
 * 用数据层 raw symbol 在“本次已选择的完整 ID 列表”中反查对应身份。
 * 只做候选内匹配，绝不根据 raw 猜测 venue；找不到时返回 null。
 */
export function findInstrumentIdByRawSymbol(
  rawSymbol: string,
  candidates: InstrumentId[],
): InstrumentId | null {
  if (isInstrumentId(rawSymbol)) return normalizeInstrumentId(rawSymbol);
  const compact = String(rawSymbol ?? '').toUpperCase().replace(/[^A-Z0-9]/g, '');
  if (!compact) return null;
  return candidates.find((instrumentId) => {
    try {
      return instrumentIdToRawSymbol(instrumentId)
        .toUpperCase()
        .replace(/[^A-Z0-9]/g, '') === compact;
    } catch {
      return false;
    }
  }) ?? null;
}

/** 读取显式 venue；不提供默认交易所。 */
export function instrumentIdVenue(instrumentId: string): string {
  const normalized = normalizeInstrumentId(instrumentId);
  return normalized.slice(normalized.lastIndexOf('.') + 1);
}

/** 仅用于采集/行情边界：去掉 venue 与 canonical 的 -PERP 身份后缀。 */
export function instrumentIdToRawSymbol(instrumentId: string): string {
  if (!instrumentId) return '';
  const normalized = normalizeInstrumentId(instrumentId);
  const symbol = normalized.slice(0, normalized.lastIndexOf('.'));
  return symbol.endsWith('-PERP') ? symbol.slice(0, -'-PERP'.length) : symbol;
}

/** 统一身份展示必须保留完整 SYMBOL.VENUE，禁止截取首个代码或推断交易所。 */
export function formatInstrumentId(value: string | null | undefined): string {
  return value ? String(value) : '—';
}

/** 精确按完整 ID 筛选；禁止 includes/normalize 后互相包含的跨品种串号匹配。 */
export function isSameInstrument(
  left: string | null | undefined,
  right: string | null | undefined,
): boolean {
  if (!left || !right) return false;
  try {
    return normalizeInstrumentId(left) === normalizeInstrumentId(right);
  } catch {
    return false;
  }
}
