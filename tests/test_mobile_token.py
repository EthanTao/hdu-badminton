"""tools.mobile_token 的离线测试：payload 编解码、token 过期判定、token 校验（mock httpx）、
本地服务（127.0.0.1 线程服务）与 CLI 参数。

不联网：validate_token 一律 monkeypatch httpx.post；HTTP 服务只绑定 127.0.0.1。
"""
from __future__ import annotations

import base64
import http.client
import json
import string
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import mobile_token as mt  # noqa: E402

STATE: dict[str, Any] = {
    "token": "eyJhbGciOiJIUzI1NiJ9.eyJvcGVuaWQiOiIyNTIwMDIyNiIsImV4cCI6MTc5NjU4NDcxNH0.c2ln",
    "openid": "25200226",
    "nickname": "陶奕丞",
    "phone": "13867888707",
    "exp": 1796584714,
}


# ---------------- payload 编解码 ----------------
def test_encode_payload_roundtrip_chinese_and_format() -> None:
    payload = mt.build_payload(STATE)
    b64 = mt.encode_payload(payload)

    # base64url：无 padding、字符集只有 [A-Za-z0-9_-]
    assert "=" not in b64
    assert set(b64) <= set(string.ascii_letters + string.digits + "-_")

    raw = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
    text = raw.decode("utf-8")
    # 逐字节固定格式：中文不转义、无空格、字段顺序固定（与 JS encodePayload 一致）
    assert text == (
        '{"v":1,"token":"' + STATE["token"] + '","openid":"25200226",'
        '"nickname":"陶奕丞","phone":"13867888707","exp":1796584714}'
    )
    assert json.loads(text) == payload


def test_build_payload_keeps_only_known_fields() -> None:
    out = mt.build_payload({**STATE, "obtained_at": 123, "extra": "ignored"})

    assert list(out) == ["v", "token", "openid", "nickname", "phone", "exp"]
    assert out["v"] == 1
    assert isinstance(out["exp"], int)
    assert "extra" not in out
    assert "obtained_at" not in out


def test_build_payload_tolerates_bad_exp() -> None:
    out = mt.build_payload({"exp": "not-a-number"})
    assert out["exp"] == 0


def test_write_payload_file(tmp_path: Path) -> None:
    path = mt.write_payload_file("abc_-", path=tmp_path / "token_payload.txt")
    assert path.read_text(encoding="ascii") == "abc_-\n"


# ---------------- token 过期判定 ----------------
def test_token_expiring_boundary() -> None:
    now = 1_800_000_000
    assert mt.token_expiring({"exp": now + 10800}, now=now) is True   # 剩余恰好等于阈值 → 需刷新
    assert mt.token_expiring({"exp": now + 10801}, now=now) is False  # 多 1 秒 → 不用刷新
    assert mt.token_expiring({"exp": now}, now=now) is True
    assert mt.token_expiring({"exp": now - 60}, now=now) is True
    assert mt.token_expiring({}, now=now) is True
    assert mt.token_expiring({"exp": 0, "token": "bad.token"}, now=now) is True


def test_token_expiring_falls_back_to_jwt_exp() -> None:
    def jwt(exp: int) -> str:
        def seg(obj: dict[str, Any]) -> str:
            return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

        return f"{seg({'alg': 'HS256'})}.{seg({'openid': 'x', 'exp': exp})}.sig"

    assert mt.token_expiring({"token": jwt(int(time.time()) + 5 * 3600)}) is False
    assert mt.token_expiring({"token": jwt(int(time.time()) - 60)}) is True


def test_remaining_minutes() -> None:
    now = 1_800_000_000
    assert mt.remaining_minutes({"exp": now + 600}, now=now) == pytest.approx(10.0)


# ---------------- 刷新（不真跑 refresh_token.py） ----------------
def test_ensure_token_skips_refresh_when_fresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_path = tmp_path / "token.json"
    fresh = {"token": "fresh-token", "openid": "o", "exp": int(time.time()) + 4 * 3600}
    state_path.write_text(json.dumps(fresh, ensure_ascii=False), encoding="utf-8")

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("token 新鲜时不应调用 refresh_token.py")

    monkeypatch.setattr(mt.subprocess, "run", boom)
    state = mt.ensure_token(state_path=state_path)
    assert state["token"] == "fresh-token"


def test_ensure_token_refreshes_when_expiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_path = tmp_path / "token.json"
    state_path.write_text(json.dumps({"token": "old", "openid": "o", "exp": int(time.time()) - 60}), encoding="utf-8")
    new_state = {"token": "new-token", "openid": "o", "nickname": "n", "phone": "p", "exp": int(time.time()) + 4 * 3600}
    calls: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kwargs: Any) -> Any:
        calls["cmd"] = cmd
        calls["kwargs"] = kwargs
        state_path.write_text(json.dumps(new_state, ensure_ascii=False), encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(mt.subprocess, "run", fake_run)
    state = mt.ensure_token(state_path=state_path)

    assert state["token"] == "new-token"
    cmd = calls["cmd"]
    assert cmd[0] == sys.executable
    assert str(cmd[1]).endswith("refresh_token.py")
    assert cmd[2:] == ["--if-needed", "180"]
    assert calls["kwargs"]["cwd"] == str(mt.PROJ)


def test_ensure_token_raises_when_refresh_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mt.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))
    with pytest.raises(RuntimeError, match="刷新 token 失败"):
        mt.ensure_token(state_path=tmp_path / "missing.json")


def test_ensure_token_raises_when_refresh_leaves_bad_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mt.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0))
    with pytest.raises(RuntimeError, match="仍不可用"):
        mt.ensure_token(state_path=tmp_path / "missing.json")


# ---------------- token 校验（mock httpx） ----------------
class FakeResponse:
    """假 httpx.Response：只实现 status_code 与 json()。"""

    def __init__(self, status_code: int, body: Any = None) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def test_validate_token_success(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, Any] = {}

    def fake_post(url: str, **kwargs: Any) -> FakeResponse:
        calls["url"] = url
        calls.update(kwargs)
        return FakeResponse(200, {"order_info": [{"order_num": "O1"}]})

    monkeypatch.setattr(mt.httpx, "post", fake_post)
    ok, detail = mt.validate_token(STATE)

    assert ok is True
    assert "ok" in detail
    assert calls["url"] == "https://sportmeta.hdu.edu.cn/book/client/post_order_info"
    assert calls["json"] == {"openid": "25200226"}
    assert calls["headers"]["Authorization"] == "Bearer " + STATE["token"]
    assert calls["headers"]["Content-Type"] == "application/json"
    assert calls["timeout"] == 15.0


def test_validate_token_http_401(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mt.httpx, "post", lambda *a, **k: FakeResponse(401, {"error": "无效 token"}))
    ok, detail = mt.validate_token(STATE)
    assert ok is False
    assert "401" in detail


def test_validate_token_missing_order_info(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mt.httpx, "post", lambda *a, **k: FakeResponse(200, {"code": 0}))
    ok, detail = mt.validate_token(STATE)
    assert ok is False
    assert "order_info" in detail


def test_validate_token_bad_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mt.httpx, "post", lambda *a, **k: FakeResponse(200, ValueError("not json")))
    ok, detail = mt.validate_token(STATE)
    assert ok is False
    assert "JSON" in detail


def test_validate_token_network_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_error(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(mt.httpx, "post", raise_error)
    ok, detail = mt.validate_token(STATE)
    assert ok is False
    assert "boom" in detail


def test_validate_token_requires_token_and_openid(monkeypatch: pytest.MonkeyPatch) -> None:
    def should_not_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("缺字段时不应发请求")

    monkeypatch.setattr(mt.httpx, "post", should_not_call)
    assert mt.validate_token({"openid": "o"})[0] is False
    assert mt.validate_token({"token": "t"})[0] is False


# ---------------- 局域网 IP 探测 ----------------
class FakeSocket:
    def __init__(self, ip: str) -> None:
        self._ip = ip
        self.addr: Any = None
        self.closed = False

    def connect(self, addr: Any) -> None:
        self.addr = addr

    def getsockname(self) -> tuple[str, int]:
        return (self._ip, 12345)

    def close(self) -> None:
        self.closed = True


def test_lan_ipv4_uses_udp_route(monkeypatch: pytest.MonkeyPatch) -> None:
    sock = FakeSocket("192.168.101.10")
    monkeypatch.setattr(mt.socket, "socket", lambda *a, **k: sock)

    assert mt.lan_ipv4() == "192.168.101.10"
    assert sock.addr == ("8.8.8.8", 80)
    assert sock.closed is True


def test_lan_ipv4_falls_back_to_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise OSError("no route")

    monkeypatch.setattr(mt.socket, "socket", boom)
    assert mt.lan_ipv4() == "127.0.0.1"


def test_lan_ipv4_rejects_unspecified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mt.socket, "socket", lambda *a, **k: FakeSocket("0.0.0.0"))
    assert mt.lan_ipv4() == "127.0.0.1"


# ---------------- 本地 HTTP 服务 ----------------
@pytest.fixture()
def mobile_server(tmp_path: Path) -> Any:
    book = tmp_path / "book.html"
    book.write_bytes("<html><body>场馆速约</body></html>".encode("utf-8"))
    payload = mt.encode_payload(mt.build_payload(STATE))
    handler = mt.make_handler(payload, book)
    server = mt.make_server(handler, host="127.0.0.1", port=0)
    thread = mt.serve_in_thread(server)
    assert thread.daemon is True
    info = {"port": server.server_address[1], "payload": payload, "book": book}
    try:
        yield info
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def http_get(port: int, path: str) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers, body
    finally:
        conn.close()


def test_root_redirects_to_book_fragment(mobile_server: dict[str, Any]) -> None:
    status, headers, body = http_get(mobile_server["port"], "/")

    assert status == 302
    assert headers["location"] == "/book.html#p=" + mobile_server["payload"]
    assert headers["location"].startswith("/book.html#p=")
    assert "token" not in headers["location"]  # fragment 里是 base64url，不是明文 token
    assert body == b""


def test_book_html_served(mobile_server: dict[str, Any]) -> None:
    status, headers, body = http_get(mobile_server["port"], "/book.html")

    assert status == 200
    assert headers["content-type"].startswith("text/html")
    assert body == mobile_server["book"].read_bytes()


@pytest.mark.parametrize("path", ["/nope", "/../", "/book.html/extra", "/index.html", "/nope?p=leak"])
def test_unknown_paths_404(mobile_server: dict[str, Any], path: str) -> None:
    status, _headers, _body = http_get(mobile_server["port"], path)
    assert status == 404


def test_service_is_read_only(mobile_server: dict[str, Any]) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", mobile_server["port"], timeout=5)
    try:
        conn.request("POST", "/book.html", body=b"{}", headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        resp.read()
        assert resp.status >= 400  # 未实现写方法 → 501
    finally:
        conn.close()


# ---------------- 二维码降级与 CLI ----------------
def test_render_qr_without_segno(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(mt, "_load_segno", lambda: None)

    assert mt.render_qr("http://192.168.1.2:8787/") is False
    assert "未安装 segno，用文本就行" in capsys.readouterr().out


def test_parse_args_defaults() -> None:
    args = mt.parse_args([])
    assert args.plain is False
    assert args.check is False
    assert args.port == 8787
    assert args.host == "0.0.0.0"


def test_parse_args_plain_and_port() -> None:
    args = mt.parse_args(["--plain", "--port", "9001", "--host", "127.0.0.1"])
    assert args.plain is True
    assert args.port == 9001
    assert args.host == "127.0.0.1"
    assert mt.parse_args(["--check"]).check is True


def test_load_state_missing_and_bad(tmp_path: Path) -> None:
    assert mt.load_state(tmp_path / "none.json") == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    assert mt.load_state(bad) == {}


# ---------------- serve 模式：现场刷新 token ----------------
def _decode_payload(b64: str) -> dict[str, Any]:
    raw = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4))
    return json.loads(raw.decode("utf-8"))


def _write_state(path: Path, token: str = "tok-1", exp: int | None = None) -> dict[str, Any]:
    exp = int(time.time()) + 4 * 3600 if exp is None else exp
    state = {"token": token, "openid": "25200226", "nickname": "陶奕丞", "phone": "13867888707", "exp": exp}
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    return state


def test_dynamic_handler_redirects_with_fresh_payload(tmp_path: Path) -> None:
    book = tmp_path / "book.html"
    book.write_bytes(b"<html>x</html>")
    payload = mt.encode_payload(mt.build_payload(STATE))
    calls: list[int] = []

    def provider() -> str:
        calls.append(1)
        return payload

    server = mt.make_server(mt.make_handler(provider, book), host="127.0.0.1", port=0)
    thread = mt.serve_in_thread(server)
    try:
        status, headers, body = http_get(server.server_address[1], "/")
        assert status == 302
        assert headers["location"] == "/book.html#p=" + payload
        assert headers["referrer-policy"] == "no-referrer"
        assert body == b""
        assert len(calls) == 1  # 每次访问都现场取一次 payload
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_dynamic_handler_renders_503_when_refresh_fails(tmp_path: Path) -> None:
    book = tmp_path / "book.html"
    book.write_bytes(b"<html>x</html>")

    def boom() -> str:
        raise RuntimeError("钉钉没登录")

    server = mt.make_server(mt.make_handler(boom, book), host="127.0.0.1", port=0)
    thread = mt.serve_in_thread(server)
    try:
        status, headers, body = http_get(server.server_address[1], "/")
        assert status == 503
        assert headers["content-type"].startswith("text/html")
        text = body.decode("utf-8")
        assert "钉钉没登录" in text
        assert "python tools/refresh_token.py" in text
        assert "eyJ" not in text  # 错误页不泄露 token
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_payload_provider_reuses_cache_when_token_fresh(tmp_path: Path) -> None:
    state_path = tmp_path / "token.json"
    now = 1_800_000_000
    _write_state(state_path, "tok-fresh", now + 4 * 3600)
    seen: list[str] = []

    def validate(state: dict[str, Any]) -> tuple[bool, str]:
        seen.append(str(state.get("token")))
        return True, "ok"

    def no_ensure(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("token 还够用时不应该刷新")

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(mt, "ensure_token", no_ensure)
        provider = mt.make_payload_provider(state_path=state_path, validate=validate, clock=lambda: now)
        first = provider()
        second = provider()
    finally:
        monkeypatch.undo()

    assert first == second
    assert seen == ["tok-fresh"]  # 第二次命中缓存，不再校验
    assert _decode_payload(first)["token"] == "tok-fresh"


def test_payload_provider_refreshes_when_expiring(tmp_path: Path) -> None:
    state_path = tmp_path / "token.json"
    now = 1_800_000_000
    _write_state(state_path, "tok-old", now + 60)
    refreshed = {"token": "tok-new", "openid": "25200226", "nickname": "n", "phone": "p", "exp": now + 4 * 3600}

    def fake_ensure(need_s: int, *, state_path: Any = None) -> dict[str, Any]:
        assert need_s == mt.DEFAULT_NEED_S
        Path(state_path).write_text(json.dumps(refreshed, ensure_ascii=False), encoding="utf-8")
        return refreshed

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(mt, "ensure_token", fake_ensure)
        provider = mt.make_payload_provider(state_path=state_path, validate=lambda s: (True, "ok"), clock=lambda: now)
        b64 = provider()
    finally:
        monkeypatch.undo()

    assert _decode_payload(b64)["token"] == "tok-new"


def test_payload_provider_force_refreshes_when_validation_fails(tmp_path: Path) -> None:
    state_path = tmp_path / "token.json"
    now = 1_800_000_000
    _write_state(state_path, "tok-stale", now + 4 * 3600)
    refreshed = {"token": "tok-good", "openid": "25200226", "nickname": "n", "phone": "p", "exp": now + 4 * 3600}
    results = iter([(False, "HTTP 401"), (True, "ok")])
    refresh_calls: list[int] = []

    def fake_refresh(*, state_path: Any = None, timeout_s: float = 180.0) -> dict[str, Any]:
        refresh_calls.append(1)
        Path(state_path).write_text(json.dumps(refreshed, ensure_ascii=False), encoding="utf-8")
        return refreshed

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(mt, "refresh_now", fake_refresh)
        provider = mt.make_payload_provider(
            state_path=state_path, validate=lambda s: next(results), clock=lambda: now
        )
        b64 = provider()
    finally:
        monkeypatch.undo()

    assert refresh_calls == [1]
    assert _decode_payload(b64)["token"] == "tok-good"


def test_payload_provider_raises_when_refresh_still_invalid(tmp_path: Path) -> None:
    state_path = tmp_path / "token.json"
    now = 1_800_000_000
    _write_state(state_path, "tok-stale", now + 4 * 3600)
    refreshed = {"token": "tok-still-bad", "openid": "25200226", "nickname": "n", "phone": "p", "exp": now + 4 * 3600}

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(
            mt, "refresh_now", lambda **kwargs: refreshed
        )
        provider = mt.make_payload_provider(
            state_path=state_path, validate=lambda s: (False, "HTTP 401"), clock=lambda: now
        )
        with pytest.raises(RuntimeError, match="仍不可用"):
            provider()
    finally:
        monkeypatch.undo()


def test_ensure_token_reports_timeout(tmp_path: Path) -> None:
    def fake_run(*args: Any, **kwargs: Any) -> Any:
        raise mt.subprocess.TimeoutExpired(cmd="refresh", timeout=1)

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(mt.subprocess, "run", fake_run)
        with pytest.raises(RuntimeError, match="超时"):
            mt.ensure_token(state_path=tmp_path / "token.json")
    finally:
        monkeypatch.undo()


def test_refresh_now_reports_nonzero_exit(tmp_path: Path) -> None:
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(mt.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))
        with pytest.raises(RuntimeError, match="强制刷新 token 失败"):
            mt.refresh_now(state_path=tmp_path / "token.json")
    finally:
        monkeypatch.undo()


def test_parse_args_warm_flag() -> None:
    assert mt.parse_args([]).warm is False
    assert mt.parse_args(["--warm"]).warm is True


def test_run_server_returns_3_when_book_missing(tmp_path: Path) -> None:
    assert mt.run_server("payload", book_path=tmp_path / "missing.html") == 3
