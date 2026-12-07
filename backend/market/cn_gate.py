"""A 股回测数据准备门禁：交易日历覆盖、完整性、公司行为检测。

门禁原则（spec FR-4/FR-5）：缺失交易日、日历未覆盖、公司行为存在或
无法验证，一律在执行交易前失败并给出可读原因；绝不把除权缺口当行情亏损，
也不把“未查询”当成“无事件”。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pandas as pd

CORPORATE_ACTION_SOURCE = "akshare_stock_history_dividend_detail"
# 新浪分红接口契约列（Task 1 冻结样本）
CORPORATE_ACTION_COLUMNS = ("公告日期", "送股", "转增", "派息", "除权除息日")
# 配股是另一张表；配股方案/除权日缺失时同样无法证明区间内无公司行为。
RIGHTS_ISSUE_COLUMNS = ("公告日期", "配股方案", "除权日")
# 巨潮股本变动表：用“变动日期”判断生效区间，“变动原因”识别送转/拆并股。
SHARE_CHANGE_COLUMNS = ("公告日期", "变动日期", "变动原因")
SHARE_CHANGE_SOURCE = "akshare_stock_share_change_cninfo"
# provider 固定从 2000-01-01 查询巨潮股本变动；早于该日期的请求没有来源覆盖证明。
SHARE_CHANGE_COVERAGE_START = "2000-01-01"
SHARE_CHANGE_KEYWORDS = ("送股", "转增", "拆股", "缩股", "并股", "股份分拆", "股本拆分")


class CnDataGateError(ValueError):
    """回测数据准备门禁失败：带 ID/区间/原因的明确错误。"""


class CnTradingCalendar:
    """XSHG/XSHE 交易日历（新浪源，按 YYYY-MM-DD 字符串存储）。"""

    def __init__(self, trade_dates: list[str] | set[str]):
        dates = sorted({str(day).strip()[:10] for day in trade_dates if str(day).strip()})
        if not dates:
            raise CnDataGateError("交易日历为空，无法校验覆盖")
        self._dates = dates
        self.first = dates[0]
        self.last = dates[-1]

    def __contains__(self, day: str) -> bool:
        return str(day).strip()[:10] in set(self._dates)

    def covers(self, start: str, end: str) -> bool:
        """区间端点是否都在日历覆盖范围内（含未来日期上限）。"""
        return start >= self.first and end <= self.last

    def trade_days_between(self, start: str, end: str) -> list[str]:
        return [day for day in self._dates if start <= day <= end]


def load_cn_trading_calendar(trade_dates: list[str] | set[str]) -> CnTradingCalendar:
    """从交易日列表构造日历（在线抓取或冻结样本共用）。"""
    return CnTradingCalendar(trade_dates)


def check_trading_day_completeness(
    calendar: CnTradingCalendar,
    start: str,
    end: str,
    observed: list[str] | set[str],
) -> None:
    """校验 [start, end] 内每个应有交易日都有数据。

    Raises:
        CnDataGateError: 日历未覆盖区间、重复 bar、或存在缺失交易日。
        停牌造成的缺 bar 首轮不猜测原因，统一按缺失拒绝。
    """
    start = _strict_cn_date(start, field="回测开始日", raw_symbol="A 股")
    end = _strict_cn_date(end, field="回测结束日", raw_symbol="A 股")
    if start > end:
        raise CnDataGateError(f"回测开始日 {start} 不能晚于结束日 {end}")
    if not calendar.covers(start, end):
        raise CnDataGateError(f"交易日历未覆盖请求区间 {start} ~ {end}（可用范围 {calendar.first} ~ {calendar.last}）")
    observed_days = [str(day)[:10] for day in observed]
    if len(observed_days) != len(set(observed_days)):
        raise CnDataGateError("同一交易日存在重复 bar，不能静默去重后当作完整数据")
    observed_set = set(observed_days)
    extra = [day for day in observed_days if not (start <= day <= end) or day not in calendar]
    if extra:
        raise CnDataGateError(f"存在请求区间外或非交易日的 bar: {', '.join(sorted(set(extra))[:20])}")
    missing = [day for day in calendar.trade_days_between(start, end) if day not in observed_set]
    if missing:
        raise CnDataGateError(
            f"缺少交易日数据（含停牌等无法证明完整的情况）: {', '.join(missing[:20])}"
            + (f" 等 {len(missing)} 个交易日" if len(missing) > 20 else "")
        )


@dataclass(frozen=True, slots=True)
class CorporateActionCheck:
    """公司行为门禁结果。只有 status=none_detected 才允许回测。"""

    status: str  # none_detected（发现事件/无法验证时直接抛错，不返回其它状态）
    source: str
    coverage_start: str | None
    coverage_end: str | None


def _strict_cn_date(value: Any, *, field: str, raw_symbol: str) -> str:
    """公司行为日期只接受完整、真实的 ISO 日历日。

    不能用 ``str(value)[:10]``：``2025/07/16``、``20250716`` 和
    ``not-a-date`` 会在字符串区间比较中静默落到区间外，造成 fail-open。
    pandas Timestamp/datetime 可接受；其余值必须是 YYYY-MM-DD。
    """
    if value is None or pd.isna(value):
        raise CnDataGateError(f"{raw_symbol} 存在缺少{field}的公司行为记录，无法验证覆盖/事件日期")
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    # AKShare 冻结样本可能是 ``2026-07-10T00:00:00.000``，API 配置常用
    # ``2025-12-01 00:00:00``；两者都按 ISO datetime 解析日期部分。
    # 不接受斜杠、8 位紧凑日期或自然语言。
    date_separator = "T" if "T" in text else " " if " " in text else None
    date_text = text.split(date_separator, 1)[0] if date_separator else text
    try:
        parsed = datetime.strptime(date_text, "%Y-%m-%d")
        if date_separator:
            datetime.fromisoformat(text)
    except ValueError as exc:
        raise CnDataGateError(
            f"{raw_symbol} 公司行为记录的 {field} 不是合法 ISO 日期: {value!r}；无法验证事件是否落在回测区间"
        ) from exc
    if parsed.strftime("%Y-%m-%d") != date_text:
        raise CnDataGateError(f"{raw_symbol} 公司行为记录的 {field} 必须为 ISO YYYY-MM-DD: {value!r}")
    return date_text


def _event_number(value, *, raw_symbol: str, event_date: str, field: str) -> float:
    """事件数值必须可解析且非 NaN；缺失不能被当成 0（否则会漏报分红）。"""
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise CnDataGateError(
            f"{raw_symbol} 公司行为记录 {event_date} 的 {field} 缺失/非法，无法验证是否发生事件"
        ) from exc
    if not pd.notna(number) or number < 0 or number == float("-inf"):
        raise CnDataGateError(
            f"{raw_symbol} 公司行为记录 {event_date} 的 {field} 为 NaN/负数/-Inf，无法验证是否发生事件"
        )
    return number


def check_corporate_actions(
    records: pd.DataFrame,
    raw_symbol: str,
    start: str,
    end: str,
    rights_issue_records: pd.DataFrame | None = None,
    share_change_records: pd.DataFrame | None = None,
    *,
    queried_through: str | None = None,
) -> CorporateActionCheck:
    """检测分红/送转/配股/股本变动；发现事件、缺值或覆盖不足即拒绝。

    ``queried_through`` 是本次查询实际覆盖到的日期（通常为查询当天），
    不是最后一条历史公告日——长期不分红的公司最后公告日可能远早于请求
    结束日。未显式传入时沿用最后公告日，供冻结样本离线测试保守校验。
    分红空表按“无法验证”拒绝；配股空表表示该来源明确无配股记录，但缺列
    或根本没有执行配股查询仍拒绝。
    """
    start = _strict_cn_date(start, field="回测开始日", raw_symbol=raw_symbol)
    end = _strict_cn_date(end, field="回测结束日", raw_symbol=raw_symbol)
    missing = [column for column in CORPORATE_ACTION_COLUMNS if column not in records.columns]
    if missing:
        raise CnDataGateError(f"公司行为数据缺少列: {missing}（无法验证分红/送转）")
    if records.empty:
        raise CnDataGateError(f"公司行为查询返回空数据，无法验证 {raw_symbol} 的分红/送转")

    standard = records.rename(
        columns={
            "公告日期": "announce_date",
            "除权除息日": "ex_date",
            "送股": "bonus_shares",
            "转增": "transfer_shares",
            "派息": "cash_dividend",
        }
    )
    announcement_dates = [
        _strict_cn_date(day, field="公告日期", raw_symbol=raw_symbol)
        for day in standard["announce_date"].tolist()
        if day is not None and not pd.isna(day) and str(day).strip()
    ]
    if not announcement_dates:
        raise CnDataGateError(f"{raw_symbol} 公司行为记录缺少有效公告日期，无法验证覆盖区间")
    coverage_start = min(announcement_dates)
    # 有真实查询日期时，终点表示“截至该日的完整历史查询”；否则只能
    # 保守使用最后一条公告日（冻结样本/调用方未提供查询时间）。
    coverage_end = (
        _strict_cn_date(queried_through, field="查询覆盖日", raw_symbol=raw_symbol)
        if queried_through
        else max(announcement_dates)
    )
    if end > coverage_end:
        raise CnDataGateError(f"公司行为数据只覆盖到公告日 {coverage_end}，无法验证完整请求区间 {start} ~ {end}")
    if start < coverage_start:
        raise CnDataGateError(f"公司行为数据最早只覆盖到公告日 {coverage_start}，无法验证更早区间的分红/送转")

    for row in standard.itertuples(index=False):
        ex_date = _strict_cn_date(row.ex_date, field="除权除息日", raw_symbol=raw_symbol)
        if not (start <= ex_date <= end):
            continue
        bonus = _event_number(row.bonus_shares, raw_symbol=raw_symbol, event_date=ex_date, field="送股")
        transfer = _event_number(row.transfer_shares, raw_symbol=raw_symbol, event_date=ex_date, field="转增")
        dividend = _event_number(row.cash_dividend, raw_symbol=raw_symbol, event_date=ex_date, field="派息")
        if bonus > 0 or transfer > 0 or dividend > 0:
            raise CnDataGateError(
                f"{raw_symbol} 在回测区间内存在公司行为（除权除息日 {ex_date}，"
                f"送股 {bonus} / 转增 {transfer} / 派息 {dividend}）；"
                "当前版本不处理除权除息，请选择不含事件日期的时间窗口"
            )

    if rights_issue_records is None:
        raise CnDataGateError(f"{raw_symbol} 未提供配股查询结果，无法完整验证公司行为")
    rights_missing = [column for column in RIGHTS_ISSUE_COLUMNS if column not in rights_issue_records.columns]
    if rights_missing:
        raise CnDataGateError(f"配股数据缺少列: {rights_missing}（无法验证配股）")
    rights = rights_issue_records.rename(columns={"公告日期": "announce_date", "除权日": "ex_date"})
    if not rights.empty:
        rights_dates = [
            _strict_cn_date(day, field="配股公告日期", raw_symbol=raw_symbol)
            for day in rights["announce_date"].tolist()
            if day is not None and not pd.isna(day) and str(day).strip()
        ]
        if not rights_dates:
            raise CnDataGateError(f"{raw_symbol} 配股记录缺少有效公告日期，无法验证覆盖区间")
        if end > coverage_end:
            raise CnDataGateError(f"配股数据只覆盖到查询日 {coverage_end}，无法验证完整请求区间至 {end}")
        for row in rights.itertuples(index=False):
            ex_date = _strict_cn_date(row.ex_date, field="配股除权日", raw_symbol=raw_symbol)
            if start <= ex_date <= end:
                ratio = _event_number(row.配股方案, raw_symbol=raw_symbol, event_date=ex_date, field="配股方案")
                if ratio > 0:
                    raise CnDataGateError(
                        f"{raw_symbol} 在回测区间内存在配股（除权日 {ex_date}，方案 {ratio}）；"
                        "当前版本不处理配股，请选择不含事件日期的时间窗口"
                    )
    if share_change_records is None:
        raise CnDataGateError(f"{raw_symbol} 未提供股本变动查询结果，无法验证送转/拆并股")
    share_missing = [column for column in SHARE_CHANGE_COLUMNS if column not in share_change_records.columns]
    if share_missing:
        raise CnDataGateError(f"股本变动数据缺少列: {share_missing}（无法验证送转/拆并股）")
    if start < SHARE_CHANGE_COVERAGE_START:
        raise CnDataGateError(
            f"{raw_symbol} 回测开始日 {start} 早于股本变动来源覆盖起点 "
            f"{SHARE_CHANGE_COVERAGE_START}，无法验证该区间的送转/拆并股"
        )
    if not share_change_records.empty:
        for row in share_change_records.itertuples(index=False):
            change_date = _strict_cn_date(row.变动日期, field="股本变动日期", raw_symbol=raw_symbol)
            if not (start <= change_date <= end):
                continue
            reason_value = row.变动原因
            if reason_value is None or pd.isna(reason_value):
                raise CnDataGateError(
                    f"{raw_symbol} 股本变动记录 {change_date} 的变动原因缺失（NaN/NA），无法判断是否为送转/拆并股"
                )
            reason = str(reason_value).strip()
            if not reason:
                raise CnDataGateError(
                    f"{raw_symbol} 股本变动记录 {change_date} 的变动原因缺失（空字符串），无法判断是否为送转/拆并股"
                )
            if any(keyword in reason for keyword in SHARE_CHANGE_KEYWORDS):
                raise CnDataGateError(
                    f"{raw_symbol} 在回测区间内存在送转/拆并股（变动日期 {change_date}，原因 {reason}）；"
                    "当前版本不做股本调整，请选择不含事件日期的时间窗口"
                )

    return CorporateActionCheck(
        status="none_detected",
        source=CORPORATE_ACTION_SOURCE,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
    )


def parse_cn_date(value) -> str:
    """统一外部日期输入为严格 YYYY-MM-DD（辅助回测数据准备）。"""
    return _strict_cn_date(value, field="日期", raw_symbol="A 股")


def strict_cn_date(value, *, field: str = "日期", raw_symbol: str = "A 股") -> str:
    """公开 API：严格解析 ISO 日期并允许调用方自定义错误文案。

    schemas/engine_service/routes 需要在错误里区分「回测开始日/预检结束日」
    等定位信息，硬编码文案的 ``parse_cn_date`` 无法满足；统一从这里出口，
    避免外部模块直接依赖下划线私有实现。
    """
    return _strict_cn_date(value, field=field, raw_symbol=raw_symbol)


def validate_cn_date_format(value: str) -> None:
    """校验 YYYY-MM-DD 格式；非法抛 CnDataGateError。"""
    _strict_cn_date(value, field="日期", raw_symbol="A 股")
