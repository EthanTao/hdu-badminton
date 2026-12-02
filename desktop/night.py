# -*- coding: utf-8 -*-
"""每晚无人值守流程：19:52 由计划任务调用（HduBadminton.exe --run-night）。

做的事情和小白手动操作完全一样：
  1. 确认钉钉开着；
  2. 登录快过期就自动刷新（用 dingtalk:// 深链，不抢鼠标）；
  3. 等到 20:00 放号，按偏好抢场；
  4. 抢到后 10 分钟内自动邀请同伴（不邀请会被系统取消）。
结果写到 state/last_night.json，日志写到 logs/night-YYYYMMDD.log。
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

from . import core


def _setup_log() -> Path:
    core.LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = core.LOG_DIR / ("night-" + time.strftime("%Y%m%d") + ".log")
    try:
        handle = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return path

    class Tee:
        def __init__(self) -> None:
            self.streams = [s for s in (sys.__stdout__, sys.__stderr__, handle) if s is not None]

        def write(self, text: str) -> int:
            for st in self.streams:
                try:
                    st.write(text)
                    st.flush()
                except Exception:  # noqa: BLE001
                    pass
            return len(text)

        def flush(self) -> None:
            for st in self.streams:
                try:
                    st.flush()
                except Exception:  # noqa: BLE001
                    pass

    sys.stdout = Tee()  # type: ignore[assignment]
    sys.stderr = sys.stdout  # type: ignore[assignment]
    return path


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


DINGTALK_EXES = [
    os.environ.get("DINGTALK_EXE", ""),
    r"D:\DingDing\main\current_new\DingTalk.exe",
    os.path.expandvars(r"%ProgramFiles%\DingTalk\main\current_new\DingTalk.exe"),
    os.path.expandvars(r"%ProgramFiles(x86)%\DingTalk\main\current_new\DingTalk.exe"),
    os.path.expandvars(r"%LOCALAPPDATA%\DingTalk\main\current_new\DingTalk.exe"),
]


def dingtalk_running() -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq DingTalk.exe", "/NH"],
            capture_output=True, text=True, encoding="gbk", errors="replace", timeout=20,
        ).stdout
        return "DingTalk.exe" in out
    except Exception:  # noqa: BLE001
        return False


def ensure_dingtalk() -> bool:
    if dingtalk_running():
        log("钉钉正在运行")
        return True
    for exe in DINGTALK_EXES:
        if exe and Path(exe).exists():
            log(f"钉钉没运行，自动启动：{exe}")
            try:
                subprocess.Popen([exe], close_fds=True)
            except OSError as exc:
                log(f"启动失败：{exc!r}")
                continue
            time.sleep(40)
            return dingtalk_running()
    log("找不到钉钉程序，请手动打开钉钉并登录")
    return False


def _left_minutes(token: dict) -> float:
    left = token.get("left_min")
    return float(left) if left is not None else -999.0


def refresh_login(force: bool = False) -> dict:
    """刷新登录态；返回 core.refresh_token 的结果。"""
    try:
        res = core.refresh_token(force=force)
    except SystemExit as exc:
        log(f"刷新登录失败：{exc}")
        return {"ok": False, "log": [str(exc)], "token": core.token_info()}
    except Exception as exc:  # noqa: BLE001
        log("刷新登录异常：" + repr(exc))
        return {"ok": False, "log": [repr(exc)], "token": core.token_info()}
    for line in res.get("log") or []:
        log("[login] " + line)
    return res


def main() -> int:
    logpath = _setup_log()
    started = datetime.now()
    result: dict = {"started_at": started.isoformat(timespec="seconds"), "mode": "night", "log_file": str(logpath)}
    log("=== 今晚自动抢场开始 ===")
    try:
        core.ensure_config()
        ensure_dingtalk()
        token = core.refresh_token(force=False)
        left = _left_minutes(token.get("token") or {})
        if left < 8:
            log(f"登录只剩 {left:.0f} 分钟，强制刷新一次")
            token = refresh_login(force=True)
            left = _left_minutes(token.get("token") or {})
        result["token_left_min"] = left
        if left < 3:
            raise RuntimeError("钉钉登录失效，程序无法自动恢复；请打开「场馆速约助手」点「重新登录」")

        from src import booking
        from src.adapters.hdu_real import HduAdapter

        cfg = core.load_cfg()
        release, day = booking.resolve_target(cfg)
        wait_s = release.timestamp() - time.time()
        result.update(
            release=release.isoformat(timespec="seconds"),
            target_date=day.isoformat(),
        )
        if wait_s > 7200:
            log(f"离放号还有 {wait_s / 3600:.1f} 小时，像是白天误启动，不跑")
            result.update(ok=False, error="too_early")
            return 1
        if wait_s > 60:
            log(f"放号时间 {release:%H:%M}，目标 {day}，还有 {wait_s / 60:.1f} 分钟，先等一会儿")
        else:
            log(f"放号时间 {release:%H:%M:%S}，目标 {day}，马上开始")

        adapter = HduAdapter(cfg)
        adapter.login()
        results = booking.watch(adapter, cfg)
        invites = core.invite_companions(adapter, results, cfg)
        result.update(ok=bool(results), booked=results, invites=invites)
        for item in results:
            log(f"抢到：{item.get('date')} {item.get('start')}-{item.get('end')} {item.get('court')} 订单 {item.get('order_id')}")
        for iv in invites:
            log(f"邀请同伴 {iv.get('target') or '-'}：{'成功' if iv.get('ok') else '失败'} {iv.get('message') or ''}")
        if not results:
            log("没抢到（可能被抢光了），明天再试")
    except Exception:  # noqa: BLE001
        result["ok"] = False
        result["error"] = traceback.format_exc()
        log("出错：\n" + result["error"])
    finally:
        result["finished_at"] = datetime.now().isoformat(timespec="seconds")
        try:
            core.STATE_DIR.mkdir(parents=True, exist_ok=True)
            (core.STATE_DIR / "last_night.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            log(f"写结果文件失败：{exc!r}")
        log(f"=== 结束：ok={result.get('ok')} ===")
    return 0 if result.get("ok") else 1
