/**
 * RawSymbolSelect — 只返回 raw symbol 的标的下拉（数据采集 / 因子 / RL / 告警）。
 *
 * 覆盖：数据采集、因子对比、模型中心 RL、指标提醒。交易/研究身份链路一律用
 * InstrumentSelect（完整 InstrumentId），本组件不做 venue 推断、不产出完整 ID。
 *
 * 统一两件事：数据源（GET /data-pools/collection/symbols，按 query 模块级缓存）
 * 与选项形制（utils/symbolOptions：组色圆点 + 组名 + 「N 标的 · 自选组」）。
 * 多选选自选组当场展开成组内 raw symbol，调用方不需要各写一遍 pool_ 解析。
 */
import { useMemo } from 'react';
import type { ReactNode } from 'react';
import { Select, Spin } from 'antd';
import type { SelectProps } from 'antd';
import { useTranslation } from 'react-i18next';
import { QUANT_COLORS } from '@/utils/colors';
import { buildSymbolOptions, expandPoolSelection } from '@/utils/symbolOptions';
import { useSymbolSource } from '@/components/useSymbolSource';
import type { SymbolSource } from '@/components/useSymbolSource';

export type { SymbolSource };

export interface RawSymbolSelectProps extends Omit<SelectProps, 'options'> {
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
}

const toCompact = (symbol: string): string => symbol.replace(/[/_-]/g, '').toUpperCase();

export default function RawSymbolSelect({
  source,
  query = {},
  mode,
  allowPools,
  valueFormat = 'slash',
  onChange,
  showSearch = true,
  allowClear = true,
  placeholder,
  ...rest
}: RawSymbolSelectProps) {
  const { t } = useTranslation();
  const { loaded, loading } = useSymbolSource({ source, query });
  const withPools = allowPools ?? mode === 'multiple';

  const toOptionValue = (symbol: string): string =>
    valueFormat === 'compact' ? toCompact(symbol) : symbol;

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
  }, [loaded, withPools, valueFormat, t]);

  // 多选：pool_<id> 当场展开成组内 raw 成分，去重保序。
  const handleChange: SelectProps['onChange'] = (value, option) => {
    if (mode === 'multiple' && Array.isArray(value)) {
      const selected = value as string[];
      const expanded = expandPoolSelection(selected, loaded?.dataPools).filter(
        (item) => !item.startsWith('pool_'),
      );
      onChange?.(expanded as never, option);
      return;
    }
    onChange?.(value as never, option);
  };

  return (
    <Select
      {...rest}
      mode={mode}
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
