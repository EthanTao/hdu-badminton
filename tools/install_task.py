# -*- coding: utf-8 -*-
r"""注册/更新 Windows 计划任务（全部前缀 hdu-badminton-*）。

任务清单：
  hdu-badminton-autobook    每天 19:52 跑 tools/run_night.py（刷 token + watch 抢场）
  hdu-badminton-token-pm    每天 16:30 只刷 token（--if-needed 180，够用就跳过）
  hdu-badminton-token-eve   每天 19:30 只刷 token（同上，给 19:52 主任务兜底）

用法：
  python tools/install_task.py            # 注册/覆盖全部任务
  python tools/install_task.py --remove   # 删除全部任务
  python tools/install_task.py --query    # 只看状态
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

PROJ = Path(__file__).resolve().parent.parent
PYTHON = sys.executable

TASKS = [
    {
        "name": "hdu-badminton-autobook",
        "at": "19:52",
        "script": PROJ / "tools" / "run_night.py",
        "args": [],
        "limit": "PT2H",
    },
    {
        "name": "hdu-badminton-token-pm",
        "at": "16:30",
        "script": PROJ / "tools" / "refresh_token.py",
        "args": ["--if-needed", "180"],
        "limit": "PT15M",
    },
    {
        "name": "hdu-badminton-token-eve",
        "at": "19:30",
        "script": PROJ / "tools" / "refresh_token.py",
        "args": ["--if-needed", "180"],
        "limit": "PT15M",
    },
]


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    print(">", " ".join(cmd))
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace")


def query(names: list[str]) -> None:
    for n in names:
        r = run(["schtasks", "/Query", "/TN", n, "/FO", "LIST", "/V"])
        out = r.stdout or r.stderr or ""
        keep = [ln for ln in out.splitlines() if any(k in ln for k in ("TaskName", "Next Run", "Status", "Last Run", "Last Result", "Schedule Type", "Start Time"))]
        print("\n".join(keep) if keep else out.strip()[:400])
        print("-" * 40)


def remove() -> None:
    for t in TASKS:
        r = run(["schtasks", "/Delete", "/TN", t["name"], "/F"])
        print((r.stdout or r.stderr or "").strip())


def create(t: dict) -> int:
    if not t["script"].exists():
        print(f"找不到 {t['script']}")
        return 1
    tr = f'"{PYTHON}" "{t["script"]}"' + (" " + " ".join(t["args"]) if t["args"] else "")
    r = run([
        "schtasks", "/Create", "/TN", t["name"], "/TR", tr,
        "/SC", "DAILY", "/ST", t["at"], "/F",
    ])
    print((r.stdout or r.stderr or "").strip())
    if r.returncode != 0:
        print("注册失败，返回码", r.returncode)
        return r.returncode
    ps = (
        "$t=Get-ScheduledTask -TaskName '%s';"
        "$t.Settings.WakeToRun=$true;"
        "$t.Settings.StartWhenAvailable=$true;"
        "$t.Settings.ExecutionTimeLimit='%s';"
        "Set-ScheduledTask -TaskName '%s' -Settings $t.Settings | Out-Null;"
        "Write-Output 'settings updated'"
    ) % (t["name"], t["limit"], t["name"])
    r2 = run(["powershell", "-NoProfile", "-Command", ps])
    print(((r2.stdout or "") + (r2.stderr or "")).strip())
    return 0


def main() -> int:
    names = [t["name"] for t in TASKS]
    if "--remove" in sys.argv:
        remove()
        return 0
    if "--query" in sys.argv:
        query(names)
        return 0
    rc = 0
    for t in TASKS:
        print(f"\n=== {t['name']} 每天 {t['at']} ===")
        rc = create(t) or rc
    query(names)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
