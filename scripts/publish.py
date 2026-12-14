"""Select a complete runner result and verify the public site byte for byte."""
import json
from pathlib import Path
import sys
import time
from urllib.request import Request, urlopen

from market import shanghai_from_snapshot
from snapshot import read_html

FILES = ("index.html", "market.json")
SITE = Path("_site")


def select(root):
    candidates = []
    for path in root.glob("market-snapshot-*/market.json"):
        data = json.loads(path.read_bytes())
        html = path.with_name("index.html").read_text(encoding="utf-8")
        if read_html(html) != data or data.get("schema") != 3:
            raise ValueError("候选网页与快照不一致")
        shanghai_from_snapshot(data)
        candidates.append((data["updated"], path.parent, data))
    if not candidates:
        raise ValueError("两台构建机均未生成完整行情，保留已发布页面")
    day, folder, data = max(candidates, key=lambda c: (c[0], c[1].name.endswith("ubuntu-latest")))
    for other_day, _, other in candidates:
        if other_day == day and any(other.get(k) != data.get(k) for k in data.keys() | other.keys()
                                    if k != "revision"):
            raise ValueError("两台构建机同日行情不一致，等待重试")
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


def verify(base, attempts):
    for i in range(attempts):
        try:
            if current(base, SITE):
                payload = json.loads((SITE / "market.json").read_bytes())
                print(f"Public Pages verified: {payload['updated']}, {len(payload['d'])} trading days")
                return True
        except OSError as error:
            print(f"Public check {i+1}: {error}", flush=True)
        if i + 1 < attempts:
            time.sleep(10)
    return False


if __name__ == "__main__":
    command, url = sys.argv[1:]
    if command == "select":
        select(Path("_candidates")).rename(SITE)
        if all(Path(name).is_file() and Path(name).read_bytes() == (SITE / name).read_bytes()
               for name in FILES) and verify(url, 1):
            print("Repository and public site are current.")
            Path("unchanged").touch()
    elif command != "verify" or not verify(url, 10):
        raise SystemExit("线上首页或行情校验失败")
