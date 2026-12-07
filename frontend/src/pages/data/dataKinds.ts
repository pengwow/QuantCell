import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

export interface DataKindOptionGroup {
  label: string;
  options: { value: string; label: string }[];
}

/**
 * 数据类型下拉的唯一事实源：「行情标的」批量采集 / 「数据采集」表单 /
 * 「历史行情浏览」检索三处共用，避免文案与分组各写一套。
 */
export function useDataKindOptions(): DataKindOptionGroup[] {
  const { t } = useTranslation();
  return useMemo(
    () => [
      {
        label: t('dm_group_kline'),
        options: [
          { value: 'kline', label: t('dm_opt_kline') },
          { value: 'markPriceKlines', label: t('dm_opt_mark') },
          { value: 'indexPriceKlines', label: t('dm_opt_index') },
          { value: 'premiumIndexKlines', label: t('dm_opt_premium') },
        ],
      },
      {
        label: t('dm_group_ticker'),
        options: [
          { value: 'aggTrades', label: t('dm_opt_aggtrades') },
          { value: 'trades', label: t('dm_opt_trades') },
          { value: 'bookDepth', label: t('dm_opt_bookdepth') },
          { value: 'bookTicker', label: t('dm_opt_bookticker') },
        ],
      },
      {
        label: t('dm_group_deriv'),
        options: [
          { value: 'fundingRate', label: t('dm_opt_funding') },
          { value: 'openInterest', label: t('dm_opt_oi') },
        ],
      },
    ],
    [t],
  );
}
