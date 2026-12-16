"""live 成交落库同步器（B2 修复：live 模式成交不落 DB）。

背景：live 链路的成交回报走 Rust 引擎（journal 只记外部输入，Order/Fill 属
派生事件不落盘，且 VenueUpdate state 缺 symbol/side），因此 Python 侧照抄
LiveTradeRecorder 的 journal 通路无法补齐落库字段。这里用 axon_quant Rust
引擎的签名 REST 直连（BinanceAdapter.fetch_my_trades，见
exchange/axon_exchange_adapter.py 的 SignedBinanceAdapter）增量轮询交易所成交
明细，直接按 WorkerTrade 契约幂等落库；异常只记日志、不反噬交易循环。
（2026-12-01 ccxt 迁移：带密钥调用全部弃用 ccxt，签名由 Rust 引擎内 HMAC
完成，api_secret 不出 Rust 进程边界；-1021 时间偏移自愈亦在 Rust 侧。）

口径（与 worker/event_handler.py 的 LiveTradeRecorder 一致）：
- fill_id 用交易所原生成交 ID（Rust 归一 "binfut:{SYMBOL}:{tid}"），与
  LocalSnapshot.fill_ids 同源同值，create_trade_if_not_exists 全局查重幂等；
- realized_pnl 取 Rust trade.realized_pnl（Decimal 字符串），开仓 fill 的
  "0" 视为开仓置 None（口径见 _to_trade_data）；
- order_type 兜底 "MARKET"（Rust 侧缺失为 None）。

成交证据链（P0-01）：每笔回报同时提取 client_order_id / order_id（Rust trade
字段）随 WorkerTrade 落库，crud.create_trade_if_not_exists 侧与 worker_fill_evidence
同事务双写（venue_trade_id 幂等主锚）；孤立成交观测走 find_orphan_fill_client_ids。

数据隔离（P0-03，多 worker 共享账户）：testnet / 实盘同 API key 下多个 worker
共享同一账户，fetch_my_trades / fetch_positions 返回的都是账户级数据。归属
锚点 = 引擎影子账本 LocalSnapshot（driver.snapshot()）：
- 成交：fill_ids 是本 worker 引擎已记账的交易所 trade id（Rust 归一
  "binfut:{SYMBOL}:{tid}"，WS 与 REST 同源——见 axon_exchange binance
  adapter 注释）。无法证明归属的成交一律不落库、不进订单表（游标照常推进）。
- 仓位：positions 是本 worker 净持仓（影子账本为 per-worker 权威源），
  账户级 fetch_positions 数值退出归属链路，只做杠杆/两平价/强平价等富化。

同步游标（P0-02）：since 游标按 (worker_id, account_id) 持久化到
worker_sync_cursor，进程重启后从上次提交位置续拉，不再漏停机期间成交；
启动回补检查 backfill_from_cursor 负责告警与超长 gap 截断。
"""

import json
import os
import time
from datetime import datetime
from hashlib import sha1

from exchange.axon_exchange_adapter import build_signed_binance_adapter
from exchange.okx.rest import build_signed_okx_adapter
from utils.config_manager import get_flag, load_system_configs
from utils.db_session import get_db_session
from utils.logger import LogType, get_logger
from worker import ws_fill_events

from .vocab import normalize_position_side, normalize_side

logger = get_logger(__name__, LogType.APPLICATION)

# live 成交轮询间隔（秒）。远低于交易所 rate limit 预算，
# snapshot 推送同模式节流，均挂在驱动线程 tick 循环内。
LIVE_TRADE_SYNC_INTERVAL_S = 10.0

# 同步游标告警/截断阈值：游标落后当前时刻超过 6h 记一次 sync_gap 告警；
# 超过截断阈值（默认 24h）直接截断（放弃更早的成交，避免一次回补拉上万笔
# 拖死驱动线程）。截断阈值支持 env 覆盖（P1-4）：长周期策略希望保留更长
# 断点回补窗口时按毫秒设置 QUANTCELL_CURSOR_TRUNCATE_GAP_MS。
CURSOR_WARN_GAP_MS = 6 * 3600 * 1000
CURSOR_TRUNCATE_GAP_MS = max(
    CURSOR_WARN_GAP_MS,
    int(os.environ.get("QUANTCELL_CURSOR_TRUNCATE_GAP_MS", str(24 * 3600 * 1000))),
)


def account_id_for_key(api_key: str) -> str:
    """API key 的稳定短标识：SHA1 前 8 位。明文 key 不落库，换 key 后游标隔离。"""
    return sha1(api_key.encode()).hexdigest()[:8]


def resolve_exchange_proxy_url(exchange_id: str = "binance") -> str | None:
    """读取交易所代理 URL（系统设置 exchange.{id}.proxy_*，兼容旧扁平键）。

    live 落库轮询此前不透传代理，是国内网络直连交易所端点被重置
    （首启拉 exchangeInfo 即失败）的根因；键位口径与
    collector/services/kline_factory.py 的 _get_proxy_config 一致。
    未配置/被敏感掩码时返回 None（直连，行为同旧版）。
    """
    try:
        configs = load_system_configs()
    except Exception:
        return None
    enabled = configs.get(f"exchange.{exchange_id}.proxy_enabled")
    url = configs.get(f"exchange.{exchange_id}.proxy_url")
    if enabled is None:
        # 旧扁平格式（向后兼容）
        enabled, url = configs.get("proxy_enabled"), configs.get("proxy_url")
    if str(enabled).strip().lower() in ("1", "true", "yes") and url:
        return url
    return None


def load_cursor(worker_id: int, account_id: str) -> tuple[int, str | None] | None:
    """读取持久化游标；无记录返回 None（冷启动回退旧行为）。"""
    from .models import WorkerSyncCursor  # 同包 models 顶层无环，与 crud 口径一致

    with get_db_session() as db:
        row = (
            db.query(WorkerSyncCursor)
            .filter(WorkerSyncCursor.worker_id == worker_id, WorkerSyncCursor.account_id == account_id)
            .first()
        )
        if row is None:
            return None
        return int(row.cursor_ts), row.cursor_trade_id


def save_cursor(db, worker_id: int, account_id: str, ts: int, trade_id: str | None) -> None:
    """在同 session 内 upsert 游标（查询-更新/插入，不 commit，由调用方随事务提交）。

    ponytail: 每 worker 一个同步线程，同 (worker_id, account_id) 无并发写，
    查-改-插足够；若将来出现多写者再换 dialect 级 on_conflict_do_update。
    """
    from .models import WorkerSyncCursor

    row = (
        db.query(WorkerSyncCursor)
        .filter(WorkerSyncCursor.worker_id == worker_id, WorkerSyncCursor.account_id == account_id)
        .first()
    )
    if row is None:
        db.add(WorkerSyncCursor(worker_id=worker_id, account_id=account_id, cursor_ts=ts, cursor_trade_id=trade_id))
    else:
        row.cursor_ts = max(int(row.cursor_ts), ts)
        row.cursor_trade_id = trade_id
    db.commit()


def find_orphan_fill_client_ids(worker_id: int, limit: int = 20) -> list[str]:
    """孤立成交观测（P0-01）：evidence 带 client_order_id 但 worker_orders 查无此订单。

    用于驱动线程启动时告警「有成交无订单意图」的异常态（如订单行被清理/手工删除、
    或非本系统下单后被同步进来）。仅观测返回列表，不自动删改。
    """
    from .models import WorkerFillEvidence, WorkerOrder

    with get_db_session() as db:
        rows = (
            db.query(WorkerFillEvidence.client_order_id)
            .outerjoin(WorkerOrder, WorkerOrder.client_order_id == WorkerFillEvidence.client_order_id)
            .filter(
                WorkerFillEvidence.worker_id == worker_id,
                WorkerFillEvidence.client_order_id.isnot(None),
                WorkerOrder.id.is_(None),
            )
            .distinct()
            .limit(limit)
            .all()
        )
    return [r[0] for r in rows]


class LiveTradeSync:
    """按 since 游标增量轮询 fetch_my_trades 并幂等落库到 worker_trades。"""

    def __init__(
        self,
        worker_id: int,
        api_key: str,
        api_secret: str,
        instrument_ids: list[str],
        testnet: bool = True,
        venue: str = "BINANCE",
        passphrase: str | None = None,
    ):
        """构造轮询器。

        Args:
            worker_id: 落库归属的 worker
            api_key/api_secret: 已由 StrategyManager 从凭证体系取得的凭证
            instrument_ids: 完整统一标的 ID；交易所请求由 venue 映射转换
            testnet: 与 LiveDriver 边界一致，默认 Binance 合约测试网；OKX 为 Demo
            venue: BINANCE / OKX（决定签名通道与符号形态）
            passphrase: OKX 必需；BINANCE 忽略
        """
        from instrument_ids import InstrumentId, raw_instrument_map, to_venue_symbol

        if not instrument_ids:
            raise ValueError("LiveTradeSync 至少需要一个 instrument_id")
        normalized_venue = str(venue or "BINANCE").strip().upper()
        if normalized_venue not in ("BINANCE", "OKX"):
            raise ValueError(f"LiveTradeSync 不支持 venue={venue}，可选 BINANCE/OKX")
        parsed_ids = [str(InstrumentId(value)) for value in instrument_ids]
        if any(InstrumentId(value).venue != normalized_venue for value in parsed_ids):
            raise ValueError(f"LiveTradeSync 仅支持 {normalized_venue} venue 的标的")
        self.worker_id = worker_id
        self.venue = normalized_venue
        self.instrument_ids = parsed_ids
        self.instrument_id = parsed_ids[0]
        # venue 原生代码：OKX 永续是 BASE-QUOTE-SWAP，BINANCE 是连写代码
        self.raw_symbols = [to_venue_symbol(value) for value in parsed_ids]
        self.raw_symbol = self.raw_symbols[0]
        self._instrument_id_set = frozenset(parsed_ids)
        # 同 raw 多身份必须在启动时拒绝：交易所回报只有 raw symbol，静默 dict 覆盖会记错账。
        raw_instrument_map(parsed_ids)
        self._instrument_by_raw = {
            raw.upper(): instrument_id for raw, instrument_id in zip(self.raw_symbols, parsed_ids, strict=True)
        }

        # 成交广播信封的 strategy_id：worker↔strategy 绑定运行期不变，
        # 惰性解析一次并缓存（构造期不查库，纯逻辑测试无需 DB 也能构造）
        self._strategy_id_cache: str | None = None

        # 签名只读通道：Binance 走引擎 Rust 直连；OKX 走应用层 v5 签名 REST
        # （引擎 OkxSession 的 my_trades/open_orders 仍是第二批缺口）。
        if normalized_venue == "OKX":
            self.adapter = build_signed_okx_adapter(
                api_key,
                api_secret,
                passphrase or "",
                testnet=testnet,
                proxy_url=resolve_exchange_proxy_url("okx"),
            )
        else:
            self.adapter = build_signed_binance_adapter(
                api_key,
                api_secret,
                testnet=testnet,
                proxy_url=resolve_exchange_proxy_url("binance"),
            )

        # 同步游标（P0-02）：开关开启且有持久化游标 → 从上次提交位置续拉；
        # 开关关闭（回退旧行为）或首启无游标 → 起点=构造时刻
        self.account_id = account_id_for_key(api_key)
        self._cursor_enabled = get_flag("worker.execution.sync_cursor_enabled", True)
        cursor = load_cursor(worker_id, self.account_id) if self._cursor_enabled else None
        if cursor:
            self._since = cursor[0]
            logger.info(
                f"LiveTradeSync: worker_id={worker_id} 从持久化游标续拉 "
                f"since={cursor[0]} ({datetime.fromtimestamp(cursor[0] / 1000)})"
            )
        else:
            # 起点取构造时刻（毫秒）：驱动尚未启动，不会有更早的新成交
            self._since = int(time.time() * 1000)

    def backfill_from_cursor(self) -> tuple[float, bool, bool]:
        """启动回补检查（P0-02 改造点 C。

        Returns:
            (gap_hours, warned, truncated)：游标落后小时数；是否触发 sync_gap
            告警阈值；是否已截断（截断时 since 被改写并写回游标，避免反复告警）。
        """
        now_ms = int(time.time() * 1000)
        gap_ms = now_ms - self._since
        gap_hours = gap_ms / 3600_000.0
        truncated = False
        if gap_ms > CURSOR_TRUNCATE_GAP_MS:
            self._since = now_ms - CURSOR_TRUNCATE_GAP_MS
            truncated = True
            with get_db_session() as db:
                # 截断点立即写回游标，否则每次重启都会重复截断+告警
                save_cursor(db, self.worker_id, self.account_id, self._since, None)
            logger.warning(
                f"LiveTradeSync: worker_id={self.worker_id} 游标落后 {gap_hours:.1f}h，"
                f"截断为最近 {CURSOR_TRUNCATE_GAP_MS / 3600_000:.0f}h 继续"
            )
        return gap_hours, gap_ms > CURSOR_WARN_GAP_MS, truncated

    def _venue_fill_id(self, trade: dict) -> str | None:
        """Rust 成交回报 → 引擎影子账本同口径 fill_id。

        Rust 侧 WS 与 REST 的 trade_id 同源，归一为 "binfut:{SYMBOL}:{tid}"
        （Rust 绑定原样透出），可与 LocalSnapshot.fill_ids 直接集合比对。
        缺失（对账方拿不到锚点）时返回 None。
        """
        tid = str(trade.get("trade_id") or "").strip()
        return tid or None

    def sync_once(self, local_fill_ids: set[str] | None = None) -> int:
        """拉取新增成交并落库，返回新落库笔数（查重跳过不计）。

        Args:
            local_fill_ids: 本 worker 引擎影子账本的 fill_id 集合
                （driver.snapshot()["fill_ids"]，Rust 归一口径）。归属过滤的
                唯一锚点：不在集合内的成交属于共享账户的其他 worker，不落库；
                None（调用方拿不到影子账本）时从严全跳过——宁可漏记也不把
                别人的成交记到本 worker 头上。

        仅在驱动线程 tick 循环内被调用（外部调用方已做异常兜底）；
        单笔落库失败即中断本轮：本轮不再推进持久化游标，下轮从该笔重试，
        避免跳单。全部成功才把游标推进到本轮最大时间戳（与成交量同 session）。
        """
        from . import crud  # 同包 crud 依赖 models，无环；与 event_handler 口径一致

        # Rust 签名直连：-1021 时间偏移自愈在 Rust 侧（connect 校准 + signed_request 重试）。
        # 每个配置标的单独查询；raw 回报必须命中显式映射，不能按字符串包含关系猜身份。
        trades: list[dict] = []
        for raw_symbol in self.raw_symbols:
            for trade in self.adapter.fetch_my_trades(raw_symbol, since_ms=self._since) or []:
                instrument_id = self._instrument_by_raw.get(str(trade.get("symbol") or "").upper())
                if instrument_id is None:
                    logger.warning(
                        "LiveTradeSync: 跳过无法映射统一身份的成交回报 "
                        f"worker_id={self.worker_id} raw_symbol={trade.get('symbol')}"
                    )
                    continue
                trades.append({**trade, "_instrument_id": instrument_id})
        if not trades:
            return 0

        inserted = 0
        skipped = 0
        max_seen_ts: int | None = None
        max_seen_id: str | None = None
        with get_db_session() as db:
            for t in trades:
                tid = t.get("trade_id")
                if not tid:
                    continue
                # 数据隔离（P0-03）：共享账户下 fetch_my_trades 拉回的是账户级
                # 成交，先按影子账本归属过滤；无法证明归属的一律不落库。
                # 游标照常推进（跳过分支不推进会导致每轮空转重拉同一批）。
                anchor = self._venue_fill_id(t)
                if local_fill_ids is None or anchor not in local_fill_ids:
                    if t.get("time_ms"):
                        ts = int(t["time_ms"])
                        self._since = max(self._since, ts)
                        max_seen_ts = ts
                        max_seen_id = str(tid)
                    skipped += 1
                    continue
                try:
                    data = self._to_trade_data(t)
                    row = crud.create_trade_if_not_exists(db, data)
                except Exception as e:
                    # 保留持久化游标，下轮从该笔重试
                    logger.warning(f"LiveTradeSync: trade {tid} 落库失败 (worker_id={self.worker_id}): {e}")
                    break
                # 游标推进用已见最大时间戳（不 +1）：同毫秒多笔成交不漏，
                # 重复拉取由 fill_id 查重 + evidence 幂等兜底。查重命中也推进，
                # 否则游标停在旧值，每轮都重拉同一批（幂等但空转）。
                if t.get("time_ms"):
                    ts = int(t["time_ms"])
                    self._since = max(self._since, ts)
                    max_seen_ts = ts
                    max_seen_id = str(tid)
                if row is not None:
                    inserted += 1
                    # 订单持久化：live 链路只拉 myTrades（成交回报），下单意图
                    # 事件与 openOrders 均不可见，故以 clientOrderId（缺省退
                    # venue orderId / trade id）落 FILLED 行，让订单列表有成交历史
                    crud.upsert_order_filled_from_fill(
                        db,
                        worker_id=self.worker_id,
                        client_order_id=data.get("client_order_id")
                        or data.get("venue_order_id")
                        or f"live:{self.worker_id}:{tid}",
                        instrument_id=data["instrument_id"],
                        side=data["side"],
                        order_type=data["order_type"],
                        quantity=data["quantity"],
                        price=data["price"],
                        venue_order_id=data.get("venue_order_id"),
                        filled_at=data["entry_time"],
                        position_side=data["position_side"],
                    )
                    # 新落库的成交同步广播到前端 WebSocket（旁路，失败不影响入账）
                    ws_fill_events.broadcast_strategy_fill(
                        worker_id=str(self.worker_id),
                        strategy_id=self._strategy_id(),
                        # 广播统一 instrument_id；raw 回报只保留在 raw_data。
                        instrument_id=data["instrument_id"],
                        side=str(t.get("side") or ""),
                        price=float(t.get("price") or 0.0),
                        quantity=float(t.get("qty") or 0.0),
                        ts=int(t.get("time_ms") or 0),  # Rust 毫秒
                    )
            else:
                # for 正常跑完（无 break）：同 session 持久化游标；
                # 失败仅记日志（游标滞后只会导致重复拉取，幂等兜底）
                if max_seen_ts is not None and self._cursor_enabled:
                    try:
                        save_cursor(db, self.worker_id, self.account_id, max_seen_ts, max_seen_id)
                    except Exception as e:
                        logger.warning(f"LiveTradeSync: 游标持久化失败 (worker_id={self.worker_id}): {e}")

        if inserted:
            logger.info(
                f"LiveTradeSync: worker_id={self.worker_id} {','.join(self.instrument_ids)} "
                f"新落库 {inserted} 笔成交（本轮共 {len(trades)} 笔回报，"
                f"归属他人/无法归属跳过 {skipped} 笔）"
            )
        return inserted

    def sync_positions(self, local_positions: dict[str, float] | None = None) -> int:
        """本 worker 影子账本持仓对账式落 worker_positions（per-worker 权威源）。

        Args:
            local_positions: 影子账本净值（driver.snapshot()["positions"]，
                {"BASE/QUOTE": 净持仓数量，正多负空}）。None=拿不到影子账本，
                本轮保守跳过（不落新行不收口旧行）；{}=引擎确认无仓。

        数据隔离（P0-03，多 worker 共享账户）：账户级 fetch_positions 无法按
        worker 归属——共享账户下每个 worker 都会把别人的仓位写进自己的表，
        页面持仓将与其它策略实例互换。数量/方向以影子账本 local_positions
        （driver.snapshot()["positions"]，{"BASE/QUOTE": 净额}）为唯一归属
        事实；账户级 fetch_positions 数值退出归属链路，只作杠杆/两平价/
        强平价/保证金比率等展示富化（同 symbol 账户口径近似）。

        None 与空 dict 语义不同：None=调用方拿不到影子账本，本轮保守跳过
        （不落新行也不收口旧行）；{}=引擎确认无仓，OPEN 行照常收口，
        幻影持仓仍被根治。此前 live 缺口：get_positions 表空时退化为未配对
        fill 净额推导，会跨重启聚合出幻影持仓。

        ponytail: 富化列在账户被共享时对不上本 worker 实际，升级路径是
        binance 逐账户仓位模式（positionSide 隔离）或按 fill 重放算本 worker 均价。
        """
        from .models import WorkerPosition  # 同包 models 顶层无环，与 sync_once 的 crud 口径一致

        if local_positions is None:
            # 拿不到影子账本（如 driver snapshot 失败）：无法归属，本轮不动任何行
            return 0

        # 富化数据源：账户级持仓（Rust 直连，返回全账户；Rust Position dict
        # 字段 qty/side/avg_entry_price/unrealized_pnl/leverage/mark_price/
        # liquidation_price/break_even_price/initial_margin，Decimal→str），
        # 拉不到时富化列显示缺省，不阻断落库
        venue_map: dict[str, dict] = {}
        try:
            raw_positions = self.adapter.fetch_positions() or []
        except Exception as e:
            logger.warning(f"LiveTradeSync: fetch_positions(富化) 失败 (worker_id={self.worker_id}): {e}")
            raw_positions = []

        def _to_f(v) -> float | None:
            try:
                f = float(v)
                return f or None
            except TypeError, ValueError:
                return None

        for position in raw_positions:
            # 交易所 raw 代码只用于匹配本 worker 显式配置的完整身份。
            instrument_id = self._instrument_by_raw.get(str(position.get("symbol") or "").upper())
            if instrument_id is None:
                continue
            qty = _to_f(position.get("quantity")) or 0.0
            if abs(qty) <= 1e-12:
                continue
            venue_map[instrument_id] = {
                "entry_price": _to_f(position.get("avg_entry_price")) or 0.0,
                "current_price": _to_f(position.get("mark_price")) or 0.0,
                "unrealized_pnl": _to_f(position.get("unrealized_pnl")) or 0.0,
                "margin_used": _to_f(position.get("initial_margin")) or 0.0,
                # 杠杆 R11 Rust 直出（positionRisk.leverage），不再推算
                "leverage": _to_f(position.get("leverage")),
                # 两平价（breakEvenPrice 含资金费口径，Rust Option 缺失为 None）
                "breakeven_price": _to_f(position.get("break_even_price")),
                "liquidation_price": _to_f(position.get("liquidation_price")),
                # 保证金比率：Rust Position 未透出 marginRatio（账户级健康度，
                # 不在仓位行），前端显示 —
                "margin_ratio": None,
            }

        # 影子账本持仓 → 落库行模型：数量/方向 per-worker 权威；富化列账户近似
        active: dict[str, dict] = {}
        for key, qty_raw in (local_positions or {}).items():
            try:
                qty = float(qty_raw)
            except TypeError, ValueError:
                continue
            if abs(qty) <= 1e-12:
                continue
            # 影子账与订单统一使用完整 ID；BASE/QUOTE 无法区分同 raw 的现货和永续。
            instrument_id = str(key)
            if instrument_id not in self._instrument_id_set:
                logger.warning(
                    f"LiveTradeSync: 跳过未配置的影子仓位 worker_id={self.worker_id} instrument_id={instrument_id}"
                )
                continue
            enrich = venue_map.get(instrument_id) or {}
            active[instrument_id] = {
                "position_side": "short" if qty < 0 else "long",
                "quantity": abs(qty),
                "entry_price": enrich.get("entry_price") or 0.0,
                "current_price": enrich.get("current_price") or 0.0,
                "unrealized_pnl": enrich.get("unrealized_pnl") or 0.0,
                "margin_used": enrich.get("margin_used") or 0.0,
                "leverage": enrich.get("leverage"),
                "breakeven_price": enrich.get("breakeven_price"),
                "liquidation_price": enrich.get("liquidation_price"),
                "margin_ratio": enrich.get("margin_ratio"),
            }

        written = 0
        with get_db_session() as db:
            # 行查找只限定本 worker 的 live 前缀：position_id 是稳定业务键，
            # CLOSED 行要能复活（重启重演重新持仓），不能只查 OPEN
            rows = (
                db.query(WorkerPosition)
                .filter(
                    WorkerPosition.worker_id == self.worker_id,
                    WorkerPosition.position_id.like(f"live:{self.worker_id}:%"),
                )
                .all()
            )
            rows_by_instrument = {row.instrument_id: row for row in rows}
            now = datetime.now()
            for instrument_id, data in active.items():
                row = rows_by_instrument.get(instrument_id)
                if row is None:
                    db.add(
                        WorkerPosition(
                            worker_id=self.worker_id,
                            position_id=f"live:{self.worker_id}:{instrument_id}",
                            instrument_id=instrument_id,
                            status="OPEN",
                            opened_at=now,
                            realized_pnl=0.0,
                            **data,
                        )
                    )
                else:
                    for field, value in data.items():
                        setattr(row, field, value)
                    if row.status != "OPEN":
                        row.status = "OPEN"
                        row.closed_at = None
                    row.updated_at = now
                written += 1
            # 影子账本已不再持有的 OPEN 行收口（幻影持仓与脏数据收口的共同根治点；
            # 账户级 fetch_positions 中其他 worker 的仓位不会进 active，
            # 据此收口/落库天然只反映本 worker）
            for instrument_id, row in rows_by_instrument.items():
                if instrument_id not in active and row.status == "OPEN":
                    row.status = "CLOSED"
                    row.closed_at = now
                    row.updated_at = now
                    written += 1
            db.commit()
        return written

    def _strategy_id(self) -> str:
        """worker↔strategy 绑定运行期不变：首次广播前解析一次并缓存。"""
        if self._strategy_id_cache is None:
            self._strategy_id_cache = ws_fill_events.resolve_worker_strategy_id(self.worker_id)
        return self._strategy_id_cache

    def daily_realized_pnl(self) -> float:
        """DB 当日已实现盈亏汇总（B3 风控当日亏损额度的数据源）。

        聚合逻辑已抽到 crud.sum_daily_realized_pnl，风控回灌与
        risk-status 快照共用同一函数，保证口径唯一。realized_pnl 为空
        （现货 / 无盈亏字段）的行按 0 计。"""
        from .crud import sum_daily_realized_pnl  # 函数内 import：方法层只做委托，避免模块加载顺序问题

        return sum_daily_realized_pnl(self.worker_id)

    def _to_trade_data(self, trade: dict) -> dict:
        """Rust 成交回报 dict → WorkerTrade 字段映射（键名与 worker_trades 严格一致）。

        Rust 绑定输出（见 exchange/axon_exchange_adapter.py 模块注释）：
        trade_id/symbol/order_id/client_order_id/side(小写)/price/qty/
        quote_qty/commission/commission_asset/realized_pnl/position_side/
        order_type/time_ms，Decimal 全部为 str。
        """
        quantity = float(trade.get("qty") or 0.0)
        price = float(trade.get("price") or 0.0)

        realized = None
        raw_pnl = trade.get("realized_pnl")
        if raw_pnl:
            try:
                value = float(raw_pnl)
                # 币安 futures 开仓 fill 的 realizedPnl 也返回 "0.00000000"：
                # 0 视为开仓（置 None）。否则 live 全部 fill 的 realized_pnl
                # 都非 NULL，crud.derive_positions_from_trades 的未配对 fill
                # 推导会把持仓排除干净，总览「当前持仓」恒空。
                # ponytail: 恰好 0 盈亏的平仓 fill 会被误判为开仓（少一行 0 盈亏
                # 展示）；区分需 venue 端逐笔方向元数据，不做。
                realized = value or None
            except TypeError, ValueError:
                realized = None

        entry_time = None
        if trade.get("time_ms"):
            entry_time = datetime.fromtimestamp(int(trade["time_ms"]) / 1000)

        # 订单意图关联（P0-01）：Rust trade 直出下单上下文，缺失为 None
        client_order_id = str(trade.get("client_order_id") or "") or None
        venue_order_id = str(trade.get("order_id") or "") or None

        return {
            "worker_id": self.worker_id,
            # Rust 已归一 "binfut:{SYMBOL}:{tid}"，与影子账本 fill_id 同源
            "fill_id": str(trade["trade_id"]),
            "instrument_id": trade["_instrument_id"],
            "side": normalize_side(trade.get("side") or ""),
            # 回报声明值直取：Rust position_side（LONG/SHORT/BOTH 原生大写，
            # 归一落库）；现货/字段缺失兜底 both（单向净仓声明）
            "position_side": normalize_position_side(trade.get("position_side") or "both"),
            # myTrades 不带 reduceOnly（仅订单层有），trade 行恒 False
            "reduce_only": False,
            "order_type": str(trade.get("order_type") or "MARKET").upper(),
            "quantity": quantity,
            "price": price,
            "notional": quantity * price,
            "fee": float(trade.get("commission") or 0.0),
            "fee_currency": str(trade.get("commission_asset") or "USDT"),
            "realized_pnl": realized,
            "realized_pnl_pct": None,
            "entry_time": entry_time,
            "exit_time": None,
            "client_order_id": client_order_id,
            "venue_order_id": venue_order_id,
            # Rust dict 原样存档（不当 ccxt info 用），排查时对照绑定契约
            "raw_data": json.dumps(trade, default=str),
        }
