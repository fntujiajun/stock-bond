"""Disposable runner cache. Never put this file in the public Pages artifact."""
import datetime as dt
import json

from market import MAX_BODY_SIZE, ROLLING_WINDOW, positive_close
from snapshot import statistics


def save(path, days, stocks, bonds, shanghai):
    if path is None:
        return
    rows = [[d, stocks[d], bonds[d], shanghai.get(d)] for d in days]
    try:
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(rows, separators=(",", ":"), allow_nan=False), encoding="ascii")
    except OSError as exc:
        print(f"::warning::本轮无法保存可选行情缓存：{exc}")


def restore(path, baseline):
    if path is None or not path.is_file() or len(baseline) != 1:
        return None
    snap = baseline[0]
    try:
        if path.stat().st_size > MAX_BODY_SIZE:
            return None
        rows = json.loads(path.read_bytes())
        if not isinstance(rows, list) or len(rows) != len(snap["d"]) + ROLLING_WINDOW - 1:
            return None
        stocks, bonds, shanghai = {}, {}, {}
        prev = ""
        for i, (day, equity, debt, sh) in enumerate(rows):
            if (not isinstance(day, str) or len(day) != 8 or day <= prev or
                    dt.date.fromisoformat(day).strftime("%Y%m%d") != day):
                return None
            prev = day
            if positive_close(equity) is None or positive_close(debt) is None:
                return None
            stocks[day], bonds[day] = float(equity), float(debt)
            if i >= ROLLING_WINDOW - 1:
                if positive_close(sh) is None:
                    return None
                shanghai[day] = float(sh)
        # Recompute every historical indicator before trusting any stored quote.
        expected = {k: v for k, v in snap.items() if k != "revision"}
        if statistics(list(stocks), stocks, bonds, shanghai) != expected:
            print("历史缓存复算结果不一致，改为全量抓取")
            return None
        return stocks, bonds, shanghai
    except (OSError, TypeError, ValueError, KeyError, OverflowError, ArithmeticError):
        print("历史缓存不可用，改为全量抓取")
        return None


def combine(history, recent, target):
    """Only extend an exact matching suffix with at least five common sessions."""
    if not history or not recent or max(recent) != target:
        return None
    first, last = min(recent), max(history)
    overlap = {k: v for k, v in recent.items() if k <= last}
    if len(overlap) < 5 or overlap != {k: v for k, v in history.items() if k >= first}:
        return None
    return history | recent
