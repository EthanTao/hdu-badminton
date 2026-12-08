# -*- coding: utf-8 -*-
r"""电脑端 token 工具：确保 token 新鲜 → 校验 → 编码 payload → 局域网页面 / 二维码 / 纯文本。

payload 是 JSON {"v":1,"token":...,"openid":...,"nickname":...,"phone":...,"exp":...}，
经 json.dumps(ensure_ascii=False, separators=(",", ":")) → UTF-8 → base64url（无 padding），
与 mobile/book.html 里 JS 的 decodePayload / encodePayload 逐字节一致。

用法::

    python tools/mobile_token.py              # 默认：确保 token、校验、起局域网服务、出二维码
    python tools/mobile_token.py --plain      # 兜底：打印 payload、写 state/token_payload.txt、出裸 payload 二维码
    python tools/mobile_token.py --check      # 只校验 token 并打印剩余分钟
    python tools/mobile_token.py --port 8787 --host 0.0.0.0

安全约定：
  - 页面服务只读 GET（/ 与 /book.html），日志一律不打印 URL（URL 可能带 payload）；
  - 默认模式下 payload 只进 URL fragment（浏览器不会把 fragment 发给服务器）和终端二维码；
  - --plain 会明文打印 payload 并写 state/token_payload.txt，用完即删，别截图/转发；
  - 页面仅校园网可达，手机必须连校园网。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

PROJ = Path(__file__).resolve().parent.parent
STATE_PATH = PROJ / "state" / "token.json"
PAYLOAD_PATH = PROJ / "state" / "token_payload.txt"
BOOK_PATH = PROJ / "mobile" / "book.html"
REFRESH_SCRIPT = PROJ / "tools" / "refresh_token.py"

BASE = "https://sportmeta.hdu.edu.cn/book"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8787
DEFAULT_NEED_S = 3 * 60 * 60  # 3 小时：保证 20:00 执行时 token 不过期


# ---------------- payload 编解码 ----------------
def encode_payload(payload: dict[str, Any]) -> str:
    """payload → JSON（不转义中文、紧凑分隔符）→ UTF-8 → base64url（去掉 '='）。

    与 mobile/book.html 里的 JS encodePayload 必须逐字节一致：
    JSON.stringify 不转义非 ASCII、不加空格，之后按 base64url 编码。
    """
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def build_payload(token_state: dict[str, Any]) -> dict[str, Any]:
    """从 state/token.json 只取手机需要的字段，字段顺序固定为 v,token,openid,nickname,phone,exp。"""
    try:
        exp = int(token_state.get("exp") or 0)
    except (TypeError, ValueError):
        exp = 0
    return {
        "v": 1,
        "token": str(token_state.get("token") or ""),
        "openid": str(token_state.get("openid") or ""),
        "nickname": str(token_state.get("nickname") or ""),
        "phone": str(token_state.get("phone") or ""),
        "exp": exp,
    }


def write_payload_file(payload_b64: str, path: str | os.PathLike[str] | None = None) -> Path:
    """把 payload 写入文件（默认 state/token_payload.txt），尽力设 0o600。"""
    target = Path(path) if path is not None else PAYLOAD_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(payload_b64 + "\n", encoding="ascii")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass  # Windows 上 chmod 只能改只读位，尽力而为
    return target


# ---------------- token 状态 ----------------
def load_state(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """读 state/token.json；不存在/损坏时返回空 dict（不抛异常）。"""
    target = Path(path) if path is not None else STATE_PATH
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _jwt_payload(token: str) -> dict[str, Any]:
    """从 JWT 第二段里解出 payload（只用于兜底取 exp，不校验签名）。"""
    try:
        part = token.split(".")[1]
        padded = part + "=" * (-len(part) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _token_exp(state: dict[str, Any]) -> int:
    """token 过期时间（unix 秒）：优先 state['exp']，缺失时退回 JWT payload 的 exp。"""
    try:
        exp = int(state.get("exp") or 0)
    except (TypeError, ValueError):
        exp = 0
    if exp:
        return exp
    try:
        return int(_jwt_payload(str(state.get("token") or "")).get("exp") or 0)
    except (TypeError, ValueError):
        return 0


def token_expiring(state: dict[str, Any], need_s: int = DEFAULT_NEED_S, now: float | None = None) -> bool:
    """token 缺失、已过期或剩余时间 <= need_s 秒 → True。

    与 tools/refresh_token.py 的 --if-needed 语义对齐：那边是 left > need 才跳过刷新。
    """
    exp = _token_exp(state)
    if exp <= 0:
        return True
    current = time.time() if now is None else float(now)
    return exp - current <= need_s


def remaining_minutes(state: dict[str, Any], now: float | None = None) -> float:
    """token exp 剩余分钟数（可能为负）。"""
    exp = _token_exp(state)
    current = time.time() if now is None else float(now)
    return (exp - current) / 60.0


def ensure_token(need_s: int = DEFAULT_NEED_S, *, state_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """确保 state/token.json 里的 token 剩余时间 > need_s；否则调 refresh_token.py 刷新后重读。

    刷新失败（非零退出）或刷新后仍不可用 → RuntimeError。
    """
    path = Path(state_path) if state_path is not None else STATE_PATH
    state = load_state(path)
    if state.get("token") and not token_expiring(state, need_s):
        return state
    minutes = max(1, need_s // 60)
    print(f"[token] 缺失或快过期，调用 tools/refresh_token.py --if-needed {minutes}")
    cmd = [sys.executable, str(REFRESH_SCRIPT), "--if-needed", str(minutes)]
    proc = subprocess.run(cmd, cwd=str(PROJ))
    if proc.returncode != 0:
        raise RuntimeError(f"刷新 token 失败（refresh_token.py 退出码 {proc.returncode}）")
    state = load_state(path)
    if not state.get("token") or token_expiring(state, need_s):
        raise RuntimeError("刷新后 token 仍不可用，请确认钉钉已登录并重试")
    return state


# ---------------- token 校验 ----------------
def validate_token(state: dict[str, Any], post: Callable[..., Any] | None = None) -> tuple[bool, str]:
    """POST /client/post_order_info {openid} 校验 token；200 且响应含 order_info 列表 → 通过。

    post 默认在调用时取 httpx.post（便于测试 monkeypatch httpx.post）。
    """
    token = str(state.get("token") or "")
    openid = str(state.get("openid") or "")
    if not token or not openid:
        return False, "state/token.json 缺 token 或 openid"
    poster = post if post is not None else httpx.post
    try:
        resp = poster(
            BASE + "/client/post_order_info",
            json={"openid": openid},
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
            timeout=15.0,
        )
    except Exception as exc:  # 网络错误/超时：转成失败信息，不让 traceback 打断
        return False, f"请求异常：{exc!r}"
    if resp.status_code != 200:
        return False, f"HTTP {resp.status_code}"
    try:
        body = resp.json()
    except Exception:
        return False, "响应不是 JSON"
    orders = body.get("order_info") if isinstance(body, dict) else None
    if not isinstance(orders, list):
        return False, "响应缺 order_info 列表"
    return True, f"ok（已有 {len(orders)} 条订单记录）"


# ---------------- 局域网探测 ----------------
def lan_ipv4() -> str:
    """用 UDP connect 8.8.8.8:80 的 getsockname 取本机局域网 IPv4；失败返回 127.0.0.1。

    UDP connect 不发包，只让内核选出口网卡与源地址；无路由时回退环回地址。
    """
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = str(sock.getsockname()[0])
    except OSError:
        return "127.0.0.1"
    finally:
        if sock is not None:
            sock.close()
    return ip if ip and ip != "0.0.0.0" else "127.0.0.1"


# ---------------- 局域网服务 ----------------
def make_handler(payload_b64: str, book_path: str | os.PathLike[str]) -> type[BaseHTTPRequestHandler]:
    """造一个只读 GET 的 handler：

    - GET / → 302 到 /book.html#p=<payload>（payload 放 fragment，不回传服务器）；
    - GET /book.html → 200 text/html，内容为 book_path 文件；
    - 其它路径 → 404；只实现 GET，写方法一律 501。
    """
    book = Path(book_path)
    redirect_location = "/book.html#p=" + payload_b64

    class Handler(BaseHTTPRequestHandler):
        server_version = "HduMobileToken/1.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # 默认实现会写 self.path；若有人把 payload 塞进 query 就会落盘，故整体静音。
            return

        def _send(self, status: int, body: bytes = b"", content_type: str = "text/plain; charset=utf-8") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler 约定)
            path = urlsplit(self.path).path
            if path == "/":
                self.send_response(302)
                self.send_header("Location", redirect_location)
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            if path == "/book.html":
                try:
                    raw = book.read_bytes()
                except OSError:
                    self._send(404, b"book.html missing\n")
                    return
                self._send(200, raw, "text/html; charset=utf-8")
                return
            self._send(404, b"not found\n")

    return Handler


def make_server(
    handler: type[BaseHTTPRequestHandler],
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> ThreadingHTTPServer:
    """创建 ThreadingHTTPServer（多线程，慢客户端不互相阻塞）。"""
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def serve_in_thread(server: ThreadingHTTPServer) -> threading.Thread:
    """daemon 线程里跑 serve_forever，进程退出时不会挂住。"""
    thread = threading.Thread(target=server.serve_forever, name="mobile-token-http", daemon=True)
    thread.start()
    return thread


# ---------------- 二维码 ----------------
def _load_segno() -> Any | None:
    """可选依赖：装了返回 segno 模块，没装返回 None。"""
    try:
        import segno
    except ImportError:
        return None
    return segno


def render_qr(text: str) -> bool:
    """在终端渲染二维码；segno 缺失/渲染失败时打印提示并返回 False，不抛异常。"""
    segno = _load_segno()
    if segno is None:
        print("未安装 segno，用文本就行（可选：pip install segno）")
        return False
    try:
        qr = segno.make(text, error="m")
        qr.terminal(compact=True)
    except Exception as exc:
        print(f"二维码渲染失败：{exc!r}；用文本就行")
        return False
    return True


# ---------------- 运行模式 ----------------
def run_server(
    payload_b64: str,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    book_path: str | os.PathLike[str] | None = None,
) -> int:
    """起局域网服务并阻塞；返回进程退出码（0 正常，3 文件/端口问题）。"""
    book = Path(book_path) if book_path is not None else BOOK_PATH
    if not book.exists():
        print(f"[fail] 找不到页面文件 {book}；先把 mobile/book.html 放到该位置")
        return 3
    handler = make_handler(payload_b64, book)
    try:
        server = make_server(handler, host, port)
    except OSError as exc:
        print(f"[fail] 监听 {host}:{port} 失败：{exc!r}（端口被占用？换 --port）")
        return 3
    serve_in_thread(server)
    ip = lan_ipv4()
    url = f"http://{ip}:{port}/"
    print(f"[serve] 监听 {host}:{port}，手机访问 {url}")
    print(f"[serve] 手机需连校园网；Windows 防火墙要放行 {port}/TCP 入站")
    print("[serve] 只读 GET；Ctrl+C 停止")
    render_qr(url)
    print("[serve] 扫不出/打不开：改用 --plain 手动粘贴 payload（裸 payload 二维码更短）")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[serve] 收到 Ctrl+C，正在停止")
    finally:
        server.shutdown()
        server.server_close()
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """解析命令行参数（独立成函数便于测试）。"""
    parser = argparse.ArgumentParser(description="电脑端 token 工具：校验 token、产 payload、局域网服务、二维码。")
    parser.add_argument("--plain", action="store_true", help="只打印 payload 并写 state/token_payload.txt，不起服务")
    parser.add_argument("--check", action="store_true", help="只校验 token 并打印剩余分钟")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"局域网服务端口（默认 {DEFAULT_PORT}）")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"监听地址（默认 {DEFAULT_HOST}）")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI 入口；返回进程退出码。"""
    args = parse_args(argv)
    try:
        if args.check:
            state = load_state()
            if not state.get("token"):
                print("[fail] state/token.json 不存在，先跑 python tools/refresh_token.py")
                return 2
            ok, detail = validate_token(state)
            print(f"[check] {'通过' if ok else '失败'}：{detail}；token 剩余 {remaining_minutes(state):.0f} 分钟")
            return 0 if ok else 2

        state = ensure_token()
        ok, detail = validate_token(state)
        if not ok:
            print(f"[fail] token 校验失败：{detail}")
            return 2
        print(f"[token] 校验通过：{detail}；剩余 {remaining_minutes(state):.0f} 分钟")

        payload_b64 = encode_payload(build_payload(state))
        if args.plain:
            print("[plain] payload（base64url，无 padding）:")
            print(payload_b64)
            target = write_payload_file(payload_b64)
            print(f"[plain] 已写入 {target}（明文，用完即删）")
            render_qr(payload_b64)
            print("[plain] 手机页面选「粘贴 token」粘贴上面这行文本")
            return 0

        return run_server(payload_b64, host=args.host, port=args.port)
    except RuntimeError as exc:
        print(f"[fail] {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
