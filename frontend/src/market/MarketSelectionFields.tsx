import { useEffect, useMemo, useRef } from 'react';
import type { ReactNode } from 'react';
import { Alert, Button, Form, Select, Segmented, Spin } from 'antd';
import { useTranslation } from 'react-i18next';
import { useMarketCatalog } from './useMarketCatalog';
import {
  findAssetClass,
  getAssetClassChoices,
  getInstrumentClassOptions,
  getMarketReasonKey,
  getSelectionDisabledReason,
  getSoleReadyInstrumentClass,
  getSoleReadyVenue,
  getVenueOptions,
  isSelectionReady,
} from './selection';
import type { AssetClassChoice } from './selection';
import type {
  AssetClass,
  InstrumentClass,
  MarketCatalog,
  MarketFeature,
  MarketOption,
  MarketSelection,
} from './types';
import './MarketSelectionFields.css';

type FieldNames = Partial<Record<keyof MarketSelection, string>>;

export interface MarketSelectionFieldsProps {
  feature: MarketFeature;
  fieldNames?: FieldNames;
  /** 资产类别已由外层（页面级）决定时传入：固定该值并隐藏资产类别字段。 */
  fixedAssetClass?: AssetClass;
  assetClassVariant?: 'select' | 'cards';
  showInstrumentClass?: 'auto' | boolean;
  /** 字段排布：stack = 逐行占满（默认）；row = 挤成一行，给 inline 表单用。 */
  layout?: 'stack' | 'row';
  disabled?: boolean;
  /** 关掉目录到达后的资产类别兜底（Worker unresolved 迁移要求用户显式重选）。 */
  autoFill?: boolean;
  onSelectionChange?: (
    selection: Partial<MarketSelection>,
    reason: 'user' | 'catalog',
  ) => void;
  children?: (ctx: { selection: Partial<MarketSelection>; catalog: MarketCatalog }) => ReactNode;
}

function AssetClassCards({
  value,
  onChange,
  choices,
  disabled,
  labelFor,
  reasonFor,
}: {
  value?: AssetClass;
  onChange?: (value: AssetClass) => void;
  choices: AssetClassChoice[];
  disabled?: boolean;
  labelFor: (choice: AssetClassChoice) => string;
  reasonFor: (choice: AssetClassChoice) => string;
}) {
  return (
    <div className="qc-market-cards" role="radiogroup">
      {choices.map((choice) => {
        const selected = value === choice.key;
        const blocked = disabled || choice.disabled;
        return (
          <button
            key={choice.key}
            type="button"
            role="radio"
            aria-checked={selected}
            aria-disabled={blocked}
            disabled={blocked}
            className={`qc-market-card${selected ? ' is-selected' : ''}${blocked ? ' is-disabled' : ''}`}
            onClick={() => onChange?.(choice.key)}
          >
            <span className="qc-market-card-name">{labelFor(choice)}</span>
            <span className="qc-market-card-meta">
              {choice.disabled ? reasonFor(choice) : choice.venues.map((venue) => venue.label).join(' · ')}
            </span>
          </button>
        );
      })}
    </div>
  );
}

export default function MarketSelectionFields({
  feature,
  fieldNames,
  fixedAssetClass,
  assetClassVariant = 'select',
  showInstrumentClass = 'auto',
  layout = 'stack',
  disabled,
  autoFill = true,
  onSelectionChange,
  children,
}: MarketSelectionFieldsProps) {
  const { t } = useTranslation();
  const { catalog, loading, error, reload } = useMarketCatalog();
  const form = Form.useFormInstance();

  const assetField = fieldNames?.assetClass ?? 'asset_class';
  const venueField = fieldNames?.venue ?? 'venue';
  const classField = fieldNames?.instrumentClass ?? 'instrument_class';

  const watchedAssetClass = Form.useWatch(assetField, form) as AssetClass | undefined;
  // 固定资产类别时不依赖 Form.Item 注册的字段值：直接以 prop 为准
  const assetClass = fixedAssetClass ?? watchedAssetClass;
  const venue = Form.useWatch(venueField, form) as string | undefined;
  const instrumentClass = Form.useWatch(classField, form) as InstrumentClass | undefined;

  const selection = useMemo<Partial<MarketSelection>>(
    () => ({ assetClass, venue, instrumentClass }),
    [assetClass, venue, instrumentClass],
  );

  const labelFor = useMemo(
    () => ({
      asset: (key: AssetClass, fallback?: string) => t(`market_asset_${key}`, { defaultValue: fallback ?? key }),
      instrumentClass: (key: InstrumentClass, fallback?: string) =>
        t(`market_class_${key}`, { defaultValue: fallback ?? key }),
      reason: (code?: string) => t(getMarketReasonKey(code)),
    }),
    [t],
  );

  // 只在值实际变化时回调，避免 catalog effect 与用户操作重复触发。
  const lastEmitted = useRef('');
  const emit = (next: Partial<MarketSelection>, reason: 'user' | 'catalog') => {
    const key = `${next.assetClass ?? ''}|${next.venue ?? ''}|${next.instrumentClass ?? ''}`;
    if (key === lastEmitted.current) return;
    lastEmitted.current = key;
    onSelectionChange?.(next, reason);
  };

  // 目录到手后补齐缺省值：只填空，不覆盖已加载草稿；disabled 的当前值原样保留。
  useEffect(() => {
    if (!catalog || !autoFill) return;
    const choices = getAssetClassChoices(catalog, feature);
    const currentAsset = form.getFieldValue(assetField) as AssetClass | undefined;
    const currentVenue = form.getFieldValue(venueField) as string | undefined;
    const currentClass = form.getFieldValue(classField) as InstrumentClass | undefined;

    const assetChoices = catalog.asset_classes;
    const targetAsset = fixedAssetClass ?? currentAsset;
    const assetExists = assetChoices.some((item) => item.key === targetAsset);
    let nextAsset = assetExists ? targetAsset : undefined;
    // 固定类别覆盖了草稿里别的类别时，其 venue / class 也一并失效
    const switched = fixedAssetClass !== undefined && currentAsset !== fixedAssetClass;
    let nextVenue = switched ? undefined : currentVenue;
    let nextClass = switched ? undefined : currentClass;

    if (!nextAsset) {
      // 固定类别不在目录里：清空草稿但不回落到别的类别
      if (fixedAssetClass) {
        if (currentAsset !== undefined || currentVenue !== undefined || currentClass !== undefined) {
          form.setFieldsValue({ [assetField]: undefined, [venueField]: undefined, [classField]: undefined });
          emit({}, 'catalog');
        }
        return;
      }
      const fallback = choices.find((choice) => !choice.disabled);
      if (!fallback) {
        if (currentAsset !== undefined || currentVenue !== undefined || currentClass !== undefined) {
          form.setFieldsValue({ [assetField]: undefined, [venueField]: undefined, [classField]: undefined });
          emit({}, 'catalog');
        }
        return;
      }
      nextAsset = fallback.key;
      nextVenue = undefined;
      nextClass = undefined;
    } else {
      const assetChoice = choices.find((choice) => choice.key === nextAsset);
      const asset = findAssetClass(catalog, nextAsset);
      if (!asset) return;
      if (!nextVenue || !asset.venues.some((item) => item.key === nextVenue)) {
        nextVenue = undefined;
        nextClass = undefined;
      }
      if (nextVenue) {
        if (!asset.instrument_classes.some((item) => item.key === nextClass)) nextClass = undefined;
      } else {
        nextClass = undefined;
      }
      // 该资产类别整体不可用时不做任何自动填充，保留用户/历史选择。
      if (assetChoice?.disabled) {
        return;
      }
    }

    if (nextAsset && nextVenue === undefined) {
      nextVenue = getSoleReadyVenue(catalog, feature, nextAsset);
      if (nextVenue) nextClass = undefined;
    }
    if (nextAsset && nextVenue && nextClass === undefined) {
      nextClass = getSoleReadyInstrumentClass(catalog, feature, nextAsset, nextVenue);
    }

    if (
      nextAsset !== currentAsset ||
      nextVenue !== currentVenue ||
      nextClass !== currentClass
    ) {
      form.setFieldsValue({
        [assetField]: nextAsset,
        [venueField]: nextVenue,
        [classField]: nextClass,
      });
      emit({ assetClass: nextAsset, venue: nextVenue, instrumentClass: nextClass }, 'catalog');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [catalog, feature, assetField, venueField, classField, autoFill, assetClass, fixedAssetClass]);

  const handleAssetClassChange = (next: AssetClass) => {
    if (!catalog) return;
    const nextVenue = getSoleReadyVenue(catalog, feature, next);
    const nextClass = nextVenue ? getSoleReadyInstrumentClass(catalog, feature, next, nextVenue) : undefined;
    form.setFieldsValue({
      [assetField]: next,
      [venueField]: nextVenue,
      [classField]: nextClass,
    });
    lastEmitted.current = `${next}|${nextVenue ?? ''}|${nextClass ?? ''}`;
    onSelectionChange?.({ assetClass: next, venue: nextVenue, instrumentClass: nextClass }, 'user');
  };

  const handleVenueChange = (nextVenue: string | undefined) => {
    if (!catalog || !assetClass) return;
    const nextClass = nextVenue
      ? getSoleReadyInstrumentClass(catalog, feature, assetClass, nextVenue)
      : undefined;
    form.setFieldsValue({ [venueField]: nextVenue, [classField]: nextClass });
    lastEmitted.current = `${assetClass}|${nextVenue ?? ''}|${nextClass ?? ''}`;
    onSelectionChange?.({ assetClass, venue: nextVenue, instrumentClass: nextClass }, 'user');
  };

  const handleClassChange = (nextClass: InstrumentClass | undefined) => {
    form.setFieldsValue({ [classField]: nextClass });
    lastEmitted.current = `${assetClass ?? ''}|${venue ?? ''}|${nextClass ?? ''}`;
    onSelectionChange?.({ assetClass, venue, instrumentClass: nextClass }, 'user');
  };

  const choices = useMemo(
    () => (catalog ? getAssetClassChoices(catalog, feature) : []),
    [catalog, feature],
  );
  const assetChoice = choices.find((choice) => choice.key === assetClass);

  // 交易所列出目录中的全部 venue：ready 可选，disabled 置灰并带 reason 文案
  // （不再按部署配置预先过滤，后端能力矩阵放行后自动出现）。
  const venueOptions: MarketOption[] = useMemo(
    () => (catalog ? getVenueOptions(catalog, feature, assetClass) : []),
    [catalog, feature, assetClass],
  );

  const readyClasses = useMemo(
    () =>
      catalog
        ? getInstrumentClassOptions(catalog, feature, assetClass, venue).filter((item) => !item.disabled)
        : [],
    [catalog, feature, assetClass, venue],
  );
  const classLabel =
    readyClasses.find((item) => item.key === instrumentClass)?.label ??
    findAssetClass(catalog ?? undefined, assetClass)?.instrument_classes.find((item) => item.key === instrumentClass)
      ?.label ??
    instrumentClass ??
    '';

  const currentClassReady = readyClasses.some((item) => item.key === instrumentClass);
  // 唯一 ready class 时隐藏；但当前值失效时必须露出字段让用户改选。
  const classVisible =
    showInstrumentClass === true ||
    (showInstrumentClass === 'auto' ? readyClasses.length !== 1 || (Boolean(instrumentClass) && !currentClassReady) : false);

  const selectionReady = catalog ? isSelectionReady(catalog, feature, selection) : false;
  const selectionReason = catalog ? getSelectionDisabledReason(catalog, feature, selection) : undefined;
  const groupError =
    catalog && assetClass && venue && instrumentClass && !selectionReady
      ? labelFor.reason(selectionReason)
      : catalog && assetChoice?.disabled
        ? labelFor.reason(assetChoice.reason)
        : undefined;

  const fieldsDisabled = Boolean(disabled) || !catalog;

  const classOptions: MarketOption[] = useMemo(() => {
    if (!instrumentClass || readyClasses.some((item) => item.key === instrumentClass)) return readyClasses;
    return [
      ...readyClasses,
      { key: instrumentClass, label: classLabel, disabled: true, reason: 'market_not_ready' },
    ];
  }, [readyClasses, instrumentClass, classLabel]);

  const loadingNode = loading ? (
    <div className="qc-market-loading">
      <Spin size="small" /> <span>{t('market_loading')}</span>
    </div>
  ) : null;

  if (!catalog) {
    return (
      <div className="qc-market-fields">
        {error && (
          <Alert
            type="error"
            showIcon
            message={t('market_load_failed')}
            description={error}
            action={
              <Button size="small" onClick={reload}>
                {t('market_retry')}
              </Button>
            }
          />
        )}
        {loadingNode}
      </div>
    );
  }

  return (
    <div className={`qc-market-fields${layout === 'row' ? ' is-row' : ''}`}>
      {!fixedAssetClass && (
        <Form.Item
          name={assetField}
          label={t('market_asset_class')}
          required
          rules={[{ required: true, message: t('market_asset_class_required') }]}
        >
          {assetClassVariant === 'cards' ? (
            <AssetClassCards
              choices={choices}
              disabled={disabled}
              labelFor={(choice) => labelFor.asset(choice.key, choice.label)}
              reasonFor={(choice) => labelFor.reason(choice.reason)}
              onChange={handleAssetClassChange}
            />
          ) : (
            <Select
              placeholder={t('market_asset_class_placeholder')}
              disabled={disabled}
              options={choices.map((choice) => ({
                value: choice.key,
                label: labelFor.asset(choice.key, choice.label),
                disabled: choice.disabled,
                title: choice.disabled ? labelFor.reason(choice.reason) : undefined,
              }))}
              onChange={handleAssetClassChange}
            />
          )}
        </Form.Item>
      )}

      <Form.Item
        name={venueField}
        label={t('market_venue')}
        required
        rules={[{ required: true, message: t('market_venue_required') }]}
      >
        <Select
          placeholder={t('market_venue_placeholder')}
          disabled={fieldsDisabled || Boolean(assetChoice?.disabled)}
          options={venueOptions.map((option) => ({
            value: option.key,
            // disabled 项置灰，选项文本与 title 都显示翻译后的原因，不暴露机器码
            label: option.disabled ? `${option.label} · ${labelFor.reason(option.reason)}` : option.label,
            disabled: option.disabled,
            title: option.disabled ? labelFor.reason(option.reason) : undefined,
          }))}
          onChange={handleVenueChange}
          allowClear
        />
      </Form.Item>

      {classVisible && (
        <Form.Item
          name={classField}
          label={t('market_instrument_class')}
          required
          rules={[{ required: true, message: t('market_instrument_class_required') }]}
        >
          {assetClassVariant === 'cards' ? (
            <Segmented
              disabled={fieldsDisabled || !assetClass || !venue}
              options={classOptions.map((option) => ({
                value: option.key,
                label: option.label,
                disabled: option.disabled,
              }))}
              onChange={(value) => handleClassChange(value as InstrumentClass)}
            />
          ) : (
            <Select
              placeholder={t('market_instrument_class_placeholder')}
              disabled={fieldsDisabled || !assetClass || !venue}
              options={classOptions.map((option) => ({
                value: option.key,
                label: option.label,
                disabled: option.disabled,
                title: option.disabled ? labelFor.reason(option.reason) : undefined,
              }))}
              onChange={handleClassChange}
              allowClear
            />
          )}
        </Form.Item>
      )}

      {groupError && (
        <div className="qc-market-error" role="alert">
          {groupError}
        </div>
      )}
      {loadingNode}
      {children?.({ selection, catalog })}
    </div>
  );
}
