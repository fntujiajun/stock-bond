"""Checks shared by the offline regression tests and the Pages builder."""
import datetime
import json
import math
from pathlib import Path
import time
import urllib.request

from market import MAX_BODY_SIZE, ROLLING_WINDOW


def read_html(html):
    _, marker, body = html.partition("var D = ")
    if not marker:
        raise ValueError("首页缺少内嵌快照")
    return json.JSONDecoder().raw_decode(body)[0]


def baselines(root, published_url):
    result = []
    for name in ("index.html", "market.json"):
        path = Path(root) / name
        if path.exists():
            body = path.read_text(encoding="utf-8")
            result.append(read_html(body) if name == "index.html" else json.loads(body))
    if published_url:
        if not published_url.startswith("https://"):
            raise ValueError("已发布页面必须使用 HTTPS")
        request = urllib.request.Request(
            published_url + "?baseline=" + str(time.time_ns()),
            headers={"Cache-Control": "no-cache"},
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(MAX_BODY_SIZE + 1)
        if len(raw) > MAX_BODY_SIZE:
            raise ValueError("已发布页面过大")
        result.append(read_html(raw.decode("utf-8")))
    unique = []
    for data in result:
        if data in unique:
            continue
        size = len(data["d"])
        if any(len(data[k]) != size for k in ("s", "z", "r")):
            raise ValueError("历史行情数组长度不一致")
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
