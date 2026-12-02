# -*- coding: utf-8 -*-
"""桌面版 v1 的后端核心：把现有 src/ 与 tools/ 包成 GUI 可调用的函数。

设计原则：
  - 不改 src/（今晚 19:52 抢场要用同一套代码）；
  - 所有网络/耗时操作由 api.py 放后台线程执行；
  - 配置写入用「按行替换」，保留 config.yaml 里的注释。
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    PROJ = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    DATA = Path(os.environ.get("APPDATA", str(Path.home()))) / "HduBadminton"
else:
    PROJ = Path(__file__).resolve().parent.parent
    DATA = PROJ

CONFIG_PATH = DATA / "config.yaml"
STATE_DIR = DATA / "state"
LOG_DIR = DATA / "logs"
TOKEN_PATH = STATE_DIR / "token.json"

for d in (DATA, STATE_DIR, LOG_DIR):
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

if str(PROJ) not in sys.path:
    sys.path.insert(0, str(PROJ))

_MODS: dict[str, object] = {}


def _load_script(path: Path, name: str):
    """按文件路径导入脚本模块（tools/ 不是包）。"""
    if name in _MODS:
        return _MODS[name]
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"无法导入 {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    _MODS[name] = mod
    return mod


def refresh_tool():
    mod = _load_script(PROJ / "tools" / "refresh_token.py", "hdu_refresh_token")
    # 冻结后脚本位于 _MEIPASS/tools/，它的 STATE 会算到临时目录；这里强制指到用户目录。
    if getattr(mod, "STATE", None) != str(TOKEN_PATH):
        mod.STATE = str(TOKEN_PATH)  # type: ignore[attr-defined]
    return mod


# ---------------- 配置 ----------------
def ensure_config() -> None:
    if CONFIG_PATH.exists():
        return
    src = PROJ / "config.example.yaml"
    if not src.exists():
        src = PROJ / "config.yaml"
    if src.exists() and src.resolve() != CONFIG_PATH.resolve():
        CONFIG_PATH.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")


def _resolve_rel_paths(cfg: dict) -> dict:
    """把配置里的相对路径（token_file / log_dir / state_dir / api.file）指到 DATA 目录。

    打包后 exe 的启动目录不确定，相对路径会解析到 CWD 上；统一改写成绝对路径。
      - 开发模式 DATA 就是项目根，行为不变；
      - 冻结模式指向 %APPDATA%\\HduBadminton。
    """
    def fix(dotted: str) -> None:
        cur = cfg
        parts = dotted.split(".")
        for key in parts[:-1]:
            if not isinstance(cur, dict) or key not in cur:
                return
            cur = cur[key]
        leaf = parts[-1]
        val = cur.get(leaf) if isinstance(cur, dict) else None
        if not isinstance(val, str) or not val.strip():
            return
        p = Path(val)
        if not p.is_absolute():
            cur[leaf] = str((DATA / p).resolve())

    for dotted in ("api.token_file", "api.file", "runtime.log_dir", "runtime.state_dir"):
        fix(dotted)
    return cfg


def load_cfg() -> dict:
    ensure_config()
    from src import config as cfgmod

    return _resolve_rel_paths(cfgmod.load(str(CONFIG_PATH)))


def _get(cfg: dict, dotted: str, default=None):
    cur = cfg
    for key in dotted.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return default if cur is None else cur


SETTINGS_KEYS = [
    "release.time",
    "target.day_offset",
    "target.date",
    "target.slots",
    "target.courts",
    "target.max_span_slots",
    "target.max_bookings",
    "target.companions",
    "target.dry_run",
]


def settings_snapshot() -> dict:
    cfg = load_cfg()
    out = {k: _get(cfg, k) for k in SETTINGS_KEYS}
    out["target.venue_name"] = _get(cfg, "target.venue_name")
    return out


def _render_scalar(value) -> str:
    import yaml

    text = yaml.safe_dump(value, allow_unicode=True, default_flow_style=True).strip()
    if text.endswith("\n..."):
        text = text[: -len("\n...")]
    return text.replace("\n", " ")


def _find_section(lines: list[str], section: str) -> int:
    pat = re.compile(r"^" + re.escape(section) + r":\s*(#.*)?$")
    for i, line in enumerate(lines):
        if pat.match(line.rstrip("\n")):
            return i
    return -1


def _find_key(lines: list[str], section_idx: int, key: str, total: int) -> int:
    pat = re.compile(r"^  " + re.escape(key) + r":")
    for j in range(section_idx + 1, total):
        line = lines[j]
        if line.strip() == "" or line.lstrip().startswith("#"):
            continue
        if not line.startswith("  "):
            break  # 下一个顶层 section
        if pat.match(line):
            return j
    return -1


def save_settings(patch: dict) -> dict:
    """按行替换 config.yaml，保留注释；只允许 SETTINGS_KEYS 里的键。"""
    bad = [k for k in patch if k not in SETTINGS_KEYS]
    if bad:
        raise ValueError("不允许修改的配置项: " + ", ".join(bad))
    text = CONFIG_PATH.read_text(encoding="utf-8") if CONFIG_PATH.exists() else ""
    lines = text.splitlines()
    total = len(lines)
    changed = []
    for dotted, value in patch.items():
        section, key = dotted.split(".", 1)
        sec_i = _find_section(lines, section)
        if sec_i < 0:
            lines.append(f"{section}:")
            total += 1
            sec_i = total - 1
        idx = _find_key(lines, sec_i, key, total)
        new_line = f"  {key}: {_render_scalar(value)}"
        if idx >= 0:
            lines[idx] = new_line
        else:
            insert_at = sec_i + 1
            while insert_at < total and (lines[insert_at].startswith("  ") or lines[insert_at].strip() == ""):
                insert_at += 1
            lines.insert(insert_at, new_line)
            total += 1
        changed.append(dotted)
    CONFIG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"changed": changed, "settings": settings_snapshot()}


# ---------------- token / 状态 ----------------
def token_info() -> dict:
    info = {"exists": TOKEN_PATH.exists(), "exp": 0, "left_min": None, "openid": "", "nickname": "", "phone": "", "exp_text": "-"}
    if not TOKEN_PATH.exists():
        return info
    try:
        data = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return info
    exp = int(data.get("exp") or 0)
    now = time.time()
    info.update(
        exp=exp,
        exist_ok=True,
        openid=str(data.get("openid") or ""),
        nickname=str(data.get("nickname") or ""),
        phone=str(data.get("phone") or ""),
        left_min=round((exp - now) / 60, 1),
        exp_text=time.strftime("%m-%d %H:%M:%S", time.localtime(exp)) if exp else "-",
    )
    return info


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def target_info(cfg: dict | None = None) -> dict:
    cfg = cfg or load_cfg()
    from src import booking

    release, day = booking.resolve_target(cfg)
    return {
        "release_iso": release.isoformat(),
        "release_text": release.strftime("%m-%d %H:%M:%S"),
        "seconds_left": round((release - booking.now()).total_seconds()),
        "date": day.isoformat(),
        "weekday": "一二三四五六日"[day.weekday()],
        "slots": _get(cfg, "target.slots") or [],
        "courts": _get(cfg, "target.courts") or [],
        "companions": _get(cfg, "target.companions") or [],
        "dry_run": bool(_get(cfg, "target.dry_run", True)),
        "max_span_slots": _get(cfg, "target.max_span_slots"),
    }


def status() -> dict:
    cfg = load_cfg()
    last = _read_json(STATE_DIR / "last_night.json")
    bookings = _read_json(STATE_DIR / "bookings.json")
    recent = []
    for day, items in sorted(bookings.items())[-3:]:
        for it in items[-4:]:
            recent.append(it)
    return {
        "token": token_info(),
        "target": target_info(cfg),
        "today": time.strftime("%Y-%m-%d %H:%M:%S"),
        "last_night": last,
        "recent_bookings": recent,
        "config_path": str(CONFIG_PATH),
    }


# ---------------- 候选 ----------------
def list_options(date_str: str | None = None) -> dict:
    cfg = load_cfg()
    from src import booking
    from src.adapters.hdu_real import HduAdapter

    release, day = booking.resolve_target(cfg)
    day_s = date_str or day.isoformat()
    adapter = HduAdapter(cfg)
    adapter.login()
    options = adapter.list_options(day_s)
    ranked = booking.rank(options, cfg)
    ranked_ids = {id(o) for o in ranked}
    rows = []
    for opt in options:
        rows.append(
            {
                "start": opt.start,
                "end": opt.end,
                "court": opt.court_name,
                "court_id": opt.court_id,
                "slot_id": opt.slot_id,
                "price": opt.raw.get("price"),
                "duration_h": opt.raw.get("duration_h"),
                "picked": id(opt) in ranked_ids,
            }
        )
    rows.sort(key=lambda r: (r["start"], int(r["court_id"]) if str(r["court_id"]).isdigit() else 0))
    return {"date": day_s, "count": len(rows), "picked": len(ranked), "rows": rows}


# ---------------- 动作 ----------------
def refresh_token(force: bool = False) -> dict:
    rt = refresh_tool()
    state = rt.load_state()
    exp = int(state.get("exp") or 0)
    if not exp and state.get("token"):
        exp = int(rt.decode_payload(str(state["token"])).get("exp") or 0)
    left = (exp - time.time()) / 60
    if not force and left > 30:
        return {"ok": True, "skipped": True, "log": [f"token 还剩 {left:.0f} 分钟，跳过刷新"], "token": token_info()}
    buf = io.StringIO()
    saved_argv = sys.argv[:]
    sys.argv = ["refresh_token.py"]
    try:
        with contextlib.redirect_stdout(buf):
            rt.main()
    finally:
        sys.argv = saved_argv
    log = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    info = token_info()
    ok = bool(info.get("exp")) and (info.get("left_min") or -1) > 5
    return {"ok": ok, "skipped": False, "log": log, "token": info}


def run_once(date_str: str | None = None, force_dry: bool | None = None) -> dict:
    cfg = load_cfg()
    from src import booking
    from src.adapters.hdu_real import HduAdapter

    dry = bool(_get(cfg, "target.dry_run", True)) if force_dry is None else bool(force_dry)
    cfg.setdefault("target", {})["dry_run"] = dry
    info = token_info()
    if (info.get("left_min") or 0) < 10:
        refresh_token(force=True)
    release, day = booking.resolve_target(cfg)
    day_s = date_str or day.isoformat()
    adapter = HduAdapter(cfg)
    adapter.login()
    booker = booking.Booker(adapter, cfg)
    results = booker.try_once(__import__("datetime").date.fromisoformat(day_s))
    invites = invite_companions(adapter, results, cfg)
    return {"ok": bool(results), "dry_run": dry, "date": day_s, "results": results, "invites": invites, "log": []}


# ---------------- 同伴 ----------------
def _companions(cfg: dict) -> list[str]:
    return [str(c).strip() for c in (_get(cfg, "target.companions") or []) if str(c).strip()]


def _order_partner_rows(adapter, limit: int = 3) -> list[dict]:
    """从最近几笔订单里取「已邀请过的同伴」。

    friends_out_of_order 会排除该单已有同伴（比如上一位一起打的人），所以光靠它读不全；
    这里用 get_playing_partner 补上历史同伴，设置页才不会把当前指定的人弄丢。
    """
    rows: list[dict] = []
    seen: set[str] = set()
    try:
        orders = adapter.orders()
    except Exception as exc:  # noqa: BLE001
        print(f"[friend] 读取订单失败: {exc!r}", flush=True)
        return rows
    me = str(getattr(adapter, "nickname", "") or "").strip()
    for o in orders[:limit]:
        order_num = str(o.get("order_num") or "")
        if not order_num:
            continue
        try:
            status, body = adapter._post("/client/get_playing_partner", {"order_num": order_num})
        except Exception:  # noqa: BLE001
            continue
        if status != 200 or not isinstance(body, dict):
            continue
        for p in body.get("playing_partner") or []:
            nickname = str(p.get("nickname") or "").strip()
            proc_uid = str(p.get("proc_uid") or "").strip()
            if not nickname or not proc_uid or proc_uid in seen:
                continue
            if me and nickname == me:
                continue
            seen.add(proc_uid)
            rows.append({"nickname": nickname, "proc_uid": proc_uid, "past": True})
    return rows


def friend_rows(adapter) -> list[dict]:
    """好友列表 = 最近一单可邀请的好友 + 历史订单里邀请过的同伴（去重）。"""
    try:
        orders = adapter.orders()
    except Exception as exc:  # noqa: BLE001
        print(f"[friend] 读取订单失败: {exc!r}", flush=True)
        orders = []
    out: list[dict] = []
    seen: set[str] = set()
    order_num = ""
    for o in orders:
        if str(o.get("order_num") or ""):
            order_num = str(o["order_num"])
            break
    if order_num:
        try:
            rows = adapter.friends(order_num)
        except Exception as exc:  # noqa: BLE001
            print(f"[friend] 读取好友列表失败: {exc!r}", flush=True)
            rows = []
        for f in rows:
            nickname = str(f.get("nickname") or "").strip()
            proc_uid = str(f.get("proc_uid") or "").strip()
            if nickname and proc_uid and proc_uid not in seen:
                seen.add(proc_uid)
                out.append({"nickname": nickname, "proc_uid": proc_uid})
    for row in _order_partner_rows(adapter):
        if row["proc_uid"] not in seen:
            seen.add(row["proc_uid"])
            out.append(row)
    return out


def friends_list() -> dict:
    """给设置页用：返回好友列表，以及当前是「自动邀请」还是「指定好友」。"""
    cfg = load_cfg()
    from src.adapters.hdu_real import HduAdapter

    adapter = HduAdapter(cfg)
    adapter.login()
    rows = friend_rows(adapter)
    picked = _companions(cfg)
    return {"friends": rows, "mode": "auto" if not picked else "picked", "picked": picked}


def invite_companions(adapter, results: list[dict], cfg: dict) -> list[dict]:
    """抢到之后邀请同伴。规则：发起后 10 分钟内至少邀请 1 人，否则预约被自动取消。

    配置里写了名单就用名单；空着就自动挑好友列表第一位（小白默认行为）。
    """
    friendly: list[dict] = []
    companions = _companions(cfg)
    for booking in results:
        order_num = str(booking.get("order_id") or "")
        dry = bool(booking.get("dry_run"))
        if not order_num:
            if dry:
                friendly.append({"ok": True, "target": "（演练不用邀请）", "message": "演练模式不会真的下单，所以也不用邀请同伴"})
            else:
                friendly.append({"ok": False, "target": "", "message": "没拿到订单号，请在 10 分钟内手动邀请一位同伴，否则预约会被自动取消"})
            continue
        targets: list[tuple[str, str]] = []
        if companions:
            targets = [(c, c) for c in companions]
        else:
            for f in friend_rows(adapter):
                targets = [(f["nickname"], f["proc_uid"])]
                break
            if not targets:
                friendly.append({"ok": False, "target": "", "message": "好友列表是空的，请在 10 分钟内手动邀请一位同伴，否则预约会被自动取消"})
                continue
        for label, value in targets:
            try:
                res = adapter.invite(booking, value, dry_run=dry)
            except Exception as exc:  # noqa: BLE001
                friendly.append({"ok": False, "target": label, "message": f"邀请失败：{exc}"})
                continue
            friendly.append({"ok": bool(res.ok), "target": label, "message": res.message})
    return friendly


# ---------------- 新手设置（小白只需要这几个） ----------------
SLOT_TIMES = ["08:00", "09:00", "10:00", "11:00", "11:40", "13:20", "14:00", "15:00", "16:00", "17:00", "18:00", "19:00", "20:00"]


def prefs_snapshot() -> dict:
    """把内部配置翻译成小白看得懂的偏好：开始时间 / 时长 / 同伴方式。"""
    cfg = load_cfg()
    slots = [str(s) for s in (_get(cfg, "target.slots") or []) if str(s).strip()]
    span = int(_get(cfg, "target.max_span_slots") or 2)
    companions = _companions(cfg)
    picked_value = companions[0] if companions else ""
    picked_name = picked_value if picked_value and not picked_value.isdigit() else ""
    return {
        "start": slots[0] if slots else "any",
        "duration": "2h" if span >= 2 else "1h",
        "mode": "auto" if not companions else "picked",
        "companion_name": picked_name,
        "companion_value": picked_value,
        "dry_run": bool(_get(cfg, "target.dry_run", True)),
    }


def save_prefs(prefs: dict) -> dict:
    """保存小白偏好，换算成 target.slots / max_span_slots / companions。"""
    start = str(prefs.get("start") or "any").strip()
    duration = str(prefs.get("duration") or "2h").strip()
    mode = str(prefs.get("mode") or "auto").strip()
    if start != "any" and start not in SLOT_TIMES:
        raise ValueError("开始时间不支持：" + start)
    span = 1 if duration == "1h" else 2
    if start == "any":
        slots: list[str] = []
    else:
        i = SLOT_TIMES.index(start)
        slots = [start]
        if span >= 2 and i + 1 < len(SLOT_TIMES):
            slots.append(SLOT_TIMES[i + 1])
    if mode == "picked":
        name = str(prefs.get("companion_name") or prefs.get("companion_value") or "").strip()
        if not name:
            raise ValueError("请选择要邀请的好友")
        companions = [name]
    else:
        companions = []
    patch = {
        "target.slots": slots,
        "target.max_span_slots": span,
        "target.companions": companions,
    }
    if "dry_run" in prefs:
        patch["target.dry_run"] = bool(prefs["dry_run"])
    return save_settings(patch)


# ---------------- 计划任务（每晚自动抢场） ----------------
TASK_NAME = "HduBadminton-Nightly"


def app_command() -> str:
    """计划任务要执行的命令：打包后是 exe 自己，开发时是 pythonw + app.py。"""
    if FROZEN:
        exe, script = sys.executable, ""
    else:
        exe = sys.executable
        cand = Path(exe).with_name("pythonw.exe")
        if cand.exists():
            exe = str(cand)
        script = str(PROJ / "desktop" / "app.py")
    parts = [f'"{exe}"']
    if script:
        parts.append(f'"{script}"')
    parts.append("--run-night")
    return " ".join(parts)


def _run_capture(cmd: list[str], timeout: float = 30, encoding: str = "gbk") -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding=encoding, errors="replace", timeout=timeout)


def _run_ps(ps: str, timeout: float = 40) -> subprocess.CompletedProcess:
    """执行 PowerShell 片段；强制 UTF-8 输出，避免中文路径被控制台代码页吃掉反斜杠。"""
    head = "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
    return _run_capture(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", head + ps],
        timeout=timeout,
        encoding="utf-8",
    )


def _last_json_line(text: str) -> str:
    """PowerShell 可能先吐别的行，从后往前找第一行以 { 开头的完整 JSON。"""
    for line in reversed([ln.strip() for ln in text.splitlines() if ln.strip()]):
        if line.startswith("{"):
            return line
    return ""


def _us_time(text: str) -> str:
    """PowerShell 的 \"12/02/2026 19:52:00\" 转成 \"2026-12-02 19:52\"；无效/未运行返回空。"""
    text = str(text or "").strip()
    if not text:
        return ""
    for fmt, out in (("%m/%d/%Y %H:%M:%S", "%Y-%m-%d %H:%M"), ("%m/%d/%Y %H:%M", "%Y-%m-%d %H:%M"), ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M")):
        try:
            dt = time.strptime(text, fmt)
        except ValueError:
            continue
        if dt.tm_year < 2000:
            return ""
        return time.strftime(out, dt)
    return text


_TASK_CACHE: dict = {"at": 0.0, "name": "", "data": None}


def task_info(force: bool = False, name: str = TASK_NAME) -> dict:
    now = time.time()
    if not force and _TASK_CACHE["name"] == name and _TASK_CACHE["data"] and now - _TASK_CACHE["at"] < 8:
        return dict(_TASK_CACHE["data"])
    ps = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$t=Get-ScheduledTask -TaskName '%s';"
        "if(-not $t){'{\"installed\":false}';exit 0};"
        "$i=$t|Get-ScheduledTaskInfo;"
        "$sb='';if($t.Triggers.Count -gt 0 -and $t.Triggers[0].StartBoundary){$sb=([string]$t.Triggers[0].StartBoundary).Substring(11,5)};"
        "[pscustomobject]@{installed=$true;state=[string]$t.State;"
        "next_run=([string]$i.NextRunTime);last_run=([string]$i.LastRunTime);"
        "last_result=$i.LastTaskResult;start=($sb);"
        "action=(($t.Actions|ForEach-Object{ $_.Execute+' '+$_.Arguments }) -join ' ')}|ConvertTo-Json -Compress"
    ) % name
    data: dict = {
        "installed": False,
        "state": "",
        "name": name,
        "next_run": "",
        "last_run": "",
        "last_result": "",
        "action": "",
        "start": "",
    }
    try:
        r = _run_ps(ps)
        text = (_last_json_line(r.stdout or "") or "").strip()
        if text:
            obj = json.loads(text)
            for key in ("installed", "state", "next_run", "last_run", "last_result", "action", "start"):
                if key in obj and obj[key] is not None:
                    data[key] = obj[key]
    except Exception as exc:  # noqa: BLE001
        print(f"[task] 查询失败: {exc!r}", flush=True)
    data["next_run"] = _us_time(data.get("next_run"))
    data["last_run"] = _us_time(data.get("last_run"))
    if not data["last_run"]:
        data["last_result"] = ""
    data["command"] = app_command()
    data["time"] = data.get("start") or "19:52"
    if data.get("last_result") in (0, "0"):
        data["last_result"] = "成功"
    _TASK_CACHE.update(at=now, name=name, data=dict(data))
    return data


def _apply_task_settings(name: str) -> None:
    ps = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$t=Get-ScheduledTask -TaskName '%s';"
        "if(-not $t){exit 1};"
        "$t.Settings.WakeToRun=$true;"
        "$t.Settings.StartWhenAvailable=$true;"
        "$t.Settings.ExecutionTimeLimit='PT2H';"
        "$t.Settings.DisallowStartIfOnBatteries=$false;"
        "$t.Settings.StopIfGoingOnBatteries=$false;"
        "Set-ScheduledTask -TaskName '%s' -Settings $t.Settings|Out-Null;"
        "Write-Output 'ok'"
    ) % (name, name)
    try:
        _run_ps(ps)
    except Exception as exc:  # noqa: BLE001
        print(f"[task] 设置失败: {exc!r}", flush=True)


def install_task(at: str = "19:52", name: str = TASK_NAME) -> dict:
    cmd = ["schtasks", "/Create", "/TN", name, "/TR", app_command(), "/SC", "DAILY", "/ST", at, "/F"]
    try:
        r = _run_capture(cmd, timeout=40)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"创建计划任务失败：{exc}"}
    if r.returncode != 0:
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        return {"ok": False, "error": out[:500] or f"返回码 {r.returncode}"}
    _apply_task_settings(name)
    info = task_info(force=True, name=name)
    return {"ok": bool(info.get("installed")), "task": info}


def uninstall_task(name: str = TASK_NAME) -> dict:
    try:
        r = _run_capture(["schtasks", "/Delete", "/TN", name, "/F"], timeout=30)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"删除计划任务失败：{exc}"}
    ok = r.returncode == 0
    info = task_info(force=True, name=name)
    return {"ok": ok, "task": info, "error": "" if ok else ((r.stdout or "") + (r.stderr or "")).strip()[:300]}


def setup_state() -> dict:
    """首页「能不能用」检查：校园网 / 登录 / 钉钉 / 每晚任务。"""
    cfg = load_cfg()
    base = str(_get(cfg, "api.base_url") or "https://sportmeta.hdu.edu.cn/book")
    probe = _http_probe(base + "/client/post_server_time")
    checks = []
    checks.append(
        {
            "key": "campus",
            "title": "校园网",
            "ok": bool(probe.get("ok")),
            "detail": "已连上学校网络" if probe.get("ok") else "连不上学校服务器，请先连校园网（或学校的 VPN）",
        }
    )
    ti = token_info()
    left = ti.get("left_min")
    login_ok = bool(ti.get("exists")) and left is not None and left > 0
    if not ti.get("exists"):
        detail = "还没登录，点「重新登录」"
    elif login_ok:
        detail = f"已登录 {ti.get('nickname') or ''}，还能用 {int(left // 60)} 小时 {int(left % 60)} 分钟"
    else:
        detail = "登录过期了，点「重新登录」"
    checks.append({"key": "login", "title": "钉钉登录", "ok": login_ok, "detail": detail})
    try:
        rt = refresh_tool()
        frames = rt._enum_frames()
        ding_ok = bool(frames)
    except Exception as exc:  # noqa: BLE001
        ding_ok, detail = False, f"检查钉钉失败：{exc}"
    else:
        detail = "钉钉已打开，能自动刷新登录" if ding_ok else "钉钉没打开，自动抢场前请先打开并登录钉钉"
    checks.append({"key": "dingtalk", "title": "钉钉客户端", "ok": ding_ok, "detail": detail})
    ti_task = task_info()
    checks.append(
        {
            "key": "task",
            "title": "每晚自动抢场",
            "ok": bool(ti_task.get("installed")),
            "detail": "已开启，每天 19:52 自动准备" if ti_task.get("installed") else "还没开启，点下面的开关",
        }
    )
    return {"checks": checks, "ready": all(c["ok"] for c in checks), "task": ti_task}


# ---------------- 我的预约 ----------------
def orders_view() -> dict:
    """查这个人名下还没过期的预约（给「最近预约」卡片用）。"""
    cfg = load_cfg()
    from src.adapters.hdu_real import HduAdapter

    adapter = HduAdapter(cfg)
    adapter.login()
    rows = adapter.orders()
    today = time.strftime("%Y-%m-%d")
    out = []
    for o in rows:
        day = str(o.get("order_date") or "")
        if not day or day < today:
            continue
        out.append(
            {
                "order_num": str(o.get("order_num") or ""),
                "date": day,
                "start": str(o.get("start_time") or ""),
                "end": str(o.get("end_time") or ""),
                "court": f"{o.get('site_id')}号场",
                "venue": str(o.get("venue_name") or ""),
                "with_friends": bool(o.get("with_friends")),
                "verified": bool(o.get("verified")),
            }
        )
    out.sort(key=lambda r: (r["date"], r["start"]))
    return {"orders": out}


def cancel_booking(order_num: str) -> dict:
    cfg = load_cfg()
    from src.adapters.hdu_real import HduAdapter

    adapter = HduAdapter(cfg)
    adapter.login()
    res = adapter.cancel(str(order_num))
    return {"ok": bool(res.ok), "message": res.message}


# ---------------- 诊断 ----------------
def _http_probe(url: str, payload: dict | None = None, timeout: float = 6.0) -> dict:
    import urllib.error
    import urllib.request

    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            return {"ok": True, "status": resp.status, "ms": round((time.time() - t0) * 1000), "body": body[:300]}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": exc.code, "ms": round((time.time() - t0) * 1000), "body": exc.read().decode("utf-8", "replace")[:300]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": 0, "ms": round((time.time() - t0) * 1000), "body": repr(exc)}


def diagnose(kind: str) -> dict:
    if kind == "campus":
        cfg = load_cfg()
        base = str(_get(cfg, "api.base_url") or "https://sportmeta.hdu.edu.cn/book")
        return {"kind": kind, "result": _http_probe(base + "/client/post_server_time")}
    if kind == "token":
        info = token_info()
        if not info.get("exists"):
            return {"kind": kind, "result": {"ok": False, "body": "没有 token 文件"}}
        cfg = load_cfg()
        base = str(_get(cfg, "api.base_url") or "https://sportmeta.hdu.edu.cn/book")
        res = _http_probe(base + "/client/post_order_info", {"openid": info["openid"]})
        return {"kind": kind, "result": res, "token": info}
    if kind == "serversync":
        cfg = load_cfg()
        from src.adapters.hdu_real import HduAdapter

        adapter = HduAdapter(cfg)
        adapter.login()
        offset = adapter.server_offset()
        local = time.time()
        return {"kind": kind, "result": {"ok": True, "offset_ms": round(offset * 1000), "local": time.strftime("%H:%M:%S", time.localtime(local))}}
    if kind == "dingtalk":
        rt = refresh_tool()
        hwnds = rt._enum_frames()
        procs = subprocess.run(["tasklist", "/FI", "IMAGENAME eq DingTalk.exe", "/FO", "CSV", "/NH"], capture_output=True, text=True, encoding="gbk", errors="replace").stdout
        return {"kind": kind, "result": {"ok": bool(hwnds), "windows": [int(h) for h in hwnds], "process": procs.strip()[:300]}}
    raise ValueError("未知诊断类型: " + kind)


# ---------------- 日志 ----------------
def log_files() -> list[dict]:
    out = []
    if not LOG_DIR.exists():
        return out
    for p in sorted(LOG_DIR.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True):
        out.append({"name": p.name, "mtime": time.strftime("%m-%d %H:%M", time.localtime(p.stat().st_mtime)), "size": p.stat().st_size})
    return out[:30]


def tail_log(name: str | None = None, n: int = 300) -> dict:
    files = [p for p in LOG_DIR.glob("*.log")] if LOG_DIR.exists() else []
    if not files:
        return {"name": "", "lines": []}
    if name:
        target = LOG_DIR / name
    else:
        target = max(files, key=lambda p: p.stat().st_mtime)
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"name": str(target), "lines": [f"读取失败: {exc!r}"]}
    lines = text.splitlines()[-n:]
    return {"name": target.name, "lines": lines}
