"""读取股债比价所用的官方指数行情。"""
import datetime
import http.client
import json
import math
import time
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
CSI = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
BOND_HOSTS = ("indices.chinabond.com.cn", "yield.chinabond.com.cn")
BOND_PATH = ("/cbweb-mn/indices/singleIndexQuery"
             "?indexid=8a8b2ca0332abed20134ea76d8885831&qxlxt=00&ltcslx=&zslxt=CFZS&lx=1&locale=")
BEIJING = datetime.timezone(datetime.timedelta(hours=8))
HISTORY_START = "20041231"
ROLLING_WINDOW = 500
MAX_BODY_SIZE = 12 * 1024 * 1024
TRANSIENT_HTTP = {408, 429, 500, 502, 503, 504}


class TransientFetchError(OSError):
    """官方行情暂时不可用，下一轮可重试。"""


class PendingQuote(ValueError):
    """行情格式正常，只有最新交易日还没有发布。"""

    def __init__(self, source, day):
        self.day = day
        super().__init__(f"{source} 尚未发布 {day} 的行情")


def call(url, method="GET", data=None, extra=None, timeout=20):
    h = {"User-Agent": UA}
    if extra:
        h.update(extra)
    req = urllib.request.Request(url, method=method, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(MAX_BODY_SIZE + 1)
            if len(body) > MAX_BODY_SIZE:
                raise ValueError("行情响应超出大小限制")
            return r.status, body
    except urllib.error.HTTPError as e:
        e.close()
        return e.code, b""
    except http.client.HTTPException as error:
        raise TransientFetchError("行情响应传输中断") from error


def latest_calendar_date():
    return datetime.datetime.now(BEIJING).strftime("%Y%m%d")


def positive_close(value):
    if isinstance(value, bool):
        return None
    try:
        close = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return close if math.isfinite(close) and close > 0 else None


def stock_code(code, label="", start=HISTORY_START):
    """按指数代码取日收盘价，返回 {YYYYMMDD: close}。"""
    end = latest_calendar_date()
    padding = datetime.timedelta(days=14)
    if start != HISTORY_START:
        # Keep the first requested day inside the returned range, too.
        left = datetime.date.fromisoformat(start) - padding
        data = _stock_range(code, label, left.strftime("%Y%m%d"), end)
        recent = {day: value for day, value in data.items() if day >= start}
        if not recent:
            raise ValueError(f"中证 {code} 缺少 {start} 以来的行情")
        return recent
    try:
        return _stock_range(code, label, start, end)
    except TransientFetchError:
        if code != "H00300":
            raise
    # The full response is ~1.9 MB. Smaller requests often still succeed
    # on runners that timed out while reading the large response.
    print("[csindex H00300] 全量请求超时，改为分段获取", flush=True)
    cursor = datetime.date.fromisoformat(start)
    stop = datetime.date.fromisoformat(end)
    result = {}
    while cursor <= stop:
        until = min(stop, cursor + datetime.timedelta(days=1460))
        # Avoid a tiny final query entirely inside a market holiday.
        if (stop - until).days < 35:
            until = stop
        # CSI may return a synthetic opening point or omit the final close
        # at a range boundary. Keep only interior rows at each internal seam.
        left = max(datetime.date.fromisoformat(start), cursor - padding)
        right = min(stop, until + padding)
        rows = _stock_range(code, label, left.strftime("%Y%m%d"), right.strftime("%Y%m%d"))
        first, last = cursor.strftime("%Y%m%d"), until.strftime("%Y%m%d")
        result.update((day, close) for day, close in rows.items() if first <= day <= last)
        cursor = until + datetime.timedelta(days=1)
    return result


def _stock_range(code, label, start, end):
    u = f"{CSI}?indexCode={code}&startDate={start}&endDate={end}"
    tag = label or code
    headers = {"Referer": "https://www.csindex.com.cn/", "Accept": "application/json"}
    for attempt in range(1, 4):
        try:
            status, body = call(u, extra=headers)
        except OSError as error:
            if attempt == 3:
                raise TransientFetchError(f"中证 {tag} 三次请求均未成功") from error
            print(f"[csindex {tag}] attempt {attempt}/3: {error}", flush=True)
        else:
            if status == 200:
                break
            if status not in TRANSIENT_HTTP:
                raise ValueError(f"中证 {tag} 请求失败（HTTP {status}）")
            if attempt == 3:
                raise TransientFetchError(f"中证 {tag} 请求失败（HTTP {status}）")
            print(f"[csindex {tag}] attempt {attempt}/3: HTTP {status}", flush=True)
        time.sleep(2 * attempt)
    print(f"[csindex {tag}] http={status} bytes={len(body)}")
    decoded = json.loads(body)
    records = decoded.get("data") if isinstance(decoded, dict) else None
    if not isinstance(records, list):
        raise ValueError(f"中证 {tag} 行情格式错误")
    result = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        day = str(row.get("tradeDate"))
        if len(day) != 8 or not day.isascii() or not day.isdigit() or not start <= day <= end:
            continue
        try:
            datetime.date(int(day[:4]), int(day[4:6]), int(day[6:]))
        except ValueError:
            continue
        close = positive_close(row.get("close"))
        if close is None:
            raise ValueError(f"中证 {tag} 在 {day} 缺少有效收盘价")
        if day in result and result[day] != close:
            raise ValueError(f"中证 {tag} 在 {day} 存在冲突记录")
        result[day] = close
    if not result:
        raise ValueError(f"中证 {tag} 未返回有效行情")
    print(f"[csindex {tag}] rows={len(result)} first={min(result)} last={max(result)}")
    return result


def shanghai_from_snapshot(payload):
    """从完整快照中恢复连续的上证历史，返回 {YYYYMMDD: close}。

    只接受每个输出交易日都有正值收盘价的已发布快照；任何缺口都视为
    “缓存不连续”，由调用方回退到原错误。
    """
    if not isinstance(payload, dict):
        raise ValueError("快照格式错误")
    try:
        d0 = payload["d0"]
        offsets = payload["d"]
        values = payload["u"]
        updated = payload["updated"]
    except KeyError as error:
        raise ValueError(f"快照缺少字段 {error.args[0]}") from error
    if isinstance(d0, bool) or not isinstance(d0, int):
        raise ValueError("快照 d0 无效")
    if not isinstance(offsets, list) or not isinstance(values, list):
        raise ValueError("快照 d/u 格式错误")
    if not offsets or len(offsets) != len(values):
        raise ValueError("快照 d/u 长度不一致")
    try:
        first_day = datetime.date(1970, 1, 1) + datetime.timedelta(days=d0)
    except (OverflowError, ValueError) as error:
        raise ValueError("快照 d0 超出范围") from error

    result = {}
    previous = None
    last_day = None
    for offset, value in zip(offsets, values):
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("快照日期偏移无效")
        try:
            day = (first_day + datetime.timedelta(days=offset)).strftime("%Y%m%d")
        except (OverflowError, ValueError) as error:
            raise ValueError("快照日期超出范围") from error
        if previous is not None and day <= previous:
            raise ValueError("快照日期未严格递增")
        close = positive_close(value)
        if close is None:
            raise ValueError(f"快照 {day} 缺少有效上证收盘价")
        result[day] = close
        previous = day
        last_day = day
    try:
        updated_day = datetime.date.fromisoformat(str(updated)).strftime("%Y%m%d")
    except (TypeError, ValueError) as error:
        raise ValueError("快照 updated 无效") from error
    if updated_day != last_day:
        raise ValueError("快照 updated 与最后一个交易日不一致")
    return result


def stock_sh(cached, target_date, required_dates):
    """全量响应不完整时，复用验证过的历史，向中证补查其余日期。"""
    required = set(required_dates) | {target_date}
    latest_missing = False
    try:
        result = stock_code("000001", "上证")
        missing = required - result.keys()
        if not missing:
            return result
        latest_missing = missing == {target_date} and max(result) < target_date
        raise TransientFetchError(f"上证缺少 {len(missing)} 天，首日 {min(missing)}")
    except TransientFetchError as error:
        if not cached:
            raise
        print(f"[上证] 使用已验证历史：{error}", flush=True)
    result = dict(cached)
    missing = required - result.keys()
    if missing:
        start = datetime.date.fromisoformat(min(missing)) - datetime.timedelta(days=21)
        recent = stock_code("000001", "上证近期", start=start.strftime("%Y%m%d"))
        if latest_missing and missing == {target_date} and max(recent) < target_date:
            raise PendingQuote("上证", target_date)
        result.update(recent)
    missing = required - result.keys()
    if missing:
        raise ValueError(f"上证仍缺少 {len(missing)} 个交易日，首日 {min(missing)}")
    return result


def bond(required_dates):
    """读取中债-新综合财富总值（CBA00101），必要时切换官方域名。"""
    errors = []
    pending = 0
    transient = 0
    for attempt, host in enumerate(BOND_HOSTS * 2):
        if attempt == len(BOND_HOSTS):
            time.sleep(4)
        try:
            status, body = call(f"https://{host}{BOND_PATH}", method="POST", extra={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "Referer": f"https://{host}/cbweb-mn/indices/single_index_query",
            })
            if status in TRANSIENT_HTTP:
                raise TransientFetchError(f"HTTP {status}")
            if status != 200:
                raise ValueError(f"HTTP {status}")
            payload = json.loads(body)
            raw = payload.get("CFZS_00") if isinstance(payload, dict) else None
            if not isinstance(raw, dict):
                raise ValueError("缺少财富总值序列 CFZS_00")
            result = {}
            today = latest_calendar_date()
            for stamp, value in raw.items():
                try:
                    day = ymd(int(stamp))
                except (ValueError, OSError, OverflowError):
                    continue
                close = positive_close(value)
                if close is None and day in required_dates:
                    raise ValueError(f"中债 {day} 收盘价无效")
                if close is not None and HISTORY_START <= day <= today:
                    if day in result and result[day] != close:
                        raise ValueError(f"中债 {day} 存在冲突记录")
                    result[day] = close
            if len(result) < ROLLING_WINDOW:
                raise ValueError(f"有效交易日不足（{len(result)}）")
            missing = set(required_dates) - result.keys()
            if missing:
                if missing == {max(required_dates)} and max(result) < max(required_dates):
                    pending += 1
                raise ValueError(f"中债缺少 {len(missing)} 个交易日，首日 {min(missing)}")
        except (OSError, ValueError) as exc:
            if isinstance(exc, OSError):
                transient += 1
            errors.append(f"{host}: {exc}")
            print(f"[chinabond] {errors[-1]}", flush=True)
            continue
        print(f"[chinabond] {host} rows={len(result)} first={min(result)} last={max(result)}")
        return result
    if pending and pending + transient == len(errors):
        raise PendingQuote("中债", max(required_dates))
    if transient == len(errors):
        raise TransientFetchError("两个中债域名重试后均暂时不可用")
    raise ValueError("官方中债接口未返回可用数据：" + "；".join(errors))


def ymd(ts_ms):
    return datetime.datetime.fromtimestamp(ts_ms / 1000, BEIJING).strftime("%Y%m%d")
