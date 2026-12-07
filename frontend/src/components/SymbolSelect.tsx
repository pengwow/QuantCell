/**
 * SymbolSelect — 全站「标的 / 交易对」下拉唯一入口。
 *
 * 覆盖：回测配置（多选 + 自选组）、Worker 创建/编辑、数据采集表单、
 * 模型中心训练与回测、集成组合回测、智能体部署、指标提醒。
 *
 * 统一三件事（以前各页自己拼，选项目径互不一致）：
 *  1. 数据源：GET /data-pools/collection/symbols（自选组 + 裸标的），按 query 在模块级缓存；
 *  2. 选项形制：utils/symbolOptions 构造（组色圆点 + 组名 + 「N 标的 · 自选组」）；
 *  3. 取值：多选选自选组当场展开成组内标的（不再需要各页在提交时各写一遍 pool_ 解析）。
 *
 * 标的增删只需改数据池/交易所标的表，所有引用点自动跟随。
 */
import { useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { message, Select, Spin } from 'antd';
import type { SelectProps } from 'antd';
import { useTranslation } from 'react-i18next';
import { dataApi } from '@/api/dataApi';
import type { DataPoolRecord } from '@/api/dataApi';
import { QUANT_COLORS } from '@/utils/colors';
import { buildSymbolOptions, expandPoolSelection } from '@/utils/symbolOptions';
import {
  buildCnAInstrumentId,
  buildCryptoInstrumentId,
  InstrumentIdError,
  isInstrumentId,
  normalizeInstrumentId,
} from '@/utils/instrumentId';

export interface SymbolSource {
  dataPools?: DataPoolRecord[];
  directSymbols?: string[];
}

export interface SymbolSelectProps extends Omit<SelectProps, 'options'> {
  /** 多选；不传为单选 */
  mode?: 'multiple';
  /** 外部数据源（页面已取到标的列表时传，省一次请求） */
  source?: SymbolSource;
  /** getCollectionSymbols 查询参数；缺省 = 全部有效交易所标的 */
  query?: Record<string, string>;
  /** 单选场景默认不列自选组（选一个组没有意义）；多选默认列 */
  allowPools?: boolean;
  /** 值形态：slash = BTC/USDT（默认）；compact = BTCUSDT（模型中心/研究 raw 口径） */
  valueFormat?: 'slash' | 'compact';
  /**
   * 回测/Worker 统一身份模式：提交 SYMBOL.VENUE。venue 只取当前表单 exchange，
   * marketType=futures 时映射为 -PERP；数据采集/研究页不得开启此模式。
   */
  instrumentMode?: {
    exchange?: string;
    marketType?: string;
    /** cn_a 时按六位代码推导 XSHG/XSHE，绝不走加密 ID/交易所推断。 */
    market?: 'crypto' | 'cn_a';
  };
  /** 交易所未确定时选择 raw 标的/自选组的提示；缺省使用通用 i18n 文案。 */
  venueRequiredMessage?: string;
}

const sourceCache = new Map<string, Promise<SymbolSource>>();

const loadSource = (key: string, query: Record<string, string>): Promise<SymbolSource> => {
  const cached = sourceCache.get(key);
  if (cached) return cached;
  const task = dataApi
    .getCollectionSymbols(query)
    .then((res) => ({ dataPools: res?.data_pools ?? [], directSymbols: res?.direct_symbols ?? [] }))
    .catch((error) => {
      // 失败不缓存：网络恢复后下一次挂载重试
      console.error('[SymbolSelect] load symbols failed:', error);
      sourceCache.delete(key);
      return { dataPools: [], directSymbols: [] };
    });
  sourceCache.set(key, task);
  return task;
};

const toCompact = (symbol: string): string =>
  symbol.replace(/[/_-]/g, '').toUpperCase();

export default function SymbolSelect({
  source,
  query = {},
  mode,
  allowPools,
  valueFormat = 'slash',
  instrumentMode,
  venueRequiredMessage,
  onChange,
  showSearch = true,
  allowClear = true,
  placeholder,
  ...rest
}: SymbolSelectProps) {
  const { t } = useTranslation();
  // 数据采集接口的 exchange 使用小写；完整 ID 的 venue 由 buildCryptoInstrumentId 统一大写。
  // queryKey 是字符串：调用方传内联 query 对象时，effect 也不会因引用变化重复加载。
  const queryKey = JSON.stringify(query.exchange
    ? { ...query, exchange: query.exchange.toLowerCase() }
    : query);
  // 外部给了 source 就直接用（调用方常在 render 里现造对象，不进 state 就不存在自激）
  const [remote, setRemote] = useState<SymbolSource | undefined>(undefined);
  const loaded = source ?? remote;
  // 还没拿到任何数据才算 loading（请求失败会落成空 source，不会永久转圈）
  const loading = !loaded;
  const withPools = allowPools ?? mode === 'multiple';
  const instrumentExchange = instrumentMode?.exchange;
  const instrumentMarketType = instrumentMode?.marketType;

  const toOptionValue = (symbol: string): string => {
    if (instrumentMode && isInstrumentId(symbol)) {
      return instrumentMode.market === 'cn_a' ? buildCnAInstrumentId(symbol) : normalizeInstrumentId(symbol);
    }
    const raw = valueFormat === 'compact' ? toCompact(symbol) : symbol;
    if (!instrumentMode) return raw;
    try {
      if (instrumentMode.market === 'cn_a') return buildCnAInstrumentId(raw);
      return buildCryptoInstrumentId(raw, instrumentExchange, instrumentMarketType);
    } catch (error) {
      // 未选交易所时保留 raw 仅用于展示；onChange 会阻止提交并提示，不猜测 venue。
      if (error instanceof InstrumentIdError && error.code === 'VENUE_REQUIRED') return raw;
      throw error;
    }
  };

  const toInstrumentValue = (value: string): string => {
    if (!instrumentMode) {
      return valueFormat === 'compact' ? toCompact(value) : value;
    }
    if (isInstrumentId(value)) {
      return instrumentMode.market === 'cn_a' ? buildCnAInstrumentId(value) : normalizeInstrumentId(value);
    }
    if (instrumentMode.market === 'cn_a') return buildCnAInstrumentId(value);
    if (!instrumentExchange?.trim()) throw new InstrumentIdError('VENUE_REQUIRED', value);
    // 已选交易所时，手动输入的非 pool 值仍必须是完整 ID，不静默补 venue。
    throw new InstrumentIdError('INVALID_INSTRUMENT_ID', value);
  };

  const poolRawToInstrument = (raw: string): string =>
    instrumentMode?.market === 'cn_a'
      ? buildCnAInstrumentId(raw)
      : buildCryptoInstrumentId(raw, instrumentExchange, instrumentMarketType);

  useEffect(() => {
    if (source) return undefined;
    let alive = true;
    void loadSource(queryKey, JSON.parse(queryKey) as Record<string, string>).then((next) => {
      if (!alive) return;
      setRemote(next);
    });
    return () => {
      alive = false;
    };
  }, [source, queryKey]);

  const options = useMemo(() => {
    const directSymbols = (loaded?.directSymbols ?? []).map(toOptionValue);
    const picked = buildSymbolOptions({
      dataPools: withPools ? loaded?.dataPools : [],
      directSymbols,
      poolMeta: (count) => t('symbol_pool_meta', { count }),
    });
    if (withPools) return picked;

    // 单选不出「自选组」本身（一组标的没法折成一个 symbol），但把组内标的按组名分组
    // 列出来：用户仍能顺着自选组找标的，值仍是裸 symbol（不会提交 pool_x）。
    const pools = loaded?.dataPools ?? [];
    const seen = new Set<string>();
    const groups: { label: ReactNode; name: string; options: { value: string; label: string; name: string }[] }[] = [];
    for (const pool of pools) {
      const leaves: { value: string; label: string; name: string }[] = [];
      for (const symbol of pool.symbols ?? []) {
        const value = toOptionValue(symbol);
        if (!value || seen.has(value)) continue;
        seen.add(value);
        leaves.push({ value, label: value, name: value });
      }
      if (!leaves.length) continue;
      groups.push({
        name: pool.name,
        label: (
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
            <span
              aria-hidden
              style={{
                width: 8,
                height: 8,
                borderRadius: '50%',
                backgroundColor: pool.color || QUANT_COLORS.info,
                flexShrink: 0,
              }}
            />
            <span>{pool.name}</span>
            <span style={{ color: 'var(--qc-text-tertiary)', fontSize: 12 }}>
              {t('symbol_pool_meta', { count: leaves.length })}
            </span>
          </span>
        ),
        options: leaves,
      });
    }
    if (!groups.length) return picked;
    // 组内已列的标的从平铺段去掉（同一 symbol 在组里和平铺里出现两次会让用户以为有两个）
    return [...groups, ...picked.filter((option) => !seen.has(option.value))];
  }, [loaded, withPools, valueFormat, instrumentMode, instrumentExchange, instrumentMarketType, instrumentMode?.market, t]);

  // 多选：pool_<id> 当场展开成组内 raw 成分，再按当前 exchange/market_type
  // 映射成完整 instrument_id，去重保序；缺 venue 时拒绝本次选择。
  const handleChange: SelectProps['onChange'] = (value, option) => {
    try {
      if (mode === 'multiple' && Array.isArray(value)) {
        const selected = value as string[];
        const expanded = expandPoolSelection(
          selected,
          loaded?.dataPools,
          poolRawToInstrument,
        ).filter((item) => !item.startsWith('pool_'));
        // 非 pool 的现有/手动值单独严格校验；pool 占位由展开逻辑消费。
        for (const item of selected) {
          if (!item.startsWith('pool_')) toInstrumentValue(item);
        }
        onChange?.(expanded as never, option);
        return;
      }
      const next = typeof value === 'string' ? toInstrumentValue(value) : value;
      onChange?.(next as never, option);
    } catch (error) {
      if (error instanceof InstrumentIdError && error.code === 'VENUE_REQUIRED') {
        message.warning(venueRequiredMessage ?? t('instrument_venue_required'));
        return;
      }
      if (error instanceof InstrumentIdError) {
        message.warning(t('instrument_id_invalid', { value: error.value ?? '' }));
        return;
      }
      throw error;
    }
  };

  return (
    <Select
      {...rest}
      mode={mode === 'multiple' && instrumentMode ? 'tags' : mode}
      showSearch={showSearch}
      allowClear={allowClear}
      placeholder={placeholder ?? t('select_symbol_or_group_placeholder')}
      loading={loading}
      options={options}
      onChange={handleChange}
      notFoundContent={loading ? <Spin size="small" /> : rest.notFoundContent}
      filterOption={(input, option) => {
        if (!input) return true;
        // label 已是 JSX（组色圆点 + 元信息），搜索走纯文本 name（组名 / symbol）
        const name: string = (option as { name?: string } | undefined)?.name ?? '';
        return name.toLowerCase().includes(input.toLowerCase());
      }}
    />
  );
}