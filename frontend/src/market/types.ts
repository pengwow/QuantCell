export type AssetClass = 'crypto' | 'stock' | 'futures';
export type InstrumentClass = 'spot' | 'swap' | 'equity' | 'futures';
export type MarketFeature =
  | 'backtest'
  | 'worker'
  | 'research'
  | 'ensemble'
  | 'collection'
  | 'alert';
export type MarketStatus = 'ready' | 'disabled';

export interface VenueOption {
  key: string;
  label: string;
}

export interface InstrumentClassOption {
  key: InstrumentClass;
  label: string;
  currency: string;
  intervals: string[];
  supports_margin: boolean;
  settle?: string;
  requires_active_spec?: boolean;
  requires_daily_settlement?: boolean;
}

export interface AssetClassOption {
  key: AssetClass;
  label: string;
  venues: VenueOption[];
  instrument_classes: InstrumentClassOption[];
}

export interface MarketCapability {
  asset_class: AssetClass;
  venue: string;
  instrument_class: InstrumentClass;
  status: MarketStatus;
  disabled_reason?: string;
  intervals?: string[];
  capital_modes?: string[];
}

export interface FeatureCatalog {
  label: string;
  markets: MarketCapability[];
}

export interface MarketCatalog {
  version: number;
  asset_classes: AssetClassOption[];
  features: Record<MarketFeature, FeatureCatalog>;
}

export interface MarketSelection {
  assetClass: AssetClass;
  venue: string;
  instrumentClass: InstrumentClass;
}

export interface MarketOption {
  key: string;
  label: string;
  disabled: boolean;
  reason?: string;
}
