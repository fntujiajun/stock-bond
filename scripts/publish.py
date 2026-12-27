"""Select validated outputs and check what readers receive from GitHub Pages."""
import datetime
import http.client
import json
import os
from pathlib import Path
import sys
import time
from urllib.request import Request, urlopen

from snapshot import render_html, validate_snapshot

FILES = ("index.html", "market.json")
SITE = Path("_site")


def report(message):
    print(f"::warning::{message}")
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print(message, file=summary)


def paired(folder):
    serialized = (folder / "market.json").read_bytes()
    data = json.loads(serialized)
    if (folder / "index.html").read_bytes() != render_html(serialized):
        raise ValueError("候选网页不完整或与快照、模板不一致")
    validate_snapshot(data)
    return data


def select(root):
    candidates, current_days, waiting, retries, unavailable = [], [], [], [], []
    for folder in root.glob("market-snapshot-*"):
        names = {f.name for f in folder.iterdir()}
        if names == set(FILES):
            data = paired(folder)
            candidates.append((data["updated"], folder, data))
            continue
        for marker, output in (("current.txt", current_days), ("pending.txt", waiting),
                               ("retry.txt", retries), ("unavailable.txt", unavailable)):
            if names == {marker}:
                value = (folder / marker).read_text(encoding="ascii")
                if value != "calendar" or marker in ("current.txt", "pending.txt"):
                    if datetime.date.fromisoformat(value).strftime("%Y%m%d") != value:
                        raise ValueError("构建机交易日格式错误")
                output.append(value)
                break
        else:
            raise ValueError("候选目录混有无关文件或缺少发布文件")
    targets = {s for s in current_days + waiting + retries + unavailable if s != "calendar"}
    if len(targets) > 1:
        raise ValueError("构建机目标交易日不一致")
    if unavailable:
        report("有构建机无法取得完整行情，本轮仅接受其他机器独立验证的结果。")
    if not candidates:
        if current_days:
            if waiting:
                report("另一台构建机行情尚未齐全，将逐字节核对已发布内容。")
            return Path(".")
        if len(retries) + len(waiting) == 2:
            report("本轮未发布。行情未齐或暂时不可用，保留原页面，下轮自动补查。")
            return None
        raise ValueError("无可用行情或只收到单方待重试结果，保留已发布页面")

    day, folder, data = max(candidates, key=lambda c: (c[0], c[1].name.endswith("ubuntu-latest")))
    if targets and day.replace("-", "") not in targets:
        raise ValueError("候选行情未覆盖另一台机器的目标日")
    for other_day, _, other in candidates:
        if other_day != day or any(other.get(k) != data.get(k) for k in data.keys() | other.keys()
                                   if k != "revision"):
            raise ValueError("两台构建机行情不一致，拒绝发布")
    print(f"Selected {folder.name}, data through {day}")
    return folder


def current(base, folder):
    for name in FILES:
        expected = (folder / name).read_bytes()
        path = "" if name == "index.html" else name
        req = Request(f"{base.rstrip('/')}/{path}?verify={time.time_ns()}",
                      headers={"Cache-Control": "no-cache"})
        with urlopen(req, timeout=12) as response:
            if response.read(len(expected) + 1) != expected:
                return False
    return True


def verify(base, attempts, folder=SITE):
    for i in range(attempts):
        try:
            if current(base, folder):
                payload = paired(folder)
                print(f"Public Pages verified: {payload['updated']}, {len(payload['d'])} trading days")
                return True
        except (OSError, http.client.HTTPException) as error:
            print(f"Public check {i+1}: {error}", flush=True)
        if i + 1 < attempts:
            time.sleep(10)
    return False


def wait_for_artifact(artifact_id):
    """An acknowledged upload can be missing from the run listing for a short time."""
    if not artifact_id.isdecimal() or int(artifact_id) <= 0:
        raise ValueError("缺少当前网页包的上传编号")
    repo, run = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"]
    name = os.environ["PAGES_PACKAGE"]
    endpoint = f"https://api.github.com/repos/{repo}/actions/runs/{run}/artifacts"
    request = Request(endpoint, headers={
        "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
        "Accept": "application/vnd.github+json", "Cache-Control": "no-cache",
    })
    for delay in (4, 5, 10, 15, 30):
        time.sleep(delay)
        try:
            with urlopen(request, timeout=10) as response:
                listing = json.load(response)["artifacts"]
        except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
            print(f"Pages package listing temporarily unavailable: {type(error).__name__}", flush=True)
            continue
        matches = [a for a in listing if a.get("name") == name]
        if len(matches) == 1 and matches[0].get("id") == int(artifact_id) and (
                matches[0].get("expired") is False and matches[0].get("size_in_bytes", 0) > 0):
            print(f"Confirmed Pages package {name}, ID {artifact_id}.")
            return
        print("Waiting for the uploaded Pages package to appear in this run.", flush=True)
    raise RuntimeError("本轮网页包未能确认，保留现有页面")


def prepare(base, allow_pending=False):
    root = Path("_candidates")
    if {p.name for p in root.iterdir()} != {"market-snapshot-ubuntu-latest", "market-snapshot-windows-latest"}:
        raise ValueError("构建机报告不全或存在未知构建结果")
    selected = select(root)
    if selected is None:
        if not allow_pending:
            raise ValueError("末轮或手动更新未获得有效行情")
        return False
    if selected == Path("."):
        data = paired(selected)
        for file in root.glob("market-snapshot-*/current.txt"):
            if file.read_text(encoding="ascii") != data["updated"].replace("-", ""):
                raise ValueError("仓库快照不是目标交易日")
        if not verify(base, 3, selected):
            raise ValueError("仓库与线上页面不一致，不能跳过校验")
        print("Verified both public files. No new trading day.")
        return False
    selected.rename(SITE)
    if all(Path(name).is_file() and Path(name).read_bytes() == (SITE / name).read_bytes()
           for name in FILES) and verify(base, 2):
        print("Repository and public site are current.")
        return False
    return True


if __name__ == "__main__":
    command, value = sys.argv[1:]
    if command == "artifact":
        wait_for_artifact(value)
    elif command == "select":
        publish = prepare(value, allow_pending=os.environ.get("ALLOW_PENDING") == "true")
        if os.getenv("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
                print(f"publish={str(publish).lower()}", file=out)
    elif command != "verify" or not verify(value, 10):
        raise SystemExit("线上首页或行情校验失败")
