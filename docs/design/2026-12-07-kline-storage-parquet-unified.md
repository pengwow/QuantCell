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

## 现存 SQLite K 线表盘点（迁移前）

| 表 | 迁移前行数 | 写入方 | 读方 | 判定 |
|---|---|---|---|---|
| `cn_a_daily_klines` | 7 | `market/cn_a/akshare_provider.save_daily_bars` | stock 质量 / 归档 / A 股回测 | 本轮已切 parquet，表只作迁移源 |
| `crypto_spot_klines` | 53,786 | `realtime/kline_persistence.py`（WS 完结 bar）+ `kline_factory._fetch_from_ccxt`（`/data/klines` 缓存未命中回写） | `GET /data/klines`（行情图表 / 回放页） | 历史遗留，见下节 |
| `crypto_future_klines` | 0 | 同上（实际只写 spot 模型） | 同上 | 遗留 |
| `stock_klines` | 0 | 旧 `StockKlineFetcher` | 旧 fetcher | 遗留 |

注意：加密**采集**（数据管理 → 数据采集）从来只写 parquet（`exchange/binance/downloader.py`
→ `data/source/crypto/...`），DB 里那 5 万多行是「行情浏览缓存 / 实时 WS 持久化」的产物，
不是采集存储。

## A 股 parquet 约定（本轮实现）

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
| 股票归档浏览 | `/data/archive/{symbols,data,meta}?asset_class=stock` | `stock_archive_service` → `parquet_store` |
| 股票水位 / 存储用量 | `/data/archive/watermark?asset_class=stock` | `parquet_store.get_storage()`（真实文件字节） |
| 股票质量 | `/data/quality/kline?market_type=stock` | `stock_quality_service` 读 parquet |
| A 股回测 | `market/cn_a/data.py` | 读 parquet + `MarketDataDataset` 区间校验 |

## 迁移

`python -m collector.scripts.migrate_cn_a_klines_to_parquet [--dry-run]`：
读 `cn_a_daily_klines` → 按标的写 parquet，幂等（新增 0 行表示已迁过）。
迁移后旧表不再被读写，可在确认无回滚需求后 DROP（不随本轮自动删）。

## 未完成：加密遗留 DB 缓存

`/data/klines`（图表 / 回放）仍读 `crypto_spot_klines`，且 `kline_factory` 未命中时会回写。
它不参与数据采集，但与「K 线只有 parquet」冲突，后续单独一轮处理：

1. `/data/klines` 改读 parquet（`ParquetDataProvider`），图表 / 回放只读已下载数据；
2. 实时 WS 完结 bar 的持久化改为 parquet 追加（或明确「实时不落盘、由采集补齐」）；
3. 停写后删除 `kline_persistence` 的 DB 分支与三张旧表（`crypto_spot_klines`、
   `crypto_future_klines`、`stock_klines`），迁移脚本不搬这批缓存（存在 ms/us 混单位脏行）。
