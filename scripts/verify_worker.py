# -*- coding: utf-8 -*-
"""读取股债比价所用的官方指数行情。"""
import datetime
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
        return e.code, b""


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
    u = f"{CSI}?indexCode={code}&startDate={start}&endDate={end}"
    tag = label or code
    headers = {"Referer": "https://www.csindex.com.cn/", "Accept": "application/json"}
    for attempt in range(1, 4):
        try:
            status, body = call(u, extra=headers)
        except OSError as error:
            if attempt == 3:
                raise OSError(f"中证 {tag} 三次请求均未成功") from error
            print(f"[csindex {tag}] attempt {attempt}/3: {error}", flush=True)
        else:
            if status == 200:
                break
            if status not in {408, 429, 500, 502, 503, 504} or attempt == 3:
                raise ValueError(f"中证 {tag} 请求失败（HTTP {status}）")
            print(f"[csindex {tag}] attempt {attempt}/3: HTTP {status}", flush=True)
        time.sleep(2 * attempt)
    print(f"[csindex {tag}] http={status} bytes={len(body)}")
    records = json.loads(body).get("data")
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
        if close is not None:
            result[day] = close
    if not result:
        raise ValueError(f"中证 {tag} 未返回有效行情")
    print(f"[csindex {tag}] rows={len(result)} first={min(result)} last={max(result)}")
    return result


def stock():
    """沪深300全收益（H00300）"""
    return stock_code("H00300", "H00300")


def stock_sh():
    """上证综指（000001）"""
    return stock_code("000001", "上证")


def bond(required_date=None):
    """读取中债-新综合财富总值（CBA00101），必要时切换官方域名。"""
    errors = []
    for attempt, host in enumerate(BOND_HOSTS * 2):
        if attempt == len(BOND_HOSTS):
            time.sleep(4)
        try:
            status, body = call(f"https://{host}{BOND_PATH}", method="POST", extra={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "Referer": f"https://{host}/cbweb-mn/indices/single_index_query",
            })
            if status != 200:
                raise ValueError(f"HTTP {status}")
            payload = json.loads(body)
            raw = payload.get("CFZS_00") if isinstance(payload, dict) else None
            if not isinstance(raw, dict):
                raise ValueError("缺少财富总值序列 CFZS_00")
            result = {}
            date_codes = set()
            today = latest_calendar_date()
            for stamp, value in raw.items():
                try:
                    day = ymd(int(stamp))
                except (ValueError, OSError, OverflowError):
                    continue
                close = positive_close(value)
                if close is not None and HISTORY_START <= day <= today:
                    result[stamp] = close
                    date_codes.add(day)
            if len(date_codes) < ROLLING_WINDOW:
                raise ValueError(f"有效交易日不足（{len(date_codes)}）")
            if required_date is not None and required_date not in date_codes:
                raise ValueError(f"缺少 {required_date} 的行情（最新 {max(date_codes)}）")
        except (OSError, ValueError, urllib.error.URLError) as exc:
            errors.append(f"{host}: {exc}")
            print(f"[chinabond] {errors[-1]}", flush=True)
            continue
        print(f"[chinabond] {host} rows={len(date_codes)} first={min(date_codes)} last={max(date_codes)}")
        return result
    raise ValueError("官方中债接口未返回可用数据：" + "；".join(errors))


def ymd(ts_ms):
    return datetime.datetime.fromtimestamp(ts_ms / 1000, BEIJING).strftime("%Y%m%d")


def compute(s, b):
    dates = sorted(k for k in s if k in b and s[k] is not None and b[k] is not None)
    print(f"[merge] common dates={len(dates)} {dates[0]}..{dates[-1]}")
    R = [s[k] / b[k] for k in dates]
    W, n = ROLLING_WINDOW, len(R)
    z = mean = sd = None
    ssum = qsum = 0.0
    for i in range(n):
        ssum += R[i]; qsum += R[i] * R[i]
        if i >= W:
            ssum -= R[i - W]; qsum -= R[i - W] * R[i - W]
        if i >= W - 1:
            mu = ssum / W
            v = max(qsum / W - mu * mu, 1e-12)
            sdv = math.sqrt(v)
            z = (R[i] - mu) / sdv
            mean, sd = mu, sdv
    r = R[-1]
    tb, ts = mean - 1.5 * sd, mean + 1.0 * sd
    cnt = sum(1 for k in range(n - W, n) if R[k] <= r)
    pct = cnt / min(W, n)
    print("\n==== 当前读数 ====")
    print(f"日期      {dates[-1]}")
    print(f"比价      {r:.6f}   (股 {s[dates[-1]]} / 债 {b[dates[-1]]})")
    print(f"均值/标准差 {mean:.6f} / {sd:.6f}")
    print(f"z 值      {z:+.2f}")
    print(f"距买入线   {(tb / r - 1) * 100:+.1f}%")
    print(f"距卖出线   {(ts / r - 1) * 100:+.1f}%")
    print(f"历史分位   {pct * 100:.0f}%")
    lo, hi = -2.5, 3.0
    print(f"仪表盘位置 {(z - lo) / (hi - lo) * 100:.0f}%")
    return z


if __name__ == "__main__":
    s = stock()
    b = bond(required_date=max(s))
    bm = {ymd(int(k)): v for k, v in b.items()}
    if len(set(s) & set(bm)) < ROLLING_WINDOW:
        raise SystemExit("可对齐的行情不足 500 个交易日")
    compute(s, bm)
