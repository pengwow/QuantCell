"""worker 统一标的身份：symbol → instrument_id。

- workers.trading_config 的 symbols_config.symbols 改为
  instruments_config.instrument_ids；strategy_params_by_symbol 同步改名。
- worker_trades/orders/positions/fill_evidence 的 symbol 列改为 instrument_id。
- venue 只从 worker 自身 exchange 或 QUANTCELL_MIGRATION_DEFAULT_VENUE 获取；
  无法确定时中止，不默认 BINANCE。
- 采集/K 线等 raw symbol 表不在本迁移范围内。

Revision ID: 53
Revises: 52
Create Date: 2026-12-05
"""

from __future__ import annotations

import json
import os
import re

import sqlalchemy as sa

from alembic import op

revision = "53"
down_revision = "52"
branch_labels = None
depends_on = None

_TABLES = ("worker_trades", "worker_orders", "worker_positions", "worker_fill_evidence")
_INDEXES = {
    "idx_worker_trades_symbol": "idx_worker_trades_instrument_id",
    "idx_worker_trades_worker_symbol": "idx_worker_trades_worker_instrument",
    "idx_worker_positions_symbol": "idx_worker_positions_instrument_id",
}


def _normalize_raw(value: str) -> str:
    return re.sub(r"[/\\\-_ ]", "", str(value or "").upper())


def _convert(value: str, venue: str, instrument_class: str, location: str) -> str:
    text = str(value or "").strip().upper()
    if not text:
        raise RuntimeError(f"{location}: 空 symbol，无法迁移")
    # 已迁移值具备 SYMBOL.VENUE 形态；最后一个点之前允许属于 symbol。
    if "." in text and all(text.rsplit(".", 1)):
        return text
    if not venue:
        raise RuntimeError(
            f"{location}: 无法确定 venue；请设置 QUANTCELL_MIGRATION_DEFAULT_VENUE "
            "为这批历史记录的真实交易所，或先逐项修复"
        )
    # 旧衍生品标签的 :SWAP / -SWAP / -PERP 不属于 raw code，先剥离，
    # 否则 BTCUSDT-PERP 会被 normalize 成 BTCUSDTPERP 再追加一次 -PERP。
    for derivative_suffix in (":SWAP", "-SWAP", "-PERP"):
        if text.endswith(derivative_suffix):
            text = text[: -len(derivative_suffix)]
            instrument_class = "swap"
            break
    suffix = "-PERP" if instrument_class == "swap" else ""
    return f"{_normalize_raw(text)}{suffix}.{venue.upper()}"


def _convert_params(
    legacy,
    current,
    *,
    venue: str,
    instrument_class: str,
    location: str,
) -> dict:
    """合并旧/新参数容器；归一后重复或同 ID 值冲突时中止，避免静默改策略参数。"""
    if legacy is not None and not isinstance(legacy, dict):
        raise RuntimeError(f"{location}: 预期 dict")
    if current is not None and not isinstance(current, dict):
        raise RuntimeError(f"{location}: 已有的新参数容器不是 dict")
    merged = dict(current or {})
    seen_legacy: set[str] = set()
    for key, value in (legacy or {}).items():
        instrument_id = _convert(key, venue, instrument_class, f"{location}[{key}]")
        if instrument_id in seen_legacy:
            raise RuntimeError(f"{location}[{key}]: 多个旧参数键归一为 {instrument_id}，拒绝覆盖")
        seen_legacy.add(instrument_id)
        if instrument_id in merged and merged[instrument_id] != value:
            raise RuntimeError(f"{location}[{key}]: 与已迁移的 {instrument_id} 参数值冲突，拒绝覆盖")
        merged[instrument_id] = value
    return merged


def _worker_sources(conn) -> dict[int, tuple[str, str, set[str]]]:
    rows = conn.execute(sa.text("SELECT id, trading_config FROM workers")).mappings().all()
    default_venue = os.getenv("QUANTCELL_MIGRATION_DEFAULT_VENUE", "").strip().upper()
    sources: dict[int, tuple[str, str, set[str]]] = {}
    for row in rows:
        try:
            config = json.loads(row["trading_config"] or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"workers[{row['id']}].trading_config 不是合法 JSON") from exc
        recorded_venues = {
            str(config[key]).upper()
            for key in ("exchange", "data_venue", "venue")
            if config.get(key) not in (None, "") and str(config[key]).upper() != "SIM"
        }
        if len(recorded_venues) > 1:
            raise RuntimeError(
                f"workers[{row['id']}].trading_config 的 exchange/data_venue 不一致: {sorted(recorded_venues)}"
            )
        configured_venue = next(iter(recorded_venues), None)
        if configured_venue and default_venue and configured_venue != default_venue:
            raise RuntimeError(
                f"workers[{row['id']}].trading_config venue={configured_venue!r} 与 "
                f"QUANTCELL_MIGRATION_DEFAULT_VENUE={default_venue!r} 冲突，拒绝覆盖记录来源"
            )
        venue = str(configured_venue or default_venue).upper()
        market_type = str(config.get("market_type") or "spot")
        instrument_class = "swap" if market_type in {"future", "futures", "swap", "um", "cm"} else "spot"
        trading_mode = str(config.get("trading_mode") or "paper").lower()
        if trading_mode == "paper" and instrument_class == "spot":
            # paper 行情固定走 USDT-M fapi，历史 spot 只是表单默认值；按永续迁移。
            instrument_class = "swap"
        known_ids: set[str] = set()
        section = config.get("instruments_config")
        if isinstance(section, dict) and isinstance(section.get("instrument_ids"), list):
            known_ids.update(str(item).upper() for item in section["instrument_ids"])
        if isinstance(config.get("instrument_ids"), list):
            known_ids.update(str(item).upper() for item in config["instrument_ids"])
        old_section = config.get("symbols_config")
        if isinstance(old_section, dict) and isinstance(old_section.get("symbols"), list):
            known_ids.update(
                _convert(item, venue, instrument_class, f"workers[{row['id']}].symbols_config")
                for item in old_section["symbols"]
            )
        sources[int(row["id"])] = (venue, instrument_class, known_ids)
    return sources


def _migrate_worker_json(conn, sources: dict[int, tuple[str, str, set[str]]]) -> None:
    rows = conn.execute(sa.text("SELECT id, trading_config, config FROM workers")).mappings().all()
    for row in rows:
        venue, instrument_class, _ = sources[int(row["id"])]
        trading = json.loads(row["trading_config"] or "{}")
        if "symbols_config" in trading:
            old_section = trading.get("symbols_config")
            if not isinstance(old_section, dict):
                raise RuntimeError(f"workers[{row['id']}].symbols_config: 预期 dict")
            section = json.loads(json.dumps(old_section, ensure_ascii=False))
            if "symbols" in section:
                symbols = section.pop("symbols")
                if not isinstance(symbols, list):
                    raise RuntimeError(f"workers[{row['id']}].symbols_config.symbols: 预期 list")
                section["instrument_ids"] = [
                    _convert(item, venue, instrument_class, f"workers[{row['id']}].symbols[{i}]")
                    for i, item in enumerate(symbols)
                ]
            if section.get("type") == "symbols":
                section["type"] = "instruments"
            current_section = trading.get("instruments_config")
            if current_section is not None:
                if current_section != section:
                    raise RuntimeError(
                        f"workers[{row['id']}]: symbols_config 与 instruments_config 并存且内容不一致，拒绝静默选择"
                    )
            else:
                trading["instruments_config"] = section
            trading.pop("symbols_config", None)
        if "params_by_symbol" in trading:
            trading["params_by_instrument"] = _convert_params(
                trading.get("params_by_symbol"),
                trading.get("params_by_instrument"),
                venue=venue,
                instrument_class=instrument_class,
                location=f"workers[{row['id']}].params_by_symbol",
            )
            trading.pop("params_by_symbol", None)
        config = json.loads(row["config"] or "{}")
        if "strategy_params_by_symbol" in config:
            config["strategy_params_by_instrument"] = _convert_params(
                config.get("strategy_params_by_symbol"),
                config.get("strategy_params_by_instrument"),
                venue=venue,
                instrument_class=instrument_class,
                location=f"workers[{row['id']}].strategy_params_by_symbol",
            )
            config.pop("strategy_params_by_symbol", None)
        conn.execute(
            sa.text("UPDATE workers SET trading_config=:trading, config=:config WHERE id=:id"),
            {
                "trading": json.dumps(trading, ensure_ascii=False),
                "config": json.dumps(config, ensure_ascii=False),
                "id": row["id"],
            },
        )


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if not inspector.has_table("workers"):
        return
    sources = _worker_sources(conn)
    _migrate_worker_json(conn, sources)

    existing_tables = set(sa.inspect(conn).get_table_names())
    for table in _TABLES:
        if table not in existing_tables:
            continue
        columns = {column["name"] for column in sa.inspect(conn).get_columns(table)}
        if "symbol" not in columns:
            continue
        rows = conn.execute(sa.text(f"SELECT id, worker_id, symbol FROM {table}")).mappings().all()
        for row in rows:
            worker_id = int(row["worker_id"])
            if worker_id not in sources:
                # 孤儿成交/持仓没有 worker 的 venue 与 market_type；默认 spot 可能
                # 把永续账务错标成现货。必须先恢复 worker 上下文或逐行显式映射。
                raise RuntimeError(
                    f"{table}[{row['id']}] 的 worker_id={worker_id} 不存在，无法确定 venue/"
                    "合约类别；拒绝按默认 spot 迁移。请修复 worker 关联或逐行显式映射后重试"
                )
            venue, instrument_class, known_ids = sources[worker_id]
            raw_symbol = str(row["symbol"] or "")
            explicit_suffix = next(
                (suffix for suffix in (":SWAP", "-SWAP", "-PERP") if raw_symbol.upper().endswith(suffix)),
                None,
            )
            if not known_ids and explicit_suffix is None and "." not in raw_symbol:
                raise RuntimeError(
                    f"{table}[{row['id']}] 的 worker {worker_id} 没有可核对的 instrument_ids/pool "
                    f"成分，且账务 symbol={raw_symbol!r} 无明确永续后缀；拒绝按当前 market_type "
                    "猜测 spot/perp。请展开 pool、恢复配置或逐行显式映射后重试"
                )
            instrument_id = _convert(raw_symbol, venue, instrument_class, f"{table}[{row['id']}]")
            if known_ids:
                # 当前配置只列仍在交易的标的，历史已下架品种不应因此被拒；只检查
                # 同一 raw 是否存在 spot/perp 类别或 venue 冲突。直接从最终 ID
                # 反解 raw，兼容输入本身已经是 BTCUSDT-PERP.BINANCE 的情况。
                converted_symbol = instrument_id.rsplit(".", 1)[0]
                raw_code = _normalize_raw(converted_symbol.removesuffix("-PERP"))
                same_raw_ids = [
                    item
                    for item in known_ids
                    if _normalize_raw(item.rsplit(".", 1)[0].removesuffix("-PERP")) == raw_code
                ]
                if same_raw_ids and instrument_id not in same_raw_ids:
                    raise RuntimeError(
                        f"{table}[{row['id']}] 的账务身份 {instrument_id} 与 worker {worker_id} "
                        f"同 raw 的已配置 IDs {sorted(same_raw_ids)} 冲突；可能切换过 spot/perp 或 "
                        "venue，拒绝按当前 market_type 改写历史账务，请逐行显式核对映射"
                    )
            conn.execute(
                sa.text(f"UPDATE {table} SET symbol=:instrument_id WHERE id=:id"),
                {"instrument_id": instrument_id, "id": row["id"]},
            )
        # SQLite 不支持 ALTER COLUMN TYPE；batch 模式会重建表并保留其余列。
        symbol_column = next(column for column in sa.inspect(conn).get_columns(table) if column["name"] == "symbol")
        with op.batch_alter_table(table) as batch_op:
            batch_op.alter_column(
                "symbol",
                new_column_name="instrument_id",
                existing_type=sa.String(50),
                type_=sa.String(120),
                existing_nullable=bool(symbol_column.get("nullable", False)),
            )

    for old_name, new_name in _INDEXES.items():
        table = "worker_trades" if old_name.startswith("idx_worker_trades") else "worker_positions"
        if table not in existing_tables:
            continue
        indexes = {index["name"] for index in sa.inspect(conn).get_indexes(table)}
        if new_name in indexes:
            continue
        columns = ["worker_id", "instrument_id"] if old_name == "idx_worker_trades_worker_symbol" else ["instrument_id"]
        if old_name in indexes:
            op.drop_index(old_name, table_name=table)
        # batch 改列可能已把旧索引重建为旧名字，也可能同步改名；两者都覆盖。
        op.create_index(new_name, table, columns)


def downgrade() -> None:
    # 反向迁移只适用于全部 ID 都是当前加密 canonical 的库；去掉 .VENUE/-PERP
    # 会丢失场所与类别，因此不提供可能静默损坏多市场数据的 downgrade。
    raise NotImplementedError("instrument_id 数据迁移不可逆；请恢复迁移前数据库备份")
