"""生成网页。每轮只写完整快照或一份可解释的检查结果。"""
import argparse
import datetime
import json
from pathlib import Path

import history
from market import (
    BEIJING, ROLLING_WINDOW, PendingQuote, TransientFetchError, bond,
    shanghai_from_snapshot, stock_code, stock_sh,
)
from sessions import last_session, verify_new_days
from snapshot import assign_revision, baselines, check_coverage, check_probe, statistics, validate_snapshot

ROOT = Path(__file__).resolve().parents[1]


def recorded_through(root, target):
    if not target or not all((root / f).is_file() for f in ("index.html", "market.json")):
        return False
    items = baselines(root, None)
    if len(items) != 1:
        return False
    validate_snapshot(items[0])
    return items[0]["updated"].replace("-", "") == target


def build(root, published_url, scheduled=False, *, target=None, cache=None, full=False):
    baseline = baselines(root, published_url)
    if target is None and (scheduled or published_url):
        target = last_session()
    previous = max((p["updated"].replace("-", "") for p in baseline), default="")
    if target and previous > target:
        raise ValueError(f"快照 {previous} 晚于最近收盘日 {target}，拒绝覆盖")
    start = (datetime.datetime.now(BEIJING).date() - datetime.timedelta(days=35)).strftime("%Y%m%d")
    probe = stock_code("H00300", start=start)
    fast = scheduled and not full and len(baseline) == 1
    prior = history.restore(cache, baseline) if fast else None
    stocks = history.combine(prior[0], probe, target) if prior else None
    if stocks is None:
        stocks = check_probe(probe, stock_code("H00300"), previous)
    else:
        print("Reused validated raw equity history; verified recent official closes.")
    if target:
        verify_new_days(previous, target, stocks)
    historical = {}
    for data in sorted(baseline, key=lambda v: (v["updated"], v.get("revision", 0))):
        historical.update(shanghai_from_snapshot(data))
    required = {day for day in stocks if previous and day > previous}
    try:
        bonds = bond(required | historical.keys() | {max(stocks)})
    except PendingQuote as error:
        if error.day <= previous:
            raise ValueError(f"中债已发布历史缺少 {error.day}") from error
        raise
    output_days = sorted(stocks.keys() & bonds.keys())[ROLLING_WINDOW - 1:]
    shanghai = None
    if prior:
        try:
            shanghai = history.combine(prior[2], stock_code("000001", "上证近期", start=start), target)
        except TransientFetchError:
            print("近期上证不可用，切换为全量核对")
    if shanghai is None:
        shanghai = stock_sh(cached=historical, target_date=max(stocks), required_dates=output_days)
    days = check_coverage(stocks, bonds, shanghai, previous, historical)
    payload = statistics(days, stocks, bonds, shanghai)
    assign_revision(payload, baseline)
    validate_snapshot(payload)
    history.save(cache, days, stocks, bonds, shanghai)
    return payload


def write_site(payload, output):
    serialized = json.dumps(payload, separators=(",", ":"), allow_nan=False)
    template = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    if template.count("__DATA__") != 1:
        raise ValueError("模板必须且只能包含一份快照")
    html = template.replace("__DATA__", serialized)
    output.mkdir(parents=True, exist_ok=True)
    for name, text in (("index.html", html), ("market.json", serialized)):
        (output / name).write_bytes(text.encode("utf-8"))


def run(root, output, published_url, allow_pending=False, scheduled=False, *, cache=None, full=False, runner=False):
    def marker(name, value):
        output.mkdir(parents=True, exist_ok=True)
        (output / name).write_text(value, encoding="ascii")

    target = None
    try:
        if scheduled or published_url:
            target = last_session()
            print(f"Expected close: {target}")
        snapshot = build(root, published_url, scheduled, target=target, cache=cache, full=full)
    except (TransientFetchError, PendingQuote) as error:
        pending = isinstance(error, PendingQuote)
        if pending and error.day != target:
            raise
        if not pending and scheduled and published_url and recorded_through(root, target):
            marker("current.txt", target)
            print(f"::warning::{error}，必须再次验证已发布的 {target} 页面")
        elif scheduled and allow_pending:
            marker("pending.txt" if pending else "retry.txt", target or "calendar")
            print(f"::notice::{error}，等待后续检查")
        elif runner:
            marker("unavailable.txt", target or "calendar")
            print(f"::warning::{error}，本机无结果，必须由另一台构建机提供完整校验")
        else:
            raise
        return
    write_site(snapshot, output)
    print("validated:", snapshot["updated"], len(snapshot["d"]), snapshot["now"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT)
    parser.add_argument("--published-url", help="已发布的 GitHub Pages 首页地址")
    parser.add_argument("--allow-pending", action="store_true", help="非末轮定时任务允许暂缺行情")
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--runner", action="store_true", help="矩阵构建专用，交给发布阶段汇总网络异常")
    parser.add_argument("--full", action="store_true", help="不复用行情缓存，执行全量核对")
    parser.add_argument("--cache", type=Path, help="可丢弃的官方行情缓存，不能放在发布目录")
    args = parser.parse_args()
    if args.runner and args.output_dir.resolve() == ROOT:
        parser.error("矩阵构建必须指定独立输出目录")
    if args.allow_pending and not args.scheduled:
        parser.error("--allow-pending 仅用于定时任务")
    if args.cache and args.cache.resolve().is_relative_to(args.output_dir.resolve()):
        parser.error("行情缓存不能放在发布目录")
    run(ROOT, args.output_dir, args.published_url, args.allow_pending, args.scheduled,
        cache=args.cache, full=args.full, runner=args.runner)
