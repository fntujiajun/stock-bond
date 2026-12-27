"""A-share sessions. The last completed session does not depend on a quote service."""
import calendar
import datetime as dt
from functools import lru_cache
import json

from market import BEIJING, TRANSIENT_HTTP, PendingQuote, TransientFetchError, call

# Shanghai Stock Exchange closures, inclusive. Weekends are never make-up sessions.
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20261223_10841920.shtml
CLOSURES = {
    2026: ((101, 103), (215, 223), (404, 406), (501, 505), (619, 621), (925, 927), (1001, 1007)),
    2027: ((101, 103), (205, 213), (403, 405), (501, 505), (609, 609), (915, 915), (1001, 1007)),
}
SZSE = "https://www.szse.cn/api/report/exchange/onepersistenthour/monthList?month="


def month_dates(year, month):
    return [dt.date(year, month, i) for i in range(1, calendar.monthrange(year, month)[1] + 1)]


def parse_sessions(body, year, month):
    data = json.loads(body)
    rows = data.get("data") if isinstance(data, dict) else None
    dates = month_dates(year, month)
    if not isinstance(rows, list) or len(rows) != len(dates):
        raise ValueError("深交所交易日历不完整")
    opened = set()
    for date, row in zip(dates, rows):
        if (not isinstance(row, dict) or row.get("jyrq") != date.isoformat()
                or row.get("jybz") not in ("0", "1")):
            raise ValueError("深交所日历的日期或交易标记无效")
        if row["jybz"] == "1":
            if date.weekday() >= 5:
                raise ValueError("深交所日历把周末标成交易日")
            opened.add(date)
    if len(opened) < 10:
        raise ValueError("深交所日历当月开市天数异常")
    return frozenset(opened)


@lru_cache(maxsize=36)
def sessions(year, month):
    # Known years need no extra overseas request. Future years use the exchange API.
    if year in CLOSURES:
        return frozenset(day for day in month_dates(year, month)
                         if day.weekday() < 5 and not any(
                             a <= day.month * 100 + day.day <= b for a, b in CLOSURES[year]))
    url = SZSE + f"{year}-{month:02d}"
    for attempt in range(2):
        try:
            status, body = call(url, extra={"Referer": "https://www.szse.cn/"}, timeout=10)
        except OSError as exc:
            if attempt:
                raise TransientFetchError("无法读取深交所日历") from exc
            continue
        if status == 200:
            return parse_sessions(body, year, month)
        if status not in TRANSIENT_HTTP:
            raise ValueError(f"深交所日历 HTTP {status}")
    raise TransientFetchError("交易日历暂不可用")


def last_session(now=None):
    local = (now or dt.datetime.now(BEIJING)).astimezone(BEIJING)
    day = local.date()
    if local.hour < 15:
        day -= dt.timedelta(days=1)
    for _ in range(31):
        if day in sessions(day.year, day.month):
            return day.strftime("%Y%m%d")
        day -= dt.timedelta(days=1)
    raise ValueError("最近一个月找不到开市日")


def verify_new_days(previous, target, stocks):
    """Catch gaps even when CSI and Shanghai both return the same stale calendar."""
    end = max(stocks)
    if end < target:
        raise PendingQuote("沪深300全收益", target)
    if end > target:
        raise ValueError(f"股指末日 {end} 晚于最近收盘日 {target}")
    if not previous or previous >= end:
        return
    day = dt.date.fromisoformat(previous) + dt.timedelta(days=1)
    stop = dt.date.fromisoformat(end)
    while day <= stop:
        s = day.strftime("%Y%m%d")
        if (s in stocks) != (day in sessions(day.year, day.month)):
            raise ValueError(f"新增股指日期与交易日历不一致：{s}")
        day += dt.timedelta(days=1)
