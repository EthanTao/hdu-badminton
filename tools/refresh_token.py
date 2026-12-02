# -*- coding: utf-8 -*-
r"""刷新「场馆速约」token：在钉钉 PC 里重开微应用标签页，然后从 localStorage 抓最新 JWT。

原理（2026-12-02 实测）：
  - 钉钉主窗口里「工作台 → 全部应用 → 未分组应用 → 场馆速约」打开的是内置 CEF 标签页；
  - boot 页 mounted 时无条件执行 dingtalk_login，所以重开标签页就会拿到新 token；
  - 点页面上的刷新按钮无效（会掉成 guest），必须 Ctrl+W 关闭标签页再点磁贴重开；
  - 新 token 写进 %LOCALAPPDATA%\DingTalk_133\Default\Local Storage\leveldb\。

用法:
    python tools/refresh_token.py            # 刷新并写 state/token.json
    python tools/refresh_token.py --dry      # 只打印窗口信息和计划，不动手
"""
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request

BASE = "https://sportmeta.hdu.edu.cn/book"
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
JWT_RE = re.compile(rb"eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")
STATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "state", "token.json")
DINGTALK_LS = os.path.join(os.environ.get("LOCALAPPDATA", ""), "DingTalk_133", "Default", "Local Storage")

user32 = ctypes.WinDLL("user32", use_last_error=True)

# 窗口几何：逻辑坐标（本进程 DPI-unaware，与 PowerShell 脚本一致）
WIN_X, WIN_Y, WIN_W, WIN_H = 8, 4, 1400, 1128
# 点击坐标（逻辑坐标，均在 1400x1128 布局下标定过）
POS_TILE = (300, 885)        # 未分组应用里的「场馆速约」磁贴
POS_WORKBENCH = (92, 198)    # 左侧导航「工作台」
POS_TAB_UNGROUPED = (764, 591)  # 「未分组应用」tab

EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def _class_name(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _title(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


DINGTALK_EXES = [
    r"D:\DingDing\main\current_new\DingTalk.exe",
]


def _launch_dingtalk():
    """主窗口被关掉（只剩托盘进程）时，重新运行 DingTalk.exe 会唤回主窗口。"""
    import subprocess
    for exe in DINGTALK_EXES:
        if os.path.exists(exe):
            try:
                subprocess.Popen([exe], close_fds=True)
            except OSError as exc:
                print(f"[window] 拉起钉钉失败: {exc!r}")
                continue
            return exe
    return None


def _enum_frames():
    found = []

    def cb(hwnd, _):
        if _class_name(hwnd) == "StandardFrame_DingTalk":
            found.append(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return found


def find_dingtalk(wait_s=45):
    """找钉钉主窗口；找不到就自己拉起钉钉并等窗口出现（token 任务是无人值守跑的）。"""
    found = _enum_frames()
    if found:
        return found[0]
    exe = _launch_dingtalk()
    if not exe:
        raise SystemExit("找不到钉钉主窗口（StandardFrame_DingTalk），也没有找到 DingTalk.exe")
    print(f"[window] 没找到钉钉主窗口，已重新拉起 {exe}，等待窗口出现…")
    deadline = time.time() + wait_s
    while time.time() < deadline:
        time.sleep(2)
        found = _enum_frames()
        if found:
            print(f"[window] 主窗口已出现 hwnd={found[0]}，再等 3s 让界面就绪")
            time.sleep(3)
            return found[0]
    raise SystemExit(f"拉起钉钉后 {wait_s}s 内仍没有主窗口，请手动登录钉钉")


def rect(hwnd):
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def setup_window(hwnd):
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    time.sleep(0.2)
    user32.SetWindowPos(hwnd, 0, WIN_X, WIN_Y, WIN_W, WIN_H, 0x0004)  # SWP_NOZORDER
    time.sleep(0.2)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.4)


def key(vk, up=False):
    user32.keybd_event(vk, 0, 0x0002 if up else 0, 0)


def ctrl_w():
    key(0x11)
    time.sleep(0.08)
    key(0x57)
    time.sleep(0.06)
    key(0x57, up=True)
    time.sleep(0.06)
    key(0x11, up=True)


def click(x, y):
    user32.SetCursorPos(x, y)
    time.sleep(0.15)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.06)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.15)


# ---------------- token 扫描 ----------------
def decode_payload(tok):
    try:
        b = tok.split(".")[1]
        b += "=" * (-len(b) % 4)
        return json.loads(base64.urlsafe_b64decode(b))
    except Exception:
        return {}


def scan_tokens():
    out = {}
    if not os.path.isdir(DINGTALK_LS):
        raise SystemExit("钉钉 localStorage 目录不存在: " + DINGTALK_LS)
    for dirpath, dirnames, filenames in os.walk(DINGTALK_LS):
        dirnames[:] = [d for d in dirnames if d not in ("Cache", "Code Cache", "GPUCache")]
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            try:
                with open(p, "rb") as f:
                    blob = f.read()
            except OSError:
                continue
            for m in JWT_RE.findall(blob):
                tok = m.decode()
                payload = decode_payload(tok)
                if "openid" in payload and "exp" in payload:
                    out[tok] = payload["exp"]
    return out


def verify(tok, openid):
    body = json.dumps({"openid": openid}).encode()
    req = urllib.request.Request(BASE + "/client/post_order_info", data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + tok)
    try:
        with urllib.request.urlopen(req, timeout=15, context=CTX) as r:
            return r.status == 200, r.read().decode("utf-8", "replace")[:200]
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: " + e.read().decode("utf-8", "replace")[:200]
    except Exception as e:
        return False, repr(e)


def load_state():
    try:
        return json.loads(open(STATE, encoding="utf-8").read())
    except Exception:
        return {}


def save_state(openid, tok, exp, nickname, phone):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    data = {
        "token": tok,
        "openid": openid,
        "phone": phone,
        "nickname": nickname,
        "exp": exp,
        "obtained_at": int(time.time() * 1000),
        "note": "scraped from DingTalk localStorage by tools/refresh_token.py",
    }
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("[token] 已写入", STATE)


def _if_needed_minutes() -> int:
    """--if-needed N：现有 token 剩余有效时间 > N 分钟就跳过（计划任务用，避免无谓打扰）。"""
    if "--if-needed" not in sys.argv:
        return 0
    i = sys.argv.index("--if-needed")
    try:
        return int(sys.argv[i + 1])
    except (IndexError, ValueError):
        return 0


APP_URL = "https://sportmeta.hdu.edu.cn/book/dingtalk/"


def deeplink_url():
    from urllib.parse import quote
    return "dingtalk://dingtalkclient/page/link?url=" + quote(APP_URL, safe="") + "&pc_slide=true"


def deeplink_refresh(target_exp, state, attempts=2, wait_s=25):
    """用 dingtalk:// 深链在钉钉内部打开微应用 -> 自动免登 -> 从 leveldb 抓新 token。

    2026-12-02 实测：不需要窗口在前台、不需要点任何控件，约 8-12 秒出现新 JWT。
    """
    for attempt in range(1, attempts + 1):
        url = deeplink_url()
        print(f"[deeplink] 第 {attempt}/{attempts} 次打开微应用: {url}")
        try:
            os.startfile(url)
        except OSError as exc:
            print(f"[deeplink] 打开失败: {exc!r}")
            return False
        deadline = time.time() + wait_s
        while time.time() < deadline:
            time.sleep(1.0)
            hits = scan_tokens()
            mine = {t: e for t, e in hits.items() if e > target_exp}
            if not mine:
                continue
            tok = max(mine, key=lambda t: mine[t])
            exp = mine[tok]
            payload = decode_payload(tok)
            openid = str(payload.get("openid") or "")
            ok, detail = verify(tok, openid)
            print(f"[deeplink] 新 token exp={exp} ({time.strftime('%H:%M:%S', time.localtime(exp))}) openid={openid} verify={ok} {detail if not ok else ''}")
            if ok:
                save_state(openid, tok, exp, state.get("nickname", ""), state.get("phone", ""))
                print("[done] token 刷新成功（深链）")
                return True
        print(f"[deeplink] {wait_s}s 内没拿到可用新 token")
    return False


def main():
    need = _if_needed_minutes()
    if need:
        st = load_state()
        exp = int(st.get("exp") or 0)
        if not exp and st.get("token"):
            exp = int(decode_payload(st["token"]).get("exp") or 0)
        left = (exp - time.time()) / 60
        if left > need:
            print(f"[skip] token 还剩 {left:.0f} 分钟（> {need}），不用刷新")
            return
        print(f"[run] token 只剩 {left:.0f} 分钟，开始刷新")
    dry = "--dry" in sys.argv
    state = load_state()
    old_exp = int(state.get("exp") or 0)
    if not old_exp and state.get("token"):
        old_exp = int(decode_payload(str(state["token"])).get("exp") or 0)
    if dry:
        print("[dry] 计划：先试 dingtalk:// 深链打开微应用抓新 token（约 10s，不点控件）")
        print("[dry] 深链失败则回退：Ctrl+W 关标签 -> 点磁贴", POS_TILE, "-> 等 10s -> 扫 leveldb -> 校验 -> 写 state")
        return
    print("[deeplink] 优先用 dingtalk:// 深链打开微应用（无需窗口在前台/无需点击）")
    if deeplink_refresh(old_exp, state):
        return
    print("[deeplink] 深链没拿到新 token，回退到模拟点击方案")
    hwnd = find_dingtalk()
    x, y, w, h = rect(hwnd)
    print(f"[window] hwnd={hwnd} rect=({x},{y},{w}x{h}) title={_title(hwnd)!r}")
    print("[window] 固定为", (WIN_X, WIN_Y, WIN_W, WIN_H))
    setup_window(hwnd)
    x, y, w, h = rect(hwnd)
    print("[window] now", (x, y, w, h))

    before = scan_tokens()
    best = max(before.values()) if before else 0
    print(f"[scan] 现有 {len(before)} 个候选，最新 exp={best} ({time.strftime('%H:%M:%S', time.localtime(best)) if best else '-'})，state.exp={old_exp}")
    if dry:
        print("[dry] 计划：Ctrl+W 关标签 -> 点磁贴", POS_TILE, "-> 等 10s -> 扫 leveldb -> 校验 -> 写 state")
        return

    target_exp = max(old_exp, best)
    for attempt, pos in enumerate([POS_TILE, None], 1):
        print(f"[run] 第 {attempt} 次刷新")
        ctrl_w()
        time.sleep(1.5)
        if pos is None:  # 回退：从工作台重新导航
            click(*POS_WORKBENCH)
            time.sleep(1.8)
            click(*POS_TAB_UNGROUPED)
            time.sleep(1.2)
            pos = POS_TILE
        click(*pos)
        time.sleep(11)
        hits = scan_tokens()
        mine = {t: e for t, e in hits.items() if e > target_exp}
        if not mine:
            print("[run] 没扫到新 token")
            continue
        tok = max(mine, key=lambda t: mine[t])
        exp = mine[tok]
        payload = decode_payload(tok)
        openid = str(payload.get("openid") or "")
        ok, detail = verify(tok, openid)
        print(f"[run] 新 token exp={exp} ({time.strftime('%H:%M:%S', time.localtime(exp))}) openid={openid} verify={ok} {detail if not ok else ''}")
        if ok:
            save_state(openid, tok, exp, state.get("nickname", ""), state.get("phone", ""))
            print("[done] token 刷新成功")
            return
    raise SystemExit("[fail] 两次尝试都没拿到可用新 token，请手动在钉钉工作台打开「场馆速约」后再跑一次")


if __name__ == "__main__":
    main()
