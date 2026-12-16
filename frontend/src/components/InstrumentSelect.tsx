/**
 * InstrumentSelect — 交易/研究身份选择器，只返回完整 InstrumentId。
 *
 * raw symbol 只存在于数据源边界；crypto 必须已有 venue + instrument_class，
 * stock 由六位代码推导 XSHG/XSHE，CFFEX IF 从含历史合约的期货目录加载。
 * 自选组展开后同样按当前市场映射，绝不根据 raw 猜 venue。
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import { message, Select, Spin } from 'antd';
import type { SelectProps } from 'antd';
import { useTranslation } from 'react-i18next';
import type { AssetClass, InstrumentClass } from '@/market/types';
import {
  buildInstrumentIdForMarket,
  InstrumentIdError,
  isInstrumentId,
} from '@/utils/instrumentId';
import { buildSymbolOptions, expandPoolSelection } from '@/utils/symbolOptions';
import type { QcSymbolOption } from '@/utils/symbolOptions';
import { useSymbolSource } from './useSymbolSource';
import type { SymbolSource } from './useSymbolSource';
import { loadCffexIfInstruments } from './cffexIfInstruments';

export interface InstrumentSelectProps extends Omit<SelectProps, 'options' | 'mode'> {
  assetClass: AssetClass;
  venue?: string;
  instrumentClass?: InstrumentClass;
  /** tags = 允许自由输入 raw symbol（美股 ticker 无目录清单时），输入经 mapRaw 构造完整 ID */
  mode?: 'multiple' | 'tags';
  /** 外部数据源（页面已取到标的列表时传，省一次请求） */
  source?: SymbolSource;
  /** getCollectionSymbols 查询参数；缺省 = 全部有效交易所标的 */
  query?: Record<string, string>;
  /** 多选默认列自选组；单选只列组内标的 */
  allowPools?: boolean;
}

export default function InstrumentSelect({
  assetClass,
  venue,
  instrumentClass,
  mode,
  source,
  query,
  allowPools,
  disabled,
  placeholder,
  onChange,
  showSearch = true,
  allowClear = true,
  ...rest
}: InstrumentSelectProps) {
  const { t } = useTranslation();
  const isCffexFutures = assetClass === 'futures' && venue === 'CFFEX' && instrumentClass === 'futures';
  const [futuresSource, setFuturesSource] = useState<SymbolSource | undefined>(undefined);
  const [futuresLoadError, setFuturesLoadError] = useState(false);

  useEffect(() => {
    if (!isCffexFutures || source) return undefined;
    let alive = true;
    loadCffexIfInstruments()
      .then((catalog) => {
        if (alive) {
          setFuturesSource({ directSymbols: catalog.directSymbols, dataPools: [] });
          setFuturesLoadError(false);
        }
      })
      .catch((error) => {
        console.error('[InstrumentSelect] load CFFEX IF catalog failed:', error);
        if (alive) {
          setFuturesSource({ directSymbols: [], dataPools: [] });
          setFuturesLoadError(true);
        }
      });
    return () => {
      alive = false;
    };
  }, [isCffexFutures, source]);

  const futuresLoading = isCffexFutures && !source && !futuresSource;
  const symbolSource = isCffexFutures && !source ? futuresSource : source;
  const { loaded, loading } = useSymbolSource({
    source: symbolSource,
    query,
    enabled: !isCffexFutures,
  });

  const canResolve =
    assetClass === 'stock' ||
    isCffexFutures ||
    // 期货目录（futures_instruments）给的是完整 ID；有 source 时不再要求 CFFEX IF 那一套三元组
    (assetClass === 'futures' && Boolean(symbolSource)) ||
    (assetClass === 'crypto' && Boolean(venue) && (instrumentClass === 'spot' || instrumentClass === 'swap'));

  const mapRaw = useCallback(
    (raw: string) => {
      // 目录/自选组里的期货合约已是 `rb2605.SHFE` 形状：保留原始大小写（郑商所 rb2605 不能变 RB2605）
      if (assetClass === 'futures' && isInstrumentId(raw)) return String(raw).trim();
      return buildInstrumentIdForMarket(raw, assetClass, venue, instrumentClass);
    },
    [assetClass, venue, instrumentClass],
  );

  const options = useMemo<QcSymbolOption[]>(() => {
    const dataPools = loaded?.dataPools ?? [];
    const withPools = allowPools ?? mode === 'multiple';
    const directSymbols = loaded?.directSymbols ?? [];
    const seen = new Set<string>();
    const directOptions: QcSymbolOption[] = [];
    const addDirect = (raw: string) => {
      try {
        const value = mapRaw(raw);
        if (seen.has(value)) return;
        seen.add(value);
        directOptions.push({ value, type: 'direct_symbol', name: value, label: value });
      } catch {
        // 单个脏 symbol 不拖垮整个下拉；缺失市场参数时下拉本就 disabled。
      }
    };

    if (withPools) {
      directSymbols.forEach(addDirect);
    } else {
      // 单选不列「自选组」本身，但组内标的仍要可选。
      for (const pool of dataPools) for (const symbol of pool.symbols ?? []) addDirect(symbol);
      directSymbols.forEach(addDirect);
    }

    if (!withPools) return directOptions;
    const poolOptions = buildSymbolOptions({
      dataPools,
      poolMeta: (count) => t('symbol_pool_meta', { count }),
    }).filter((option) => option.type === 'data_pool');
    return [...poolOptions, ...directOptions];
  }, [loaded, allowPools, mode, mapRaw, t]);

  const handleChange: SelectProps['onChange'] = (value, option) => {
    try {
      if (Array.isArray(value)) {
        const expanded = expandPoolSelection(value as string[], loaded?.dataPools, mapRaw)
          .filter((item) => !item.startsWith('pool_'))
          // tags 自由输入的是 raw symbol（非完整 ID），按当前市场三元组构造；已是完整 ID 的原样保留
          .map((item) => (isInstrumentId(item) ? item : mapRaw(item)));
        onChange?.(expanded as never, option);
        return;
      }
      const next = typeof value === 'string' ? mapRaw(value) : value;
      onChange?.(next as never, option);
    } catch (error) {
      if (error instanceof InstrumentIdError && error.code === 'VENUE_REQUIRED') {
        message.warning(t('instrument_venue_required'));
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
      mode={mode}
      showSearch={showSearch}
      allowClear={allowClear}
      disabled={disabled || !canResolve}
      placeholder={placeholder ?? (isCffexFutures ? t('cffex_if_instruments_placeholder') : undefined)}
      loading={loading || (isCffexFutures && futuresLoading)}
      options={options}
      onChange={handleChange}
      notFoundContent={
        loading || (isCffexFutures && futuresLoading)
          ? <Spin size="small" />
          : isCffexFutures && futuresLoadError
            ? t('cffex_if_catalog_load_failed')
            : rest.notFoundContent
      }
      filterOption={(input, option) => {
        if (!input) return true;
        const name: string = (option as { name?: string } | undefined)?.name ?? '';
        return name.toLowerCase().includes(input.toLowerCase());
      }}
    />
  );
}
