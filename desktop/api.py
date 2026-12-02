# -*- coding: utf-8 -*-
"""pywebview 的 JS API：所有方法都能被前端 window.pywebview.api 调用。

约定：每个方法都返回 {"ok": bool, "data": ...} 或 {"ok": false, "error": "给人看的中文原因"}。
所有异常在这里兜住，绝不让界面白屏。
"""
from __future__ import annotations

import io
import os
import sys
import threading
import traceback
import uuid

from . import core


class _Tee(io.TextIOBase):
    """把后台任务的 print 收进 job.log，同时保留原始 stdout。"""

    def __init__(self, sink: list[str], orig):
        self.sink = sink
        self.orig = orig

    def write(self, text: str) -> int:
        try:
            if self.orig is not None:
                self.orig.write(text)
        except Exception:  # noqa: BLE001
            pass
        for line in str(text).splitlines():
            if line.strip():
                self.sink.append(line)
        return len(text)

    def flush(self) -> None:
        try:
            if self.orig is not None:
                self.orig.flush()
        except Exception:  # noqa: BLE001
            pass


def _friendly(exc: BaseException) -> str:
    if isinstance(exc, SystemExit):
        return str(exc) or "任务中止"
    text = str(exc).strip()
    low = text.lower()
    if "token" in low and ("失效" in text or "401" in text or "无效" in text):
        return "登录过期了，请点「重新登录」"
    if isinstance(exc, (ConnectionError, OSError)) and ("timed out" in low or "connect" in low):
        return "连不上学校服务器，请确认连着校园网"
    return f"{type(exc).__name__}: {text}"


class Api:
    def __init__(self) -> None:
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._active: str | None = None

    # ---------- 状态 ----------
    def status(self) -> dict:
        try:
            return {"ok": True, "data": core.status()}
        except Exception as exc:  # noqa: BLE001
            print("[api] status 失败 " + repr(exc), flush=True)
            return {"ok": False, "error": _friendly(exc)}

    def setup(self) -> dict:
        try:
            return {"ok": True, "data": core.setup_state()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def prefs(self) -> dict:
        try:
            return {"ok": True, "data": core.prefs_snapshot()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def save_prefs(self, prefs: dict) -> dict:
        try:
            return {"ok": True, "data": core.save_prefs(dict(prefs or {}))}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def friends(self) -> dict:
        try:
            return {"ok": True, "data": core.friends_list()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def orders(self) -> dict:
        try:
            return {"ok": True, "data": core.orders_view()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def cancel_order(self, order_num: str) -> dict:
        try:
            return {"ok": True, "data": core.cancel_booking(str(order_num))}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    # ---------- 每晚自动抢场（计划任务） ----------
    def task_status(self) -> dict:
        try:
            return {"ok": True, "data": core.task_info()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def task_install(self, at: str = "19:52") -> dict:
        try:
            return {"ok": True, "data": core.install_task(at=at or "19:52")}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def task_uninstall(self) -> dict:
        try:
            return {"ok": True, "data": core.uninstall_task()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    # ---------- 日志/设置（高级） ----------
    def settings(self) -> dict:
        try:
            return {"ok": True, "data": core.settings_snapshot()}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def save_settings(self, patch: dict) -> dict:
        try:
            return {"ok": True, "data": core.save_settings(dict(patch or {}))}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def list_options(self, date: str | None = None) -> dict:
        try:
            return {"ok": True, "data": core.list_options(date or None)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def diagnose(self, kind: str) -> dict:
        try:
            return {"ok": True, "data": core.diagnose(kind)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _friendly(exc)}

    def log_files(self) -> dict:
        return {"ok": True, "data": core.log_files()}

    def read_log(self, name: str | None = None, n: int = 300) -> dict:
        return {"ok": True, "data": core.tail_log(name or None, int(n or 300))}

    # ---------- 后台任务 ----------
    def start_job(self, kind: str, args: dict | None = None) -> dict:
        args = dict(args or {})
        handlers = {
            "refresh_token": self._job_refresh_token,
            "run_now": self._job_run_now,
        }
        if kind not in handlers:
            return {"ok": False, "error": f"未知任务 {kind}"}
        with self._lock:
            if self._active and self._jobs.get(self._active, {}).get("state") == "running":
                return {"ok": False, "error": "上一步还没结束，请稍等"}
            job_id = uuid.uuid4().hex[:8]
            job = {
                "id": job_id,
                "kind": kind,
                "state": "running",
                "log": [],
                "result": None,
                "error": None,
                "started": core.time.time(),
                "ended": None,
            }
            self._jobs[job_id] = job
            self._active = job_id
        threading.Thread(target=handlers[kind], args=(job, args), daemon=True).start()
        return {"ok": True, "job_id": job_id}

    def job_status(self, job_id: str) -> dict:
        job = self._jobs.get(job_id)
        if not job:
            return {"ok": False, "error": "任务不存在"}
        return {"ok": True, "data": job}

    def _run_job(self, job: dict, fn) -> None:
        orig = sys.stdout
        tee = _Tee(job["log"], orig)
        sys.stdout = tee  # type: ignore[assignment]
        try:
            job["result"] = fn()
        except SystemExit as exc:
            job["error"] = _friendly(exc)
        except Exception as exc:  # noqa: BLE001
            job["error"] = _friendly(exc)
            job["log"].append(traceback.format_exc(limit=6))
        finally:
            sys.stdout = orig
            job["state"] = "done" if job["error"] is None else "error"
            job["ended"] = core.time.time()
            with self._lock:
                self._active = None

    def _job_refresh_token(self, job: dict, args: dict) -> None:
        self._run_job(job, lambda: core.refresh_token(force=bool(args.get("force"))))

    def _job_run_now(self, job: dict, args: dict) -> None:
        dry = args.get("dry_run")
        self._run_job(job, lambda: core.run_once(args.get("date"), None if dry is None else bool(dry)))

    # ---------- 杂项 ----------
    def open_folder(self, which: str) -> dict:
        paths = {"logs": core.LOG_DIR, "state": core.STATE_DIR, "config": core.CONFIG_PATH.parent}
        p = paths.get(which)
        if not p:
            return {"ok": False, "error": "未知目录"}
        try:
            os.startfile(str(p))  # type: ignore[attr-defined]
            return {"ok": True}
        except OSError as exc:
            return {"ok": False, "error": str(exc)}

    def app_info(self) -> dict:
        return {
            "ok": True,
            "data": {
                "frozen": core.FROZEN,
                "data_dir": str(core.DATA),
                "config": str(core.CONFIG_PATH),
                "python": sys.version.split()[0],
            },
        }
