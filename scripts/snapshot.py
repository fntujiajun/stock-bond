"""Checks shared by the offline regression tests and the Pages builder."""
import datetime
import http.client
import json
import math
from pathlib import Path
import time
import urllib.error
import urllib.request

from market import (MAX_BODY_SIZE, ROLLING_WINDOW, TRANSIENT_HTTP,
                    TransientFetchError, shanghai_from_snapshot)


def validate_snapshot(data):
    """发布前校验完整快照。舍入后恰在阈值上的 z 不能反推原始分类。"""
    days = shanghai_from_snapshot(data)
    n = len(days)
    if data.get("schema") != 3 or data["d"][0] != 0:
        raise ValueError("快照版本或日期起点错误")
    if data.get("from") != datetime.date.fromisoformat(next(iter(days))).strftime("%Y-%m"):
        raise ValueError("快照起始月份错误")
    revision = data.get("revision")
    if type(revision) is not int or not 0 < revision < 2**53:
        raise ValueError("快照版本号无效")

    def number(value):
        return type(value) in (int, float) and math.isfinite(value)

    for k in ("s", "u", "z", "r"):
        a = data.get(k)
        if not isinstance(a, list) or len(a) != n or any(
                not number(v) or (k != "z" and v <= 0) for v in a):
            raise ValueError(f"快照 {k} 行情无效")
    z, now, counts, events = (data.get(k) for k in ("z", "now", "counts", "buys"))
    if (not isinstance(now, dict) or any(not number(now.get(k)) for k in
            ("z", "mu", "sd", "pct", "toBuy", "toSell")) or now["z"] != z[-1]
            or now["mu"] <= 0 or now["sd"] <= 0 or not 0 <= now["pct"] <= 100):
        raise ValueError("快照当日摘要无效")
    zone = now.get("zone")
    if (zone not in ("low", "mid", "high")
            or (zone == "low" and z[-1] > -1.5) or (zone != "low" and z[-1] < -1.5)
            or (zone == "high" and z[-1] < 1) or (zone != "high" and z[-1] > 1)):
        raise ValueError("当日区间与 z 冲突")
    if not isinstance(counts, dict) or any(type(counts.get(k)) is not int for k in ("low", "high")):
        raise ValueError("快照历史计数无效")
    high = counts["high"] - int(zone == "high")
    if not sum(v > 1 for v in z[:-1]) <= high <= sum(v >= 1 for v in z[:-1]):
        raise ValueError("快照高位计数与行情矛盾")
    if not isinstance(events, list) or len(events) > counts["low"]:
        raise ValueError("快照低位事件数无效")
    previous = -2
    for item in events:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError("快照低位记录无效")
        i, v = item
        if (type(i) is not int or not previous + 1 < i < n or not number(v)
                or v > -1.5 or z[i] > -1.5 or abs(v - z[i]) > .00551 or (i and z[i-1] < -1.5)):
            raise ValueError("快照低位记录与行情矛盾")
        previous = i

    # 从一条进入记录到下一个明确的低位，中间的临界日必须连续处于低位。
    # 尾部临界日可以落在任一侧。只验证可行范围，不用舍入值改写记录。
    starts = {event[0] for event in events}
    minimum = maximum = 0
    uncounted = None
    for i, value in enumerate(z):
        if i in starts:
            uncounted = i
        if value > -1.5 or i + 1 in starts or (i == n - 1 and zone != "low"):
            uncounted = None
        if uncounted is not None:
            maximum += 1
        if value < -1.5 or i in starts or (i == n - 1 and zone == "low"):
            if uncounted is None:
                raise ValueError("快照低位记录有缺口")
            minimum += i - uncounted + 1
            uncounted = i + 1
    if not minimum <= counts["low"] <= maximum:
        raise ValueError("快照低位计数与记录矛盾")


def render_html(serialized):
    template = (Path(__file__).resolve().parents[1] / "templates" / "index.html").read_bytes()
    if template.count(b"__DATA__") != 1:
        raise ValueError("模板必须且只能包含一份快照")
    return template.replace(b"__DATA__", serialized.replace(b"<", b"\\u003c"))


def read_html(html):
    _, marker, body = html.partition("var D = ")
    if not marker:
        raise ValueError("首页缺少内嵌快照")
    return json.JSONDecoder().raw_decode(body)[0]


def read_public(url, filename):
    if not url.startswith("https://"):
        raise ValueError("已发布页面必须使用 HTTPS")
    path = "" if filename == "index.html" else filename
    request = urllib.request.Request(
        url.rstrip("/") + "/" + path + "?baseline=" + str(time.time_ns()),
        headers={"Cache-Control": "no-cache"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            raw = response.read(MAX_BODY_SIZE + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code not in TRANSIENT_HTTP:
            raise
        raise TransientFetchError(f"{filename} HTTP {exc.code}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise TransientFetchError(f"{filename} 暂时无法读取") from exc
    if len(raw) > MAX_BODY_SIZE:
        raise ValueError("已发布文件过大")
    return raw.decode("utf-8")


def baselines(root, published_url):
    """Respect the newest copy even when the CDN serves a mixed release."""
    unique = []
    for name in ("index.html", "market.json"):
        path = Path(root) / name
        sources = [path.read_text(encoding="utf-8")] if path.is_file() else []
        if published_url:
            sources.append(read_public(published_url, name))
        for body in sources:
            data = read_html(body) if name == "index.html" else json.loads(body)
            if data in unique:
                continue
            validate_snapshot(data)
            if any(d["updated"] == data["updated"] and d["revision"] == data["revision"] for d in unique):
                raise ValueError("同一日期、同一版本的快照内容不一致")
            unique.append(data)
    return unique


def check_probe(probe, stocks, previous):
    """只补全尚未发布的末尾交易日，历史缺口和价格冲突均拒绝。"""
    if not stocks or not probe:
        raise ValueError("沪深300全收益行情为空")
    end = max(stocks)
    if end < previous:
        raise ValueError(f"股指日期回退至 {end}，上次为 {previous}")
    overlap = probe.keys() & stocks.keys()
    if any(stocks[k] != probe[k] for k in overlap):
        raise ValueError("沪深300全收益近期和全量查询结果不一致")
    missing = probe.keys() - stocks.keys()
    if not missing:
        return stocks
    if min(missing) <= end:
        raise ValueError(f"全量行情存在内部缺口 {min(missing)}")
    if len(overlap) < 5 or end not in overlap or any(
        day not in probe for day in stocks if min(probe) <= day <= end
    ):
        raise ValueError("近期与全量行情的日期无法完整衔接")
    print(f"[H00300] 核对 {len(overlap)} 天，补齐 {sorted(missing)}", flush=True)
    return stocks | {day: probe[day] for day in missing}


def check_coverage(stocks, bonds, shanghai, previous, historical):
    days = sorted(stocks.keys() & bonds.keys())
    if len(days) < ROLLING_WINDOW or days[-1] != max(stocks):
        raise ValueError("共同交易日不足或最新中债收盘价缺失")
    output = set(days[ROLLING_WINDOW - 1:])
    # Older exchange calendars may differ. Protect all already published
    # dates and require every NEW equity day in all three official series.
    required = set(historical)
    if previous:
        required.update(day for day in stocks if day > previous)
        required.update(day for day in shanghai if day > previous)
    missing = (required - output) | (output - shanghai.keys())
    if missing:
        raise ValueError(f"行情缺少 {len(missing)} 个交易日，首日 {min(missing)}")
    return days


def statistics(days, stocks, bonds, shanghai):
    ratios = [stocks[k] / bonds[k] for k in days]
    window = ROLLING_WINDOW
    start = window - 1
    total = squares = 0.0
    values = []
    for i, ratio in enumerate(ratios):
        total += ratio
        squares += ratio * ratio
        if i >= window:
            old = ratios[i - window]
            total -= old
            squares -= old * old
        if i >= start:
            mu = total / window
            sd = math.sqrt(max(squares / window - mu * mu, 1e-12))
            values.append((ratio - mu) / sd)
    last = ratios[-1]
    dates = [datetime.datetime.strptime(k, "%Y%m%d").date() for k in days[start:]]
    return {
        "schema": 3,
        "updated": dates[-1].isoformat(),
        "from": dates[0].strftime("%Y-%m"),
        "d0": (dates[0] - datetime.date(1970, 1, 1)).days,
        "d": [(date - dates[0]).days for date in dates],
        "z": [round(z, 3) for z in values],
        "r": [round(r, 3) for r in ratios[start:]],
        "s": [round(stocks[k], 1) for k in days[start:]],
        "u": [round(shanghai[k], 1) for k in days[start:]],
        "now": {
            "z": round(values[-1], 3),
            "zone": "low" if values[-1] <= -1.5 else "high" if values[-1] >= 1 else "mid",
            "toBuy": round(((mu - 1.5 * sd) / last - 1) * 100, 1),
            "toSell": round(((mu + sd) / last - 1) * 100, 1),
            "pct": round(sum(r <= last for r in ratios[-window:]) / window * 100),
            "mu": round(mu, 6), "sd": round(sd, 6),
        },
        "counts": {"low": sum(z <= -1.5 for z in values),
                   "high": sum(z >= 1 for z in values)},
        "buys": [[i, round(z, 2)] for i, z in enumerate(values)
                 if z <= -1.5 and (i == 0 or values[i - 1] > -1.5)],
    }


def assign_revision(payload, baseline):
    # A rerun with identical values must produce byte-identical files.
    previous = max(baseline, key=lambda p: (p["updated"], p.get("revision", 0)), default={})
    revision = previous.get("revision", 0)
    if not revision or payload != {k: v for k, v in previous.items() if k != "revision"}:
        revision = max(revision + 1, time.time_ns() // 1_000_000)
    payload["revision"] = revision
