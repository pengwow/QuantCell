# 策略标的标识：从 symbol 到 instrument_id

> 本文记录 2026-12-05 的命名演进。当前最终规范是 **`instrument_id = SYMBOL.VENUE`**，完整数据流和“能改/不能改”矩阵见 [instrument-identity.md](./instrument-identity.md)。文中早期 `instrument=BASE/QUOTE` 方案已被取代，不要再用于新代码。

## 1. 为什么曾经同时有 symbol 和 instrument

早期 `StrategyContext.symbol` 保存交易所原始交易对（如 `BTCUSDT`）；后来 Rust 引擎接入时增加 `instrument`，保存 `BTC/USDT` 形式的引擎品种键。原适配器同时写两个字段，是原始行情身份与引擎规范键叠加的结果，不是股票/期货多市场能力的必要设计。

上一轮已删除 `ctx.symbol`、`ctx.spot_symbol` 和重复事件字段，并把 `StrategyConfig.symbol`、`RustStrategyAdapter(symbol=...)` 改为 `instrument`。但进一步分析确认：`BTC/USDT` 仍缺少 venue，且 `instrument` 与 axon 的结构化 `Instrument` 规格混淆，因此本轮继续迁移为 `instrument_id`。

## 2. 当前策略契约

```python
config = StrategyConfig(
    name="dual_ma",
    instrument_id="BTCUSDT.BINANCE",
)

ctx = StrategyContext(instrument_id="BTCUSDT.BINANCE")
assert self.config.instrument_id == ctx.instrument_id
```

- `ctx.instrument_id` / `self.config.instrument_id`：完整统一 ID。
- `ctx.spot_instrument_id`：现货腿 ID（如有）。
- `bar["symbol"]`：原始行情代码，不等于统一 ID；不要从它推断交易所、市场类别或期货到期日。
- `RustStrategyAdapter(instrument_id=...)`：构造参数只接受新契约。
- 旧 `symbol=`、`instrument=` 构造不保留别名；历史 JSON 由迁移器处理。

## 3. axon 宿主协议例外

`RustStrategyAdapter.symbol` 只读 property 是否存在，取决于 axon 版本：

- 旧 axon `wrap_strategy` 通过 `getattr(strategy, "symbol")` 读取策略标的，缺失会注册为 `UNKNOWN` 并导致不撮合。
- axon 统一 `instrument_id` 后，宿主读取 `instrument_id`，该只读 property 应删除。
- 过渡期若保留，它只是引擎协议适配，不是 Context/Config 的旧字段别名，也不接受 `symbol=` 构造参数。

## 4. 引擎合约规格不等于 instrument_id

`BacktestLoop` 和 Rust runner 中的 `Instrument::Spot/Swap`、`engine_instrument` 包含 base/quote、settle、contract_size 等撮合规格；`instrument_id` 是跨层身份。二者不能互相覆盖：

- 策略读取完整 `instrument_id`。
- 数据加载使用 `to_raw_symbol(instrument_id)` 得到 `BTCUSDT`。
- 当前加密引擎可用 `split_legacy_crypto_symbol` 和 `spot_instrument` / `swap_instrument` 构造规格键。
- 期货到期日、乘数、保证金等必须由 Instrument 元数据承载，不能靠解析策略字符串猜测。

## 5. 多市场格式

采用 Nautilus 风格 `Symbol.Venue`，按最后一个 `.` 分隔：

```text
BTCUSDT.BINANCE
BTCUSDT-PERP.BINANCE
600000.XSHG
AAPL.XNAS
IF2512.CFFEX
BRK.B.XNYS
```

加密 `-PERP` 是 canonical 身份后缀，不是交易所 raw symbol。股票/期货 ID 可解析、存储和展示，但在对应适配器、合约规格和交易规则接入前，不代表系统已经支持其回测或实盘。

## 6. 历史迁移

- worker 账务表由 Alembic 53 从所属 worker 的 exchange/market_type 补 venue。
- 回测任务/结果由 `scripts/migrate_instrument_ids.py` 显式迁移，默认 dry-run。
- 无法确定 venue 的独立回测必须提供 `--default-venue` 或逐项映射；不得默认 BINANCE。
- 采集表、原始 K 线、交易所回报和数据文件中的 raw `symbol` 不迁移、不覆盖。

## 7. 验证重点

- `StrategyContext`、`StrategyConfig`、`RustStrategyAdapter` 拒绝旧关键字。
- 多品种复用实例的 config/ctx/adapter 同源，BTC/ETH 不串号。
- spot/perp 即使 raw symbol 相同，参数、持仓、资金费和报告键也隔离。
- 回测 parity、期货 swap 结算、loader、paper/live 事件和 worker 账务迁移不回归。
- 静态扫描只允许交易所/采集 raw 字段、负向测试和明确注明的历史 serde alias 保留旧名。
