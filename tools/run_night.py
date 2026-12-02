# -*- coding: utf-8 -*-
r"""每晚放号自动抢场的启动器：确保钉钉在跑 -> 刷新 token -> 跑 watch。

由 Windows 计划任务在 19:52 调用（见 tools/install_task.ps1）。
日志写 logs/night-YYYYMMDD.log，最后把结构化结果写 state/last_night.json。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

PROJ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJ))
os.chdir(PROJ)

LOG_DIR = PROJ / "logs"
STATE = PROJ / "state"
DINGTALK_EXE = r"D:\DingDing\main\current_new\DingTalk.exe"


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)


def dingtalk_running() -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq DingTalk.exe", "/NH"],
            capture_output=True, text=True, timeout=20, errors="replace",
        ).stdout
        return "DingTalk.exe" in out
    except Exception:
        return False


def ensure_dingtalk() -> None:
    if dingtalk_running():
        log("钉钉进程在跑")
        return
    log("钉钉没启动，尝试拉起")
    if Path(DINGTALK_EXE).exists():
        subprocess.Popen([DINGTALK_EXE])
        time.sleep(40)
    else:
        log(f"找不到 {DINGTALK_EXE}")


def refresh_token(attempts: int = 2) -> dict:
    """调用 tools/refresh_token.py（runpy 执行 main），返回 state/token.json 内容。"""
    import runpy

    script = PROJ / "tools" / "refresh_token.py"
    for i in range(1, attempts + 1):
        log(f"刷新 token（第 {i}/{attempts} 次）")
        try:
            sys.argv = [str(script)]
            runpy.run_path(str(script), run_name="__main__")
        except SystemExit as exc:
            log(f"refresh_token 退出: {exc}")
        except Exception:
            log("refresh_token 异常:\n" + traceback.format_exc())
        try:
            data = json.loads((STATE / "token.json").read_text(encoding="utf-8"))
        except Exception:
            data = {}
        exp = int(data.get("exp") or 0)
        left = exp - time.time()
        if left > 1800:
            log(f"token 可用，exp={exp} 剩 {left / 60:.0f} 分钟")
            return data
        log(f"token 仍不可用（剩 {left / 60:.0f} 分钟），等 8 秒再试")
        time.sleep(8)
    return {}


def main() -> int:
    LOG_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d")
    logfile = LOG_DIR / f"night-{stamp}.log"
    # 把 stdout/stderr 同时写日志
    tee = open(logfile, "a", encoding="utf-8")

    class Tee:
        def __init__(self, *streams):
            self.streams = streams

        def write(self, s):
            for st in self.streams:
                st.write(s)
                st.flush()

        def flush(self):
            for st in self.streams:
                st.flush()

    sys.stdout = Tee(sys.__stdout__, tee)  # type: ignore[attr-defined]
    sys.stderr = Tee(sys.__stderr__, tee)  # type: ignore[attr-defined]

    skip_watch = "--skip-watch" in sys.argv or os.environ.get("NIGHT_SKIP_WATCH") == "1"
    result = {"started_at": datetime.now().isoformat(timespec="seconds")}
    try:
        ensure_dingtalk()
        tok = refresh_token()
        result["token_exp"] = int(tok.get("exp") or 0)
        if skip_watch:
            log("--skip-watch：跳过 watch（只验证启动器和 token）")
            result["ok"] = bool(tok.get("token"))
            return 0 if result["ok"] else 1
        # 安全护栏：离放号还有很久说明是误启动（比如白天手动跑），别睡半天
        from src import booking, config
        release, day = booking.resolve_target(config.load("config.yaml"))
        wait_s = release.timestamp() - time.time()
        result["release"] = release.isoformat(timespec="seconds")
        result["target_date"] = day.isoformat()
        if wait_s > 7200:
            log(f"离放号还有 {wait_s / 3600:.1f} 小时，像是误启动，不跑 watch")
            result["ok"] = False
            result["error"] = "too_early"
            return 1
        log(f"开始 watch（放号 {release:%H:%M:%S}，目标 {day}，还有 {wait_s / 60:.1f} 分钟）")
        proc = subprocess.run([sys.executable, "-m", "src.cli", "watch"], cwd=str(PROJ))
        result["watch_exit"] = proc.returncode
        result["ok"] = proc.returncode == 0
    except Exception:
        result["ok"] = False
        result["error"] = traceback.format_exc()
        log("启动器异常:\n" + result["error"])
    finally:
        result["finished_at"] = datetime.now().isoformat(timespec="seconds")
        (STATE / "last_night.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        log(f"结束: {result}")
        sys.stdout = sys.__stdout__  # type: ignore[assignment]
        sys.stderr = sys.__stderr__  # type: ignore[assignment]
        tee.close()
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
