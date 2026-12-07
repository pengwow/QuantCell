"""历史统一身份数据迁移：只处理配置/结果/账务，不碰采集 raw symbol。

默认 dry-run。venue 必须来自 worker 配置、回测配置或调用方显式声明；
无法确定时抛出 ``MigrationResolutionError`` 并给出记录定位，禁止猜测 BINANCE。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from instrument_ids import (
    InstrumentId,
    crypto_instrument_id,
    to_raw_symbol,
)
from vocab import normalize_symbol


class MigrationResolutionError(ValueError):
    """历史记录无法无歧义映射到 instrument_id。"""


@dataclass
class MigrationReport:
    scanned: int = 0
    changed: int = 0
    unchanged: int = 0
    unresolved: list[str] = field(default_factory=list)
    samples: list[dict[str, str]] = field(default_factory=list)

    def add_change(self, location: str, old: str, new: str) -> None:
        self.changed += 1
        if len(self.samples) < 20:
            self.samples.append({"location": location, "old": old, "new": new})

    def as_dict(self) -> dict[str, Any]:
        return {
            "scanned": self.scanned,
            "changed": self.changed,
            "unchanged": self.unchanged,
            "unresolved": self.unresolved,
            "samples": self.samples,
        }


def _strip_legacy_derivative_suffix(text: str) -> tuple[str, bool]:
    """剥离旧衍生品标签后缀；只认明确后缀，避免误删 BRK-B 的连字符。"""
    upper = text.upper()
    for suffix in (":SWAP", "-SWAP", "-PERP"):
        if upper.endswith(suffix):
            return text[: -len(suffix)], True
    return text, False


def resolve_legacy_symbol(
    value: str,
    *,
    venue: str | None,
    instrument_class: str = "spot",
    location: str,
    overrides: dict[str, str] | None = None,
) -> str:
    """把旧 raw/BASE/QUOTE 值映射为完整 ID；已是合法 ID 时原样返回。"""
    text = str(value or "").strip()
    if not text:
        raise MigrationResolutionError(f"{location}: 空标的")
    try:
        return str(InstrumentId(text))
    except ValueError:
        pass
    if overrides and text in overrides:
        return str(InstrumentId(overrides[text]))
    if not venue:
        raise MigrationResolutionError(
            f"{location}: 无法从历史记录确定 {text!r} 的 venue；请提供 --default-venue 或显式映射"
        )
    if instrument_class not in {"spot", "swap"}:
        raise MigrationResolutionError(
            f"{location}: {text!r} 的类别 {instrument_class!r} 尚无历史映射，请提供显式 instrument_id"
        )
    # 旧衍生品标签的 :SWAP / -SWAP / -PERP 是市场后缀，不属于 raw code。
    text, is_derivative = _strip_legacy_derivative_suffix(text)
    if is_derivative and instrument_class == "spot":
        instrument_class = "swap"
    # 旧值可能是 BTC/USDT、BTC-USDT；先转 raw，再补 venue。
    raw = normalize_symbol(text)
    return str(crypto_instrument_id(raw, venue, instrument_class))  # type: ignore[arg-type]


def _resolve_record_venue(record: dict[str, Any], *, default_venue: str | None, location: str) -> str | None:
    """venue 只能来自记录；调用方缺省值仅在记录完全没有来源时生效。

    显式 default_venue 表示“补充缺失信息”，不能把 okx 记录改写成 binance。
    """
    sources = {
        str(record[key]).strip().upper()
        for key in ("exchange", "data_venue", "venue")
        if record.get(key) not in (None, "")
        # 回测的 venue=SIM 是模拟执行场所，不是行情/合约来源。
        and str(record[key]).strip().upper() != "SIM"
    }
    if len(sources) > 1:
        raise MigrationResolutionError(f"{location}: exchange/data_venue 指向不同 venue {sorted(sources)}，拒绝猜测")
    recorded = next(iter(sources), None)
    explicit_default = str(default_venue).strip().upper() if default_venue else None
    if recorded and explicit_default and recorded != explicit_default:
        raise MigrationResolutionError(
            f"{location}: 记录 venue={recorded} 与显式 default_venue={explicit_default} 冲突；"
            "请修正参数或提供逐项 overrides，拒绝覆盖记录来源"
        )
    return recorded or explicit_default


def _venue_from_ids(instrument_ids: Any) -> str | None:
    """从已完整的 ID 推导 venue；没有 ID 或 ID 不合法时返回 None。"""
    if not isinstance(instrument_ids, (list, tuple)):
        return None
    venues = set()
    for value in instrument_ids:
        try:
            venues.add(InstrumentId(str(value)).venue)
        except ValueError:
            return None
    return next(iter(venues)) if len(venues) == 1 else None


def _stamp_market_fields(
    result: dict[str, Any],
    instrument_ids: list[str],
    *,
    venue: str | None,
    location: str,
) -> None:
    """把旧 trading_mode/market 归一为新契约字段；不猜缺失的 venue。

    旧 `trading_mode=futures` 是加密永续（swap），不是新资产类别 futures；
    资产类别优先由记录里的 asset_class/venue 推导，只有两者都缺时才看旧字段。
    """
    from backtest.markets import MarketSelectionError, infer_asset_class, resolve_selection

    explicit_asset = str(result.get("asset_class") or "").strip().lower()
    legacy_mode = str(result.get("trading_mode") or "").strip().lower()
    legacy_market = str(result.get("market") or "").strip().lower()
    asset_class = explicit_asset
    if not asset_class and venue:
        try:
            asset_class = infer_asset_class(venue)
        except MarketSelectionError:
            asset_class = ""
    if not asset_class:
        if legacy_mode in {"equity", "stock"} or legacy_market == "cn_a":
            asset_class = "stock"
        elif legacy_mode:
            # 旧 futures 只存在于加密链路；真正期货任务没有可运行的数据。
            asset_class = "crypto"
    if asset_class not in {"crypto", "stock", "futures"} or not venue:
        return

    if asset_class == "futures":
        selection_fields = {
            "asset_class": "futures",
            "venue": venue,
            "instrument_class": str(result.get("instrument_class") or "futures"),
            "base_currency": "CNY",
        }
    elif instrument_ids:
        try:
            selection = resolve_selection(asset_class, venue, instrument_ids)
        except (MarketSelectionError, ValueError) as exc:
            raise MigrationResolutionError(f"{location}: {exc}") from exc
        selection_fields = {
            "asset_class": selection.asset_class,
            "venue": selection.venue,
            "instrument_class": selection.instrument_class,
            "base_currency": selection.currency,
        }
        if selection.settle:
            selection_fields["settle"] = selection.settle
    else:
        # pool 任务暂无成分：只写能从记录确定的部分，不虚构成分或类别。
        explicit_class = str(result.get("instrument_class") or "").strip().lower()
        if not explicit_class:
            if asset_class == "stock":
                explicit_class = "equity"
            elif legacy_mode == "futures":
                explicit_class = "swap"
            else:
                explicit_class = "spot"
        selection_fields = {
            "asset_class": asset_class,
            "venue": venue,
            "instrument_class": explicit_class,
            "base_currency": "CNY" if asset_class == "stock" else "USDT",
        }

    result.update(selection_fields)
    for key in ("trading_mode", "market"):
        result.pop(key, None)


def _migrate_params_mapping(
    legacy: Any,
    current: Any,
    *,
    location: str,
    convert: Callable[[str, str], str],
) -> dict[str, Any]:
    """合并旧 by-symbol 与已有 by-instrument 参数，绝不按 JSON 顺序覆盖。

    旧容器内两个 key 归一为同一 ID 时无法判断本意，直接中止；新旧容器对同一
    ID 给出不同值时也中止。只有值完全相同才视为重复执行并保留一份。
    """
    if legacy is not None and not isinstance(legacy, dict):
        raise MigrationResolutionError(f"{location}: 预期 dict，实际为 {type(legacy).__name__}")
    if current is not None and not isinstance(current, dict):
        raise MigrationResolutionError(f"{location}: 已有的新参数容器不是 dict")
    merged = dict(current or {})
    seen_legacy: set[str] = set()
    for key, value in (legacy or {}).items():
        instrument_id = convert(str(key), f"{location}[{key}]")
        if instrument_id in seen_legacy:
            raise MigrationResolutionError(f"{location}[{key}]: 多个旧参数键归一为 {instrument_id}，拒绝覆盖")
        seen_legacy.add(instrument_id)
        if instrument_id in merged and merged[instrument_id] != value:
            raise MigrationResolutionError(f"{location}[{key}]: 旧参数与已迁移的 {instrument_id} 参数值冲突，拒绝覆盖")
        merged[instrument_id] = value
    return merged


def migrate_trading_config(
    config: dict[str, Any],
    *,
    location: str,
    default_venue: str | None = None,
    overrides: dict[str, str] | None = None,
    report: MigrationReport | None = None,
) -> dict[str, Any]:
    """迁移 Worker.trading_config；保留 exchange/market_type 等原始来源字段。"""
    result = json.loads(json.dumps(config, ensure_ascii=False))
    venue = _resolve_record_venue(result, default_venue=default_venue, location=location)
    market_type = str(result.get("market_type") or "spot")
    instrument_class = "swap" if market_type in {"future", "futures", "swap", "um", "cm"} else "spot"
    trading_mode = str(result.get("trading_mode") or "paper").lower()
    if trading_mode == "paper" and instrument_class == "spot":
        # paper 行情泵一直请求 Binance USDT-M fapi；旧表单默认 spot 并不代表
        # 真实现货交易。旧 raw 身份按永续迁移，才能与既有行情/账务行为一致。
        instrument_class = "swap"
    if "symbols_config" in result:
        old_section = result.get("symbols_config")
        if not isinstance(old_section, dict):
            raise MigrationResolutionError(f"{location}.symbols_config: 预期 dict")
        section = json.loads(json.dumps(old_section, ensure_ascii=False))
        if "symbols" in section:
            if not isinstance(section["symbols"], list):
                raise MigrationResolutionError(f"{location}.symbols_config.symbols: 预期 list")
            section["instrument_ids"] = [
                resolve_legacy_symbol(
                    item,
                    venue=venue,
                    instrument_class=instrument_class,
                    location=f"{location}.symbols_config.symbols[{index}]",
                    overrides=overrides,
                )
                for index, item in enumerate(section["symbols"])
            ]
            section.pop("symbols", None)
        if section.get("type") == "symbols":
            section["type"] = "instruments"
        current_section = result.get("instruments_config")
        if current_section is not None:
            if current_section != section:
                raise MigrationResolutionError(
                    f"{location}: symbols_config 与 instruments_config 并存且内容不一致，"
                    "拒绝选择其中一个；请显式核对后迁移"
                )
        else:
            result["instruments_config"] = section
        result.pop("symbols_config", None)
    for old_key, new_key in (
        ("params_by_symbol", "params_by_instrument"),
        ("strategy_params_by_symbol", "strategy_params_by_instrument"),
    ):
        if old_key not in result:
            continue
        result[new_key] = _migrate_params_mapping(
            result.get(old_key),
            result.get(new_key),
            location=f"{location}.{old_key}",
            convert=lambda key, field_location: resolve_legacy_symbol(
                key,
                venue=venue,
                instrument_class=instrument_class,
                location=field_location,
                overrides=overrides,
            ),
        )
        result.pop(old_key, None)
    return result


def migrate_backtest_config(
    config: dict[str, Any],
    *,
    location: str,
    default_venue: str | None = None,
    default_trading_mode: str | None = None,
    overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """迁移回测任务 JSON；pool 来源的空列表不凭空补标的。"""
    result = json.loads(json.dumps(config, ensure_ascii=False))
    # 回测 venue 默认 SIM 是模拟执行场所，不是行情/合约来源；不能用它补历史 ID。
    # 已有完整 ID 时，ID 本身的 venue 也是可信来源，优先于旧 trading_mode 猜测。
    venue = (
        _resolve_record_venue(result, default_venue=default_venue, location=location)
        or _venue_from_ids(result.get("instrument_ids"))
        or _venue_from_ids(result.get("symbols"))
    )
    trading_mode = str(result.get("trading_mode") or default_trading_mode or "spot")
    instrument_class = "swap" if trading_mode == "futures" else "spot"

    def convert(value: str, field: str) -> str:
        return resolve_legacy_symbol(
            value,
            venue=venue,
            instrument_class=instrument_class,
            location=f"{location}.{field}",
            overrides=overrides,
        )

    if "symbols" in result:
        converted_ids = [convert(item, f"symbols[{index}]") for index, item in enumerate(result.get("symbols") or [])]
        if "instrument_ids" in result:
            existing_ids = [str(InstrumentId(str(item))) for item in (result.get("instrument_ids") or [])]
            if existing_ids != converted_ids:
                raise MigrationResolutionError(
                    f"{location}: symbols 归一化结果 {converted_ids} 与 instrument_ids "
                    f"{existing_ids} 不一致（含顺序），拒绝选择其一"
                )
        else:
            result["instrument_ids"] = converted_ids
        result.pop("symbols", None)
    if "strategy_params_by_symbol" in result:
        result["strategy_params_by_instrument"] = _migrate_params_mapping(
            result.get("strategy_params_by_symbol"),
            result.get("strategy_params_by_instrument"),
            location=f"{location}.strategy_params_by_symbol",
            convert=convert,
        )
        result.pop("strategy_params_by_symbol", None)
    specs = result.get("margin_specs") or result.get("margin_settings")
    if specs:
        for spec in specs:
            if "symbol" in spec:
                instrument_id = convert(spec["symbol"], "margin_specs.symbol")
                existing = spec.get("instrument_id")
                if existing not in (None, "") and str(existing) != instrument_id:
                    raise MigrationResolutionError(
                        f"{location}.margin_specs: symbol 指向 {instrument_id}，"
                        f"但已有 instrument_id={existing}，拒绝覆盖"
                    )
                spec["instrument_id"] = instrument_id
                spec.pop("symbol", None)
    final_ids = (
        [str(InstrumentId(item)) for item in result["instrument_ids"]] if result.get("instrument_ids") else []
    )
    _stamp_market_fields(result, final_ids, venue=venue, location=location)
    if final_ids:
        overrides_by_instrument = result.get("strategy_params_by_instrument")
        if isinstance(overrides_by_instrument, dict):
            unknown = {str(InstrumentId(key)) for key in overrides_by_instrument} - set(final_ids)
            if unknown:
                raise MigrationResolutionError(
                    f"{location}.strategy_params_by_instrument: {sorted(unknown)} 不在任务 "
                    "instrument_ids 中，否则参数覆盖永远不会生效"
                )
    return result


def migrate_backtest_result(
    result: dict[str, Any],
    *,
    instrument_ids: list[str],
    location: str,
) -> dict[str, Any]:
    """迁移已知结果结构，不递归修改 Klines/原始行情中的 symbol。

    当前结果按 ``BTCUSDT_1h`` 存在 ``results`` 下；通过任务配置中的有序 ID
    与结果项的 ``symbol`` 精确匹配，不能只按下标猜测多品种顺序。
    """
    migrated = json.loads(json.dumps(result, ensure_ascii=False))
    parsed_ids = [str(InstrumentId(item)) for item in instrument_ids]
    raw_to_ids: dict[str, list[str]] = {}
    for item in parsed_ids:
        raw_to_ids.setdefault(to_raw_symbol(item), []).append(item)

    def map_raw(raw: Any, field_location: str, derivative_hint: bool | None = None) -> str:
        text = str(raw or "")
        # 已迁移的完整 ID 保持幂等，不再按 raw 文件名规则截断。
        try:
            explicit_id = str(InstrumentId(text))
        except ValueError:
            explicit_id = None
        if explicit_id is not None:
            if explicit_id not in parsed_ids:
                raise MigrationResolutionError(
                    f"{location}.{field_location}: 完整 ID {explicit_id} 不在任务 "
                    f"instrument_ids {parsed_ids} 中，拒绝把其他任务的结果并入本任务"
                )
            if derivative_hint is not None:
                is_perp = explicit_id.split(".", 1)[0].upper().endswith("-PERP")
                if is_perp != derivative_hint:
                    raise MigrationResolutionError(
                        f"{location}.{field_location}: 旧 instrument 类别与完整 ID {explicit_id} 冲突"
                    )
            return explicit_id
        # 只有末尾符合 K 线周期格式的 `_1h/_15m` 才是文件名后缀；不能像旧实现
        # 一样在第一个下划线截断，否则 BTC_USDT 会被误切成 BTC。
        raw_text = re.sub(r"_\d+[mhdwM]$", "", text)
        raw_text, suffix_derivative = _strip_legacy_derivative_suffix(raw_text)
        if suffix_derivative:
            derivative_hint = True
        raw_code = normalize_symbol(raw_text)
        candidates = raw_to_ids.get(raw_code, [])
        if len(candidates) > 1 and derivative_hint is not None:
            # 旧值显式 spot/swap 类别可消歧；跨 venue 或多个同类候选仍不能猜。
            typed_candidates = [
                item for item in candidates if item.split(".", 1)[0].upper().endswith("-PERP") == derivative_hint
            ]
            if len(typed_candidates) == 1:
                return typed_candidates[0]
        if len(candidates) == 1:
            candidate = candidates[0]
            candidate_is_perp = candidate.split(".", 1)[0].upper().endswith("-PERP")
            if derivative_hint is not None and candidate_is_perp != derivative_hint:
                raise MigrationResolutionError(
                    f"{location}.{field_location}: 旧值 {text!r} 的 "
                    f"{'swap' if derivative_hint else 'spot'} 类别与唯一候选 {candidate} 冲突，"
                    "拒绝按错误合约类型迁移"
                )
            return candidate
        if not candidates:
            raise MigrationResolutionError(f"{location}.{field_location}: 找不到任务 instrument_ids 映射")
        raise MigrationResolutionError(
            f"{location}.{field_location}: raw {raw_code!r} 对应多个 instrument_ids {candidates}，"
            "仅凭旧结果键无法区分；请提供逐项显式映射或拆分任务后迁移"
        )

    def map_legacy_instrument(value: Any, field_location: str) -> str:
        """解析旧结构化 instrument，如 ``["spot", "BTC", "USDT"]``。"""
        if isinstance(value, str):
            return map_raw(value, field_location)
        if not isinstance(value, list) or len(value) < 3:
            raise MigrationResolutionError(f"{location}.{field_location}: 无法解析旧 instrument={value!r}")
        kind = str(value[0]).strip().lower()
        base = str(value[1]).strip()
        quote = str(value[2]).strip()
        if not base or not quote:
            raise MigrationResolutionError(f"{location}.{field_location}: instrument base/quote 为空")
        if kind in {"spot", "cash"}:
            derivative_hint = False
        elif kind in {"swap", "future", "futures", "perpetual"}:
            derivative_hint = True
        else:
            raise MigrationResolutionError(f"{location}.{field_location}: 未知 instrument 类别 {kind!r}，拒绝猜测")
        return map_raw(f"{base}{quote}", field_location, derivative_hint=derivative_hint)

    def row_instrument_id(row: dict[str, Any], path: str) -> str | None:
        """收集行内所有身份表达并要求一致；没有任何身份时返回 None。"""
        resolved: list[str] = []
        if row.get("symbol") not in (None, ""):
            resolved.append(map_raw(row["symbol"], f"{path}.symbol"))
        if row.get("instrument") not in (None, ""):
            resolved.append(map_legacy_instrument(row["instrument"], f"{path}.instrument"))
        if row.get("instrument_id") not in (None, ""):
            resolved.append(map_raw(row["instrument_id"], f"{path}.instrument_id"))
        if len(set(resolved)) > 1:
            raise MigrationResolutionError(f"{path}: 行内身份字段指向不同 instrument_ids {resolved}，拒绝覆盖")
        return resolved[0] if resolved else None

    def ensure_same_id(row: dict[str, Any], instrument_id: str, path: str) -> None:
        existing = row_instrument_id(row, path)
        if existing is not None and existing != instrument_id:
            raise MigrationResolutionError(f"{path}: 外层/键指向 {instrument_id}，但行内身份为 {existing}，拒绝覆盖")
        row["instrument_id"] = instrument_id
        row.pop("symbol", None)
        row.pop("instrument", None)

    def migrate_nested_rows(value: dict[str, Any], path: str, default_instrument_id: str | None = None) -> None:
        # 只迁移账户/成交结构；K 线和因子中的 raw symbol 不属于统一身份。
        # 单标的条目可让无身份行继承外层；组合视图 default=None，绝不替跨品种行猜测。
        for collection in ("trades", "fills_detail", "unclosed_fills", "positions", "liquidation_events"):
            rows = value.get(collection)
            if isinstance(rows, list):
                for index, row in enumerate(rows):
                    if not isinstance(row, dict):
                        continue
                    row_path = f"{path}.{collection}[{index}]"
                    instrument_id = row_instrument_id(row, row_path) or default_instrument_id
                    if instrument_id is None:
                        if row.get("symbol") is not None or row.get("instrument") is not None:
                            raise MigrationResolutionError(f"{row_path}: 旧身份无法解析且外层没有唯一 instrument_id")
                        # 组合视图中的汇总行可能本来就没有品种身份，保持原样。
                        continue
                    ensure_same_id(row, instrument_id, row_path)
        specs = value.get("margin_specs_effective")
        if isinstance(specs, list):
            for index, spec in enumerate(specs):
                if isinstance(spec, dict):
                    spec_path = f"{path}.margin_specs_effective[{index}]"
                    instrument_id = row_instrument_id(spec, spec_path) or default_instrument_id
                    if instrument_id is not None:
                        ensure_same_id(spec, instrument_id, spec_path)

    def result_key_instrument(key: Any, path: str) -> str | None:
        if not isinstance(key, str):
            return None
        # 带 timeframe 的键必须先剥离后缀；否则 `BTCUSDT.BINANCE_1h` 会被
        # InstrumentId 当成 venue=BINANCE_1H，产生看似合法的错误身份。
        # 只剥离已知周期，不能把 BTC_USDT 的 `_USDT` 当成 timeframe。
        prefix = re.sub(r"_\d+[mhdwM]$", "", key)
        try:
            explicit_id = str(InstrumentId(prefix))
        except ValueError:
            explicit_id = None
        if explicit_id is not None:
            if explicit_id not in parsed_ids:
                raise MigrationResolutionError(
                    f"{path}.key: 完整 ID {explicit_id} 不在任务 instrument_ids 中，拒绝并入"
                )
            return explicit_id
        raw_prefix, has_derivative_suffix = _strip_legacy_derivative_suffix(prefix)
        if normalize_symbol(raw_prefix) in raw_to_ids or has_derivative_suffix:
            return map_raw(
                prefix,
                f"{path}.key",
                derivative_hint=True if has_derivative_suffix else None,
            )
        return None

    def result_timeframe(value: Any, key: str) -> str:
        if isinstance(value, dict) and value.get("timeframe") not in (None, ""):
            return str(value["timeframe"])
        match = re.search(r"_(\d+[mhdwM])$", key)
        return match.group(1) if match else ""

    def replace_converted(
        container: dict[str, Any],
        old_key: str,
        new_key: str,
        converted: Any,
        path: str,
    ) -> None:
        if old_key != new_key and new_key in container and container[new_key] != converted:
            raise MigrationResolutionError(f"{path}.{old_key} 与 {new_key} 并存且内容不一致，拒绝覆盖")
        container.pop(old_key, None)
        container[new_key] = converted

    def migrate_metadata(container: dict[str, Any], path: str) -> None:
        for old, new in (
            ("successful_currencies", "successful_currencies"),
            ("failed_currencies", "failed_currencies"),
            ("skipped_symbols", "skipped_instrument_ids"),
        ):
            source_key = old if old in container else new if new != old and new in container else None
            if source_key is None:
                continue
            value = container[source_key]
            if isinstance(value, list):
                converted = [map_raw(item, f"{path}.{source_key}") for item in value]
            elif isinstance(value, dict):
                converted = {}
                for key, reason in value.items():
                    instrument_id = map_raw(key, f"{path}.{source_key}")
                    if instrument_id in converted and converted[instrument_id] != reason:
                        raise MigrationResolutionError(
                            f"{path}.{source_key}[{key}]: 多个旧键归一为 {instrument_id} 且原因不同，拒绝覆盖"
                        )
                    converted[instrument_id] = reason
                if old != new and old in container and new in container:
                    existing = container[new]
                    if not isinstance(existing, dict):
                        raise MigrationResolutionError(f"{path}.{new}: 预期 dict")
                    for key, reason in existing.items():
                        instrument_id = map_raw(key, f"{path}.{new}")
                        if instrument_id in converted and converted[instrument_id] != reason:
                            raise MigrationResolutionError(
                                f"{path}.{old}: 旧 skipped 原因与 {new}[{instrument_id}] 冲突"
                            )
                        converted.setdefault(instrument_id, reason)
                    # 新容器内容已合并进 converted，移除后统一写回。
                    container.pop(new, None)
            else:
                raise MigrationResolutionError(f"{path}.{source_key}: 预期 list/dict")
            replace_converted(container, source_key, new, converted, path)

        if "is_multi_symbol" in container:
            replace_converted(
                container,
                "is_multi_symbol",
                "is_multi_instrument",
                container["is_multi_symbol"],
                path,
            )

        def migrate_symbol_list(holder: dict[str, Any], field_path: str) -> None:
            if "symbols" not in holder and "instrument_ids" not in holder:
                return
            converted: list[str] | None = None
            if "symbols" in holder:
                raw_symbols = holder["symbols"]
                if not isinstance(raw_symbols, list):
                    raise MigrationResolutionError(f"{field_path}.symbols: 预期 list")
                converted = [map_raw(item, f"{field_path}.symbols") for item in raw_symbols]
            if holder.get("instrument_ids") is not None:
                existing = [
                    map_raw(item, f"{field_path}.instrument_ids[{index}]")
                    for index, item in enumerate(holder["instrument_ids"])
                ]
                if converted is not None and existing != converted:
                    raise MigrationResolutionError(
                        f"{field_path}: symbols 与 instrument_ids 不一致（含顺序），拒绝覆盖"
                    )
                converted = existing
            holder.pop("symbols", None)
            if converted is not None:
                holder["instrument_ids"] = converted

        migrate_symbol_list(container, path)
        meta = container.get("_meta")
        if isinstance(meta, dict):
            migrate_symbol_list(meta, f"{path}._meta")

    def normalize_container_entry(value: Any, instrument_id: str, path: str) -> Any:
        if not isinstance(value, dict):
            return value
        row_id = row_instrument_id(value, path)
        if row_id is not None and row_id != instrument_id:
            raise MigrationResolutionError(f"{path}: 容器键指向 {instrument_id}，条目身份为 {row_id}，拒绝覆盖")
        ensure_same_id(value, instrument_id, path)
        migrate_nested_rows(value, path, default_instrument_id=instrument_id)
        return value

    def migrate_results_body(body: dict[str, Any], path: str) -> None:
        """迁移一个结果体；兼容顶层结果和真实文件的 ``results`` 包装层。"""
        migrate_metadata(body, path)
        renamed: dict[str, Any] = {}
        legacy_containers = {"results_by_symbol", "per_symbol_results"}
        # 这些是账户/组合/元数据或结果容器，本身不属于某个品种；其余 dict
        # 一律视为品种结果条目，无法核对键身份时宁可中止也不凭行内字段改名。
        non_instrument_keys = {
            "account",
            "portfolio",
            "_meta",
            "metadata",
            "metrics",
            "summary",
            "statistics",
            "results",
            "results_by_instrument",
            "per_instrument_results",
            "skipped_instrument_ids",
        }
        for key, value in body.items():
            if key in legacy_containers:
                # 稍后与对应的新容器合并，避免把整个 raw map 当成单个结果条目。
                continue
            new_key = key
            if isinstance(value, dict):
                key_path = f"{path}[{key}]"
                key_id = result_key_instrument(key, key_path)
                row_id = row_instrument_id(value, key_path)
                if key_id is None and key not in non_instrument_keys:
                    raise MigrationResolutionError(
                        f"{key_path}: 无法从结果键解析任务中的 instrument_id，"
                        "且该键不是已知组合/元数据块；拒绝仅凭行内身份重命名"
                    )
                if key_id is not None and row_id is not None and key_id != row_id:
                    raise MigrationResolutionError(f"{path}[{key}]: 键指向 {key_id}，条目身份为 {row_id}，拒绝迁移")
                instrument_id = row_id or key_id
                if instrument_id is not None:
                    ensure_same_id(value, instrument_id, f"{path}[{key}]")
                    timeframe = result_timeframe(value, key)
                    new_key = f"{instrument_id}_{timeframe}".rstrip("_")
                # 单标的条目把外层 ID 作为无身份成交/持仓行的继承来源；
                # 组合级条目没有外层 ID，不能替其中跨品种行猜测。
                migrate_nested_rows(value, f"{path}[{key}]", default_instrument_id=instrument_id)
            if new_key in renamed:
                raise MigrationResolutionError(f"{path}[{key}]: 迁移后结果键 {new_key!r} 与另一项冲突，拒绝覆盖")
            renamed[new_key] = value

        for new in ("results_by_instrument", "per_instrument_results"):
            if new not in renamed:
                continue
            container = renamed[new]
            if not isinstance(container, dict):
                raise MigrationResolutionError(f"{path}.{new}: 预期 dict")
            for key, value in list(container.items()):
                instrument_id = str(InstrumentId(str(key)))
                if instrument_id not in parsed_ids:
                    raise MigrationResolutionError(f"{path}.{new}[{key}]: 完整 ID 不在任务 instrument_ids 中，拒绝并入")
                container[key] = normalize_container_entry(value, instrument_id, f"{path}.{new}[{key}]")

        for old, new in (
            ("results_by_symbol", "results_by_instrument"),
            ("per_symbol_results", "per_instrument_results"),
        ):
            if old not in body:
                continue
            container = body[old]
            if not isinstance(container, dict):
                raise MigrationResolutionError(f"{path}.{old}: 预期 dict")
            existing = renamed.get(new)
            if new in body and not isinstance(existing, dict):
                raise MigrationResolutionError(f"{path}.{new}: 预期 dict")
            merged: dict[str, Any] = dict(existing or {})
            seen_legacy: set[str] = set()
            for key, value in container.items():
                instrument_id = map_raw(key, f"{path}.{old}[{key}]")
                if instrument_id in seen_legacy:
                    raise MigrationResolutionError(f"{path}.{old}[{key}]: 多个旧键归一为 {instrument_id}，拒绝覆盖")
                seen_legacy.add(instrument_id)
                value = normalize_container_entry(value, instrument_id, f"{path}.{old}[{key}]")
                if instrument_id in merged and merged[instrument_id] != value:
                    raise MigrationResolutionError(
                        f"{path}.{old}[{key}]: 旧结果与已迁移的 {instrument_id} 不一致，拒绝覆盖"
                    )
                merged[instrument_id] = value
            renamed[new] = merged

        body.clear()
        body.update(renamed)

    migrate_results_body(migrated, location)
    nested_results = migrated.get("results")
    if isinstance(nested_results, dict):
        migrate_results_body(nested_results, f"{location}.results")
    return migrated


def migrate_backtest_task_file(
    task: dict[str, Any],
    *,
    location: str,
    default_venue: str | None,
    overrides: dict[str, str] | None,
) -> tuple[dict[str, Any], list[str]]:
    """迁移任务顶层 symbols 与嵌套 config/backtest_config。

    返回 ``(新任务, instrument_ids)``。pool 任务的空列表需要调用方从数据池
    解析后补全；此处保持空列表，不虚构成分。
    """
    migrated = json.loads(json.dumps(task, ensure_ascii=False))
    raw_sources = [
        (name, value)
        for name, value in (("config", migrated.get("config")), ("backtest_config", migrated.get("backtest_config")))
        if isinstance(value, dict)
    ]
    # 必须先汇总并继承顶层 venue/mode，再转换子配置；否则顶层 futures 不会
    # 作用于省略 mode 的 config，导致旧 raw 被错误迁成现货。
    venue_sources = [("task", migrated), *raw_sources]
    sources = list(raw_sources)
    source_venues = {
        str(value[key]).strip().upper()
        for _, value in venue_sources
        for key in ("exchange", "data_venue", "venue")
        if value.get(key) not in (None, "") and str(value[key]).strip().upper() != "SIM"
    }
    if len(source_venues) > 1:
        raise MigrationResolutionError(
            f"{location}: 顶层/config/backtest_config 的 venue 不一致 {sorted(source_venues)}，拒绝猜测"
        )
    recorded_venue = next(iter(source_venues), None)
    explicit_default = str(default_venue).strip().upper() if default_venue else None
    if recorded_venue and explicit_default and recorded_venue != explicit_default:
        raise MigrationResolutionError(
            f"{location}: 任务记录 venue={recorded_venue} 与显式 "
            f"default_venue={explicit_default} 冲突，拒绝覆盖记录来源"
        )
    venue = recorded_venue or explicit_default
    trading_modes = {
        str(value["trading_mode"])
        for _, value in [("task", migrated), *sources]
        if value.get("trading_mode") not in (None, "")
    }
    if len(trading_modes) > 1:
        raise MigrationResolutionError(
            f"{location}: 顶层/config/backtest_config 的 trading_mode 不一致 "
            f"{sorted(trading_modes)}，无法统一确定合约类别"
        )
    trading_mode = next(iter(trading_modes), "spot")
    for name, _ in raw_sources:
        migrated[name] = migrate_backtest_config(
            migrated[name],
            location=f"{location}.{name}",
            default_venue=venue,
            default_trading_mode=trading_mode,
            overrides=overrides,
        )
    sources = [(name, migrated[name]) for name, _ in raw_sources]
    instrument_ids = migrated.get("instrument_ids")
    if "symbols" in migrated:
        converted_top_ids = [
            resolve_legacy_symbol(
                item,
                venue=venue,
                instrument_class="swap" if trading_mode == "futures" else "spot",
                location=f"{location}.symbols[{index}]",
                overrides=overrides,
            )
            for index, item in enumerate(migrated.get("symbols") or [])
        ]
        if instrument_ids is not None:
            existing_top_ids = [str(InstrumentId(str(item))) for item in instrument_ids]
            if existing_top_ids != converted_top_ids:
                raise MigrationResolutionError(
                    f"{location}: 顶层 symbols 与 instrument_ids 不一致（含顺序），拒绝选择其一"
                )
        instrument_ids = converted_top_ids
        migrated.pop("symbols", None)

    normalized_top = [str(InstrumentId(str(item))) for item in instrument_ids] if instrument_ids is not None else None
    config_id_lists = [
        (name, [str(InstrumentId(str(item))) for item in value["instrument_ids"]])
        for name, value in sources
        if value.get("instrument_ids") is not None
    ]
    reference_ids = (
        normalized_top if normalized_top is not None else (config_id_lists[0][1] if config_id_lists else None)
    )
    if reference_ids is not None:
        for name, source_ids in config_id_lists:
            if source_ids != reference_ids:
                raise MigrationResolutionError(
                    f"{location}: 顶层/config instrument_ids 在 {name} 中不一致（含顺序），拒绝静默采用其中一份"
                )
    if normalized_top is None and config_id_lists:
        instrument_ids = config_id_lists[0][1]
    if instrument_ids is not None:
        final_ids = [str(InstrumentId(str(item))) for item in instrument_ids]
        stamped_venue = venue or _venue_from_ids(final_ids)
        if stamped_venue and stamped_venue != "SIM":
            wrong_venue = [item for item in final_ids if InstrumentId(item).venue != stamped_venue]
            if wrong_venue:
                raise MigrationResolutionError(
                    f"{location}: instrument_ids {wrong_venue} 的 venue 与任务记录 {stamped_venue} 不一致，拒绝静默保留"
                )
        _stamp_market_fields(migrated, final_ids, venue=stamped_venue, location=location)
        for name, value in sources:
            overrides_by_instrument = value.get("strategy_params_by_instrument")
            if isinstance(overrides_by_instrument, dict):
                unknown = {str(InstrumentId(key)) for key in overrides_by_instrument} - set(final_ids)
                if unknown:
                    raise MigrationResolutionError(
                        f"{location}.{name}.strategy_params_by_instrument: {sorted(unknown)} "
                        "不在任务 instrument_ids 中，拒绝静默忽略"
                    )
        migrated["instrument_ids"] = final_ids
    return migrated, [str(item) for item in (migrated.get("instrument_ids") or [])]


def load_overrides(path: str | None) -> dict[str, str]:
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("映射文件必须是 {旧值: instrument_id} JSON 对象")
    return {str(key): str(value) for key, value in data.items()}
