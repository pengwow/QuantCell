# K 线存储统一为 Parquet（2026-12-07）

## 结论

**K 线只有一种存储：本地 parquet。** SQLite 只保留目录 / 任务 / 数据集登记等元数据，
不再存行情行。数据管理与回测 / 质量 / 归档都从 parquet 读。

```
{data}/source/
  crypto/spot/klines/{interval}/{SYMBOL}.parquet          # 现有采集（Binance）
  crypto/future/klines/{interval}/{SYMBOL}.parquet        # 现有采集
  stock/{venue}/klines/1d/{code}.parquet                  # 本轮新增（A 股日线）
  futures/{venue}/klines/{interval}/{contract}.parquet    # 规划
```

## SQLite K 线表盘点（已全部退役）

| 表 | 退役前行数 | 历史写入方 | 历史读方 | 现状 |
|---|---|---|---|---|
| `cn_a_daily_klines` | 7 | `market/cn_a/akshare_provider.save_daily_bars` | stock 质量 / 归档 / A 股回测 | 已迁 `stock/XSHG/klines/1d/600519.parquet`，表已 DROP |
| `crypto_spot_klines` | 53,786 | `realtime/kline_persistence.py`（WS 完结 bar）+ `kline_factory._fetch_from_ccxt`（`/data/klines` 缓存未命中回写） | `GET /data/klines`（行情图表 / 回放页） | 25,819 个不重复时间点并入 parquet，其余为已有行；表已 DROP |
| `crypto_future_klines` | 0 | 同上（实际只写 spot 模型） | 同上 | 表已 DROP |
| `stock_klines` | 0 | 旧 `StockKlineFetcher` | 旧 fetcher | 表已 DROP |

注意：加密**采集**（数据管理 → 数据采集）从来只写 parquet（`exchange/binance/downloader.py`
→ `data/source/crypto/...`），DB 里那 5 万多行是「行情浏览缓存 / 实时 WS 持久化」的产物，
不是采集存储。缓存行存在 ms/us 混单位，迁移脚本按行量级归一为 ns，再以「已有 parquet
优先、DB 只补缺口」合并，不覆盖 parquet 中更完整的数据。

## A 股 parquet 约定

- 路径：`stock/{venue}/klines/1d/{code}.parquet`；`venue ∈ XSHG/XSHE`，`code` 为 6 位代码。
  与「数据管理」页展示的归档路径一致。
- 列：`timestamp`(UTC 纳秒 int64) + `open/high/low/close/volume/amount`(float64) + `source`。
  时间语义沿用 A 股回测：**交易日 00:00 CST 的 UTC 纳秒**（即前一天 16:00Z）。
- 写入：读旧文件 → concat → 按 timestamp 去重（新值覆盖）→ 排序 → `.tmp` + `os.replace`
  原子替换；同一标的用进程内锁串行化。同日重下不新增行，但会覆盖修正值。
- 不做 `_meta.json`：行数 / 日期从 parquet footer 现算（与加密 K 线池同口径），避免元数据
  与文件内容不一致。
- `MarketDataDataset` 仍保留：它不是行情行，只登记「已下载区间 / 来源 / 复权口径」，
  A 股回测预检依赖它；行情本身已从 parquet 读。

## 读路径（全部 parquet）

| 功能 | 入口 | 实现 |
|---|---|---|
| 行情图表 / 回放 | `GET /data/klines` | `kline_parquet_service`：crypto 走 `ParquetDataProvider`，stock 走 `parquet_store`；futures 返回「尚未接入」 |
| 指标提醒取 K 线 | `indicators/alerts.py` | ccxt 实时拉取（`live_klines`），不落盘 |
| 股票归档浏览 | `/data/archive/{symbols,data,meta}?asset_class=stock` | `stock_archive_service` → `parquet_store` |
| 股票水位 / 存储用量 | `/data/archive/watermark?asset_class=stock` | `parquet_store.get_storage()`（真实文件字节） |
| 股票质量 | `/data/quality/kline?market_type=stock` | `stock_quality_service` 读 parquet |
| 首页「行情数据源」 | `GET /system/metrics` | `kline_storage_stats` 扫 parquet footer（crypto spot/future + stock） |
| A 股回测 | `market/cn_a/data.py` | 读 parquet + `MarketDataDataset` 区间校验 |
| 回测数据完整性 | `backtest/data_integrity.py` | 只读 source parquet，DB 分支已删 |

## 迁移（一次性，已执行）

`python -m collector.scripts.migrate_legacy_klines_and_drop [--dry-run]`：

1. 逐表读遗留行，crypto 时间戳按行量级归一为 ns；
2. 已有 parquet 优先、DB 只补缺失时间点；`cn_a_daily_klines` 按 instrument 合并；
3. 回读校验每个 DB 时间点都已在 parquet，校验不过则中止、不删表；
4. 校验通过后 DROP 四张旧表。

旧 `migrate_cn_a_klines_to_parquet.py` 已删除（职责并入上面的脚本）。执行前备份
`backend/data/quantcell_sqlite.db`；脚本不会删除数据库文件。

## 已退役的 DB 写读链路

- 写：`realtime/kline_persistence.py`（删除）、`kline_factory._save_to_database`（删除）、
  `standalone_downloader._save_to_database`（删除）。
- 读：`/data/clean`（行级清理弹窗一并删除）、`POST /data/export/crypto`、
  `KlineHealthChecker`、`kline_factory` 的 DB fetcher、`data_service.get_kline_data` /
  `ExportData`、`system_service` 的 K 线表统计。
- 模型：`CryptoSpotKline` / `CryptoFutureKline` / `StockKline` / `CnADailyKline` 及对应
  迁移函数全部删除；新库 `create_all` 不会再建这些表。
