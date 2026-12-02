# -*- coding: utf-8 -*-
"""桌面版入口：python desktop/app.py（开发）或打包后的 exe。"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # 冻结后 Windows 上没有系统时区库，用打包进来的 zoneinfo 数据目录。
    # 必须在任何模块 import zoneinfo 之前设置。
    _base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    _tz_dir = _base / "zoneinfo_data"
    if _tz_dir.is_dir():
        os.environ["PYTHONTZPATH"] = str(_tz_dir)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop import core  # noqa: E402

WINDOW_W, WINDOW_H = 1180, 840


class _TeeStream:
    """把 print 同时写到控制台（如果有）和日志文件。"""

    def __init__(self, *streams) -> None:
        self.streams = [s for s in streams if s is not None]

    def write(self, text: str) -> int:
        for stream in self.streams:
            try:
                stream.write(text)
                stream.flush()
            except Exception:  # noqa: BLE001
                pass
        return len(text)

    def flush(self) -> None:
        for stream in self.streams:
            try:
                stream.flush()
            except Exception:  # noqa: BLE001
                pass


def gui_log_path() -> Path:
    return core.LOG_DIR / ("gui-" + time.strftime("%Y%m%d") + ".log")


def setup_logging() -> None:
    """打包后没有控制台，stdout/stderr 一律落盘，出问题能查。"""
    try:
        handle = open(gui_log_path(), "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    sys.stdout = _TeeStream(sys.stdout, handle)  # type: ignore[assignment]
    sys.stderr = _TeeStream(sys.stderr, handle)  # type: ignore[assignment]


def ui_path() -> str:
    base = Path(getattr(sys, "_MEIPASS", ROOT))
    return str(base / "desktop" / "ui" / "index.html")


def _probe(win, sleep_s: float = 4.0) -> None:
    """debug：打印视口尺寸和 JS 桥状态，确认页面是否正常初始化。"""
    time.sleep(sleep_s)
    try:
        js = (
            "JSON.stringify({w: window.innerWidth, h: window.innerHeight,"
            " dpr: window.devicePixelRatio, hasApi: typeof (window.pywebview && window.pywebview.api),"
            " errs: (window.__errs || []).slice(0, 5),"
            " tab: (document.querySelector('.tab.active') || {}).textContent,"
            " chip: (document.getElementById('loginChip') || {}).textContent,"
            " date: (document.getElementById('heroDate') || {}).textContent,"
            " countdown: (document.getElementById('countdown') || {}).textContent,"
            " auto: (document.getElementById('autoToggle') || {}).checked,"
            " checks: Array.from(document.querySelectorAll('.check .t')).map(e => e.textContent),"
            " href: location.href})"
        )
        print("[probe] " + str(win.evaluate_js(js)), flush=True)
    except Exception as exc:  # noqa: BLE001
        print("[probe] failed " + repr(exc), flush=True)


def _headless(argv: list[str]) -> int | None:
    """没有界面的模式（计划任务用）：--run-night / --refresh-token / --install-task / --uninstall-task。"""
    import json as _json

    if "--install-task" in argv:
        at = "19:52"
        for i, a in enumerate(argv):
            if a == "--at" and i + 1 < len(argv):
                at = argv[i + 1]
        res = core.install_task(at=at)
        print(_json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if "--uninstall-task" in argv:
        res = core.uninstall_task()
        print(_json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if "--refresh-token" in argv:
        res = core.refresh_token(force="--force" in argv)
        print(_json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if "--run-night" in argv:
        from desktop import night

        return night.main()
    return None


def main() -> int:
    setup_logging()
    print("[app] start frozen=%s data=%s argv=%s" % (core.FROZEN, core.DATA, sys.argv[1:]), flush=True)
    try:
        core.ensure_config()
    except OSError as exc:
        print("[app] 初始化配置失败 " + repr(exc), flush=True)
    head = _headless(sys.argv[1:])
    if head is not None:
        return head
    import webview

    from desktop.api import Api

    api = Api()
    window = webview.create_window(
        "场馆速约助手",
        ui_path(),
        js_api=api,
        width=WINDOW_W,
        height=WINDOW_H,
        min_size=(960, 640),
    )
    if "--probe" in sys.argv:
        threading.Thread(target=_probe, args=(window,), daemon=True).start()
    webview.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())