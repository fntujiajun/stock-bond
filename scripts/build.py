"""生成股债比价网页和完整快照。"""
import argparse
import datetime
import json
from pathlib import Path
import time

from snapshot import assign_revision, baselines, check_coverage, check_probe, statistics
from market import (
    BEIJING, ROLLING_WINDOW, PendingQuote, TransientFetchError, bond,
    shanghai_from_snapshot, stock_code, stock_sh,
)

ROOT = Path(__file__).resolve().parents[1]


def recent_match(data, probe):
    """只在新发布后的短时间内跳过重复全量请求，之后再检查同日修订。"""
    age = time.time_ns() // 1_000_000 - data.get("revision", 0)
    if not 0 <= age < 6 * 3600_000 or data.get("schema") != 3 or len(probe) < 5:
        return False
    days = list(shanghai_from_snapshot(data))
    if sorted(probe) != days[-len(probe):]:
        return False
    return [round(probe[d], 1) for d in sorted(probe)] == data["s"][-len(probe):]


def build(root, published_url, scheduled=False):
    baseline = baselines(root, published_url)
    previous = max((p["updated"].replace("-", "") for p in baseline), default="")
    # Cover a long holiday as well as days missed by earlier runs.
    start = datetime.datetime.now(BEIJING).date() - datetime.timedelta(days=35)
    probe = stock_code("H00300", start=start.strftime("%Y%m%d"))
    if (scheduled and published_url and len(baseline) == 1
            and (root / "market.json").is_file() and (root / "index.html").is_file()
            and recent_match(baseline[0], probe)):
        print(f"Latest equity day {previous} matches recent publication. Verifying public files.")
        return None
    stocks = check_probe(probe, stock_code("H00300"), previous)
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
    shanghai = stock_sh(
        cached=historical,
        target_date=max(stocks), required_dates=output_days,
    )
    days = check_coverage(stocks, bonds, shanghai, previous, historical)
    payload = statistics(days, stocks, bonds, shanghai)
    assign_revision(payload, baseline)
    return payload


def write_site(payload, output):
    serialized = json.dumps(payload, separators=(",", ":"), allow_nan=False)
    template = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    html = template.replace("__DATA__", serialized)
    output.mkdir(parents=True, exist_ok=True)
    for name, text in (("index.html", html), ("market.json", serialized)):
        (output / name).write_bytes(text.encode("utf-8"))


def run(root, output, published_url, allow_pending=False, scheduled=False):
    try:
        snapshot = build(root, published_url, scheduled)
    except TransientFetchError as error:
        if not scheduled:
            raise
        output.mkdir(parents=True, exist_ok=True)
        (output / "retry.txt").write_text("network", encoding="ascii")
        print(f"::warning::{error}，本机未生成新快照")
        return
    except PendingQuote as error:
        if not allow_pending or error.day != datetime.datetime.now(BEIJING).strftime("%Y%m%d"):
            raise
        output.mkdir(parents=True, exist_ok=True)
        (output / "pending.txt").write_text(error.day, encoding="ascii")
        print(f"::notice::{error}，等待下次定时检查")
        return
    if snapshot is None:
        output.mkdir(parents=True, exist_ok=True)
        (output / "current.txt").write_text("verify", encoding="ascii")
        return
    write_site(snapshot, output)
    print("validated:", snapshot["updated"], len(snapshot["d"]), snapshot["now"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT)
    parser.add_argument("--published-url", help="已发布的 GitHub Pages 首页地址")
    parser.add_argument("--allow-pending", action="store_true", help="当天行情未齐时等待下一轮检查")
    parser.add_argument("--scheduled", action="store_true", help="启用定时检查的去重和网络重试策略")
    args = parser.parse_args()
    run(ROOT, args.output_dir, args.published_url, args.allow_pending, args.scheduled)
