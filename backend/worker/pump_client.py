"""Paper 行情泵的 typed HTTP client（P2-09 三轨收敛）。

泵轮询的唯一外部 HTTP 端点是 binance USDT-M testnet 公共收市 K 线。
此前 URL 拼装与裸 list 行消费散在 strategy_manager 内，本模块把它收敛为
带类型定义的 client：``PaperKline`` 描述行 schema，``fetch_paper_klines``
返回已转换的 typed 行，``as_kline`` 做「binance 原始行 / typed dict →
统一形态」的幂等转换（原始行值是字符串，dict 形态数值已是 int/float）。

ponytail: 标准库 urlopen 就够（一次 GET + timeout）；requests 未在
pyproject 声明为直接依赖，不为一次调用升级它。api_symbol/timeframe 均
来自白名单受限字符集，URL 无需额外编码。
"""

from __future__ import annotations

import json
import time
import urllib.request
from typing import Any, TypedDict
from urllib.parse import urlencode

# 拉取失败的短退避重试（P1-03）：testnet 端瞬时抖动/限频时，泵轮异常会让
# 对应 bar 缺口拖到下一周期；窂数重试在单轮内吸收瞬时故障。指数退避
# 0.5s/1s，两轮打住——持续故障超出单轮预算，交给泵轮常态告警路径。
PAPER_FETCH_RETRIES = 2
PAPER_RETRY_BASE_DELAY_S = 0.5


class PaperKline(TypedDict):
    """泛化后的 K 线行（泵轮消费所需的字段子集）。"""

    open_time: int  # 开市毫秒时间戳
    open: float
    high: float
    low: float
    close: float
    volume: float


# paper 行情泵轮询端点：testnet 公共 K 线，不签名、无需凭证
PAPER_KLINES_URL = "https://testnet.binancefuture.com/fapi/v1/klines"
# OKX 公共行情（Demo 与主网共用同一公共域；私有域才靠 x-simulated-trading 区分）
OKX_KLINES_URL = "https://www.okx.com/api/v5/market/candles"

# 统一 interval → OKX bar 参数（大小写敏感：1H/4H/1D）
OKX_BAR_INTERVALS: dict[str, str] = {
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
    "30m": "30m",
    "1h": "1H",
    "4h": "4H",
    "1d": "1D",
}

# 轮询强制直连：urllib 默认读 macOS/GUI 代理工具注册的系统代理（如 127.0.0.1:7897），
# 代理不在线时整个轮询管线收不到任何 bar；同链路的 requests/python-binance 只读
# 环境变量故直连可达，这里显式清掉代理保持同一语义
PAPER_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def as_kline(row: Any) -> PaperKline:
    """binance 原始行 / 已转换 typed dict → 统一 ``PaperKline``。

    接受两种输入：
    - 原始行 ``[openTime, open, high, low, close, volume, ...]``（数值是字符串），
      亦是测试 monkeypatch ``_paper_fetch_klines`` 的注入形态；
    - ``as_kline``/``fetch_paper_klines`` 的输出（幂等再转换）。
    """
    if isinstance(row, dict):
        return PaperKline(
            open_time=int(row["open_time"]),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
        )
    return PaperKline(
        open_time=int(row[0]),
        open=float(row[1]),
        high=float(row[2]),
        low=float(row[3]),
        close=float(row[4]),
        volume=float(row[5]),
    )


def fetch_paper_klines(
    api_symbol: str,
    timeframe: str,
    limit: int,
    retries: int = PAPER_FETCH_RETRIES,
    venue: str = "BINANCE",
) -> list[PaperKline]:
    """拉取已收市判定用的公共 K 线（不签名），返回 typed 行列表。

    ``venue`` 选择端点族：BINANCE 走 USDT-M testnet fapi，OKX 走 v5
    ``/market/candles``（自动过滤未收市行并按时间升序返回）。

    端点错误（限频/参数错）时响应是 ``{"code": ..., "msg": ...}`` dict 而非
    list，显式抛 ValueError 让泵轮按常态异常路径降级告警。
    瞬时网络/限频失败做短指数退避重试（P1-03），耗尽后抛最后一轮异常。
    """
    if str(venue or "").strip().upper() == "OKX":
        return fetch_okx_klines(api_symbol, timeframe, limit, retries=retries)
    url = f"{PAPER_KLINES_URL}?symbol={api_symbol}&interval={timeframe}&limit={limit}"
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with PAPER_NO_PROXY_OPENER.open(url, timeout=10) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
            if not isinstance(rows, list):
                raise ValueError(f"paper klines 响应非 list: {rows}")
            return [as_kline(r) for r in rows]
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(PAPER_RETRY_BASE_DELAY_S * (2**attempt))
    assert last_err is not None  # 循环至少跑一轮
    raise last_err


def fetch_okx_klines(
    inst_id: str,
    timeframe: str,
    limit: int,
    retries: int = PAPER_FETCH_RETRIES,
) -> list[PaperKline]:
    """拉取 OKX 公共 K 线，只保留 ``confirm=1`` 的收市行。

    OKX 返回 ``data`` 按时间降序；交易决策与去重都按开市时间升序消费，
    这里统一翻转为升序。``confirm`` 缺失/为 "0" 的最后一根未收市 K 线丢弃。
    """
    bar = OKX_BAR_INTERVALS.get(timeframe)
    if bar is None:
        raise ValueError(f"OKX 不支持的时间周期: {timeframe!r}")
    url = f"{OKX_KLINES_URL}?{urlencode({'instId': inst_id, 'bar': bar, 'limit': limit})}"
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with PAPER_NO_PROXY_OPENER.open(url, timeout=10) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if not isinstance(payload, dict) or payload.get("code") != "0":
                raise ValueError(f"OKX klines 响应异常: {payload}")
            rows = payload.get("data")
            if not isinstance(rows, list):
                raise ValueError(f"OKX klines data 非 list: {rows}")
            closed = [as_kline(r) for r in rows if len(r) > 8 and str(r[8]) == "1"]
            return sorted(closed, key=lambda item: item["open_time"])
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(PAPER_RETRY_BASE_DELAY_S * (2**attempt))
    assert last_err is not None
    raise last_err
