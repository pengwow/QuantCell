"""NYSE/NASDAQ 交易日历：pandas 规则日历（不新增依赖），America/New_York 夏令时感知。

日线完整性只需节假日+周末（半日市仍是交易日，有日线 bar）。
ponytail: 浮动节日（耶稣受难日）用 dateutil.easter（pandas 传递依赖）按年生成后
从交易日差集剔除——pandas Holiday 的 observance 签名跨版本不稳，备选更稳。
规则日历需按年维护，升级路径是接权威日历源。
"""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

import pandas as pd
from dateutil.easter import easter
from pandas.tseries.holiday import (
    AbstractHolidayCalendar,
    Holiday,
    USLaborDay,
    USMartinLutherKingJr,
    USMemorialDay,
    USPresidentsDay,
    USThanksgivingDay,
    nearest_workday,
)

US_TZ = ZoneInfo("America/New_York")


class NYSEHolidayCalendar(AbstractHolidayCalendar):
    rules = [
        Holiday("NewYear", month=1, day=1, observance=nearest_workday),
        USMartinLutherKingJr,
        USPresidentsDay,
        USMemorialDay,
        Holiday("Juneteenth", month=6, day=19, observance=nearest_workday, start_date=pd.Timestamp("2022-01-01")),
        Holiday("Independence", month=7, day=4, observance=nearest_workday),
        USLaborDay,
        USThanksgivingDay,
        Holiday("Christmas", month=12, day=25, observance=nearest_workday),
    ]


def _good_fridays(start: str, end: str) -> pd.DatetimeIndex:
    """区间覆盖年份的耶稣受难日（复活节前两天）；NYSE 休市但非联邦固定节日。"""
    years = range(pd.Timestamp(start).year, pd.Timestamp(end).year + 1)
    days = [pd.Timestamp(easter(year) - timedelta(days=2)) for year in years]
    return pd.DatetimeIndex(days)


def us_trade_days_between(start: str, end: str) -> list[str]:
    """[start,end] 内 NYSE 交易日（周一~周五 减 节假日 减 耶稣受难日），YYYY-MM-DD 升序。"""
    cal = NYSEHolidayCalendar()
    holidays = cal.holidays(start=pd.Timestamp(start), end=pd.Timestamp(end))
    bdays = pd.bdate_range(start=start, end=end)
    trade = bdays.difference(holidays).difference(_good_fridays(start, end))
    return [d.strftime("%Y-%m-%d") for d in trade]


def us_trading_date(timestamp_ns: int) -> str:
    """UTC 纳秒 → America/New_York 交易日（DST 感知）。"""
    return pd.Timestamp(timestamp_ns, unit="ns", tz="UTC").tz_convert(US_TZ).strftime("%Y-%m-%d")


def us_date_to_utc_ns(day: str) -> int:
    """交易日 YYYY-MM-DD → 该日 00:00 America/New_York 的 UTC 纳秒。"""
    return int(pd.Timestamp(day, tz=US_TZ).value)
