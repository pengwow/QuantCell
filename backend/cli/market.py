#!/usr/bin/env python3
"""
市场数据命令行工具

提供K线数据、实时行情、交易对查询等功能。
此模块为薄封装层，核心逻辑调用Service层或ccxt库。

使用示例:
    # 获取K线数据
    uv run python -m cli.market klines --symbol BTCUSDT --timeframe 1h

    # 获取最新行情
    uv run python -m cli.market ticker --symbol BTCUSDT

    # 获取交易对列表
    uv run python -m cli.market symbols --exchange binance --filter USDT

    # 获取市场数据（综合接口）
    uv run python -m cli.market fetch --symbol BTCUSDT --data-type kline
"""

import json
import sys
from pathlib import Path
from typing import Any

# 添加后端目录到路径
backend_path = Path(__file__).resolve().parent.parent
if str(backend_path) not in sys.path:
    sys.path.insert(0, str(backend_path))

from datetime import UTC
from typing import Annotated

import typer

from cli._common import echo_json
from utils.logger import LogType, get_logger

logger = get_logger(__name__, LogType.APPLICATION)

# 创建主应用
app = typer.Typer(
    name="market-cli",
    help="市场数据命令行工具",
    add_completion=False,
)


def _get_exchange_config(exchange: str = "binance") -> dict[str, Any]:
    """获取交易所配置"""
    try:
        from utils.config_manager import load_system_configs

        configs = load_system_configs()
        proxy_enabled = configs.get(f"exchange.{exchange}.proxy_enabled", configs.get("proxy_enabled", False))
        if isinstance(proxy_enabled, str):
            proxy_enabled = proxy_enabled in ("1", "true")
        proxy_url = configs.get(f"exchange.{exchange}.proxy_url", configs.get("proxy_url"))

        config = {"enableRateLimit": True}
        if proxy_enabled and proxy_url:
            config["proxies"] = {"http": proxy_url, "https": proxy_url}

        return config
    except Exception:
        return {"enableRateLimit": True}


def _fetch_ohlcv(symbol: str, timeframe: str, limit: int, exchange: str) -> list:
    """拉取交易所原始 OHLCV 数组。

    文本格式化（get_klines）与 --json 机器可读输出共用同一取数路径；
    异常直接上抛，由调用方按输出模式处理。
    """
    from ccxt import binance as binance_exchange

    config = _get_exchange_config(exchange)
    ex = binance_exchange(config)

    # 转换时间周期格式
    tf_map = {
        "1m": "1m",
        "3m": "3m",
        "5m": "5m",
        "15m": "15m",
        "30m": "30m",
        "1h": "1h",
        "2h": "2h",
        "4h": "4h",
        "6h": "6h",
        "8h": "8h",
        "12h": "12h",
        "1d": "1d",
        "3d": "3d",
        "1w": "1w",
        "1M": "1M",
    }
    tf = tf_map.get(timeframe, timeframe)

    return ex.fetch_ohlcv(symbol.upper(), tf, limit=min(limit, 1000))


def get_klines(
    symbol: str,
    timeframe: str = "1h",
    limit: int = 100,
    exchange: str = "binance",
) -> str:
    """
    获取K线数据

    Args:
        symbol: 交易对，如 BTCUSDT
        timeframe: 时间周期，如 1m, 5m, 1h, 1d
        limit: 返回条数（最大1000）
        exchange: 交易所名称

    Returns:
        str: K线数据或错误信息
    """
    try:
        # 获取K线数据
        ohlcv = _fetch_ohlcv(symbol, timeframe, limit, exchange)

        if not ohlcv:
            return f"未找到 {symbol} 的 K 线数据"

        # 格式化输出
        from datetime import datetime

        lines = [f"{symbol} {timeframe} K线数据（最近 {len(ohlcv)} 条）:\n"]
        for item in ohlcv[-10:]:  # 只显示最近10条
            timestamp, open_price, high, low, close, volume = item
            dt = datetime.fromtimestamp(timestamp / 1000, tz=UTC)
            time_str = dt.strftime("%Y-%m-%d %H:%M:%S")
            lines.append(
                f"时间: {time_str} ({timestamp}), "
                f"开: {open_price:.2f}, "
                f"高: {high:.2f}, "
                f"低: {low:.2f}, "
                f"收: {close:.2f}, "
                f"量: {volume:.4f}"
            )

        if len(ohlcv) > 10:
            lines.append(f"\n... 还有 {len(ohlcv) - 10} 条数据")

        return "\n".join(lines)
    except Exception as e:
        logger.error(f"获取K线数据失败: {e}")
        return f"错误: 获取 K 线数据失败: {e}"


def _fetch_ticker(symbol: str, exchange: str) -> dict:
    """拉取交易所原始 ticker dict（文本格式化与 --json 输出共用；异常上抛由调用方处理）。"""
    from ccxt import binance as binance_exchange

    config = _get_exchange_config(exchange)
    ex = binance_exchange(config)
    return ex.fetch_ticker(symbol.upper())


def _ticker_payload(symbol: str, ticker: dict) -> dict[str, Any]:
    """把 ccxt ticker 收敛为稳定的机器可读字段（与 fetch 命令 24h_ticker 口径一致）。"""
    return {
        "symbol": symbol,
        "ticker": {
            "last": ticker.get("last"),
            "change": ticker.get("change"),
            "percentage": ticker.get("percentage"),
            "baseVolume": ticker.get("baseVolume"),
            "quoteVolume": ticker.get("quoteVolume"),
            "high": ticker.get("high"),
            "low": ticker.get("low"),
            "bid": ticker.get("bid"),
            "ask": ticker.get("ask"),
        },
    }


def get_ticker(
    symbol: str,
    exchange: str = "binance",
) -> str:
    """
    获取最新行情

    Args:
        symbol: 交易对，如 BTCUSDT
        exchange: 交易所名称

    Returns:
        str: 行情数据或错误信息
    """
    try:
        ticker = _fetch_ticker(symbol, exchange)

        if not ticker:
            return f"未找到 {symbol} 的行情数据"

        return (
            f"{symbol} 最新行情:\n"
            f"最新价: {ticker.get('last', 'N/A')}\n"
            f"24h 涨跌: {ticker.get('percentage', 'N/A')}%\n"
            f"24h 最高: {ticker.get('high', 'N/A')}\n"
            f"24h 最低: {ticker.get('low', 'N/A')}\n"
            f"24h 成交量: {ticker.get('baseVolume', 'N/A')}\n"
            f"买一价: {ticker.get('bid', 'N/A')}\n"
            f"卖一价: {ticker.get('ask', 'N/A')}"
        )
    except Exception as e:
        logger.error(f"获取行情失败: {e}")
        return f"错误: 获取行情失败: {e}"


def get_crypto_symbols(
    exchange: str = "binance",
    filter: str = "USDT",
    limit: int = 100,
    market_type: str = "spot",
) -> str:
    """
    获取交易所支持的加密货币交易对列表

    Args:
        exchange: 交易所名称
        filter: 过滤条件，如 USDT
        limit: 返回数量
        market_type: 市场类型：spot(现货)/future(合约)

    Returns:
        str: JSON格式的交易对列表
    """
    try:
        from ccxt import binance as binance_exchange

        config = _get_exchange_config(exchange)
        ex = binance_exchange(config)
        ex.load_markets()

        symbols = []
        for symbol, market in ex.markets.items():
            if market.get("quote") == filter:
                symbols.append(
                    {
                        "symbol": symbol.replace("/", ""),
                        "base": market.get("base"),
                        "quote": market.get("quote"),
                        "active": market.get("active", True),
                        "type": market.get("type", "spot"),
                    }
                )

        if market_type:
            symbols = [s for s in symbols if s.get("type") == market_type]

        symbols = symbols[:limit]

        return json.dumps(
            {
                "success": True,
                "exchange": exchange,
                "total": len(symbols),
                "symbols": symbols,
            },
            ensure_ascii=False,
        )
    except Exception as e:
        logger.error(f"获取交易对列表失败: {e}")
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


def fetch_market_data(
    symbol: str,
    data_type: str,
    interval: str = "1h",
    limit: int = 100,
    market_type: str = "spot",
) -> str:
    """
    获取实时或历史市场数据

    Args:
        symbol: 交易对，如 BTCUSDT
        data_type: 数据类型：kline(K线)、24h_ticker(24小时行情)
        interval: K线时间周期
        limit: 返回数据条数
        market_type: 市场类型：spot(现货)/future(合约)

    Returns:
        str: JSON格式的市场数据
    """
    try:
        if data_type == "kline":
            from collector.db.database import SessionLocal, init_database_config
            from collector.services.kline_factory import KlineDataFactory

            init_database_config()
            crypto_type = "spot" if market_type == "spot" else "future"
            fetcher = KlineDataFactory.create_fetcher("crypto", crypto_type)
            db = SessionLocal()
            try:
                result = fetcher.fetch_kline_data(db, symbol, interval, limit=limit)
                kline_data = result.get("kline_data", [])[-limit:]
                return json.dumps(
                    {
                        "success": True,
                        "symbol": symbol,
                        "interval": interval,
                        "count": len(kline_data),
                        "klines": kline_data,
                    },
                    ensure_ascii=False,
                )
            finally:
                db.close()

        elif data_type == "24h_ticker":
            from ccxt import binance as binance_exchange

            config = _get_exchange_config("binance")
            ex = binance_exchange(config)
            ticker = ex.fetch_ticker(symbol)

            return json.dumps(
                {
                    "success": True,
                    "symbol": symbol,
                    "ticker": {
                        "last": ticker.get("last"),
                        "change": ticker.get("change"),
                        "percentage": ticker.get("percentage"),
                        "baseVolume": ticker.get("baseVolume"),
                        "quoteVolume": ticker.get("quoteVolume"),
                        "high": ticker.get("high"),
                        "low": ticker.get("low"),
                        "bid": ticker.get("bid"),
                        "ask": ticker.get("ask"),
                    },
                },
                ensure_ascii=False,
            )

        else:
            return json.dumps(
                {"success": False, "error": f"不支持的数据类型: {data_type}"},
                ensure_ascii=False,
            )
    except Exception as e:
        logger.error(f"获取市场数据失败: {e}")
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


# ==================== CLI 命令 ====================


def _echo_json_from_str(result: str) -> None:
    """把底层函数已返回的契约 JSON 字符串经 echo_json 统一格式输出。

    get_crypto_symbols / fetch_market_data 本身返回 {"success": ..., ...} JSON；
    --json 模式下解析后重打，保证与 _common.echo_json 同一缩进/键序契约。
    失败（success=false）时退出码置 1，便于 agent 子进程判定。
    ponytail: 假定底层函数必返回合法 JSON（模块内自产），不做二次容错。
    """
    payload = json.loads(result)
    echo_json(payload)
    if not payload.get("success"):
        raise typer.Exit(1)


@app.command("klines")
def cli_klines(
    symbol: Annotated[str, typer.Option("--symbol", "-s", help="交易对，如 BTCUSDT")],
    timeframe: Annotated[str, typer.Option("--timeframe", "-t", help="时间周期")] = "1h",
    limit: Annotated[int, typer.Option("--limit", "-l", help="返回条数")] = 100,
    exchange: Annotated[str, typer.Option("--exchange", "-e", help="交易所")] = "binance",
    as_json: Annotated[bool, typer.Option("--json", help='输出机器可读 JSON（{"success": true, ...}）')] = False,
):
    """获取K线数据"""
    if as_json:
        # --json 要求 stdout 是单段可解析 JSON：logger sink 是 stdout，
        # 因此错误只通过 {"success": false, "error": ...} 载荷回传，不再打日志
        try:
            ohlcv = _fetch_ohlcv(symbol, timeframe, limit, exchange)
        except Exception as e:
            echo_json({"symbol": symbol, "timeframe": timeframe, "error": str(e)}, success=False)
            raise typer.Exit(1) from e
        # JSON 模式输出全量数据（文本模式仅展示最近 10 条）
        echo_json(
            {
                "symbol": symbol,
                "timeframe": timeframe,
                "count": len(ohlcv),
                "klines": [
                    dict(zip(("timestamp", "open", "high", "low", "close", "volume"), item, strict=False))
                    for item in ohlcv
                ],
            }
        )
        return
    result = get_klines(symbol, timeframe, limit, exchange)
    typer.echo(result)


@app.command("ticker")
def cli_ticker(
    symbol: Annotated[str, typer.Option("--symbol", "-s", help="交易对，如 BTCUSDT")],
    exchange: Annotated[str, typer.Option("--exchange", "-e", help="交易所")] = "binance",
    as_json: Annotated[bool, typer.Option("--json", help='输出机器可读 JSON（{"success": true, ...}）')] = False,
):
    """获取最新行情"""
    if as_json:
        try:
            ticker = _fetch_ticker(symbol, exchange)
        except Exception as e:
            echo_json({"symbol": symbol, "error": str(e)}, success=False)
            raise typer.Exit(1) from e
        if not ticker:
            echo_json({"symbol": symbol, "error": f"未找到 {symbol} 的行情数据"}, success=False)
            raise typer.Exit(1)
        echo_json(_ticker_payload(symbol, ticker))
        return
    result = get_ticker(symbol, exchange)
    typer.echo(result)


@app.command("symbols")
def cli_symbols(
    exchange: Annotated[str, typer.Option("--exchange", "-e", help="交易所")] = "binance",
    filter: Annotated[str, typer.Option("--filter", "-f", help="过滤条件，如 USDT")] = "USDT",
    limit: Annotated[int, typer.Option("--limit", "-l", help="返回数量")] = 100,
    market_type: Annotated[str, typer.Option("--market-type", help="市场类型：spot/future")] = "spot",
    as_json: Annotated[bool, typer.Option("--json", help='输出机器可读 JSON（{"success": true, ...}）')] = False,
):
    """获取交易对列表"""
    result = get_crypto_symbols(exchange, filter, limit, market_type)
    if as_json:
        _echo_json_from_str(result)
        return
    typer.echo(result)


@app.command("fetch")
def cli_fetch(
    symbol: Annotated[str, typer.Option("--symbol", "-s", help="交易对，如 BTCUSDT")],
    data_type: Annotated[str, typer.Option("--data-type", "-d", help="数据类型：kline/24h_ticker")] = "kline",
    interval: Annotated[str, typer.Option("--interval", "-i", help="K线时间周期")] = "1h",
    limit: Annotated[int, typer.Option("--limit", "-l", help="返回数据条数")] = 100,
    market_type: Annotated[str, typer.Option("--market-type", help="市场类型：spot/future")] = "spot",
    as_json: Annotated[bool, typer.Option("--json", help='输出机器可读 JSON（{"success": true, ...}）')] = False,
):
    """获取市场数据（综合接口）"""
    result = fetch_market_data(symbol, data_type, interval, limit, market_type)
    if as_json:
        _echo_json_from_str(result)
        return
    typer.echo(result)


if __name__ == "__main__":
    app()
