"""HTTP 会话：Cookie 持久化 + UA 可配置。

登录态只保存在本地 state/session.json，不要提交到 git。
"""
from __future__ import annotations

import http.cookiejar
import json
from pathlib import Path

import httpx

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 "
    "AliApp(DingTalk/7.6.12) DingTalkWebView"
)


class Session:
    def __init__(self, cfg: dict, *, state_dir: str = "state") -> None:
        self.path = Path(state_dir) / "session.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        ua = (cfg.get("runtime") or {}).get("user_agent") or DEFAULT_UA
        self.client = httpx.Client(
            headers={"User-Agent": ua, "Accept": "application/json, text/plain, */*"},
            timeout=httpx.Timeout(10.0, connect=5.0),
            follow_redirects=True,
        )
        self._load()

    # ---------- Cookie 持久化 ----------
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            items = json.loads(self.path.read_text(encoding="utf-8")).get("cookies") or []
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[session] Cookie 读取失败，忽略: {exc!r}")
            return
        for item in items:
            domain = item.get("domain") or ""
            cookie = http.cookiejar.Cookie(
                version=0,
                name=item["name"],
                value=item.get("value", ""),
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=bool(domain),
                domain_initial_dot=domain.startswith("."),
                path=item.get("path") or "/",
                path_specified=True,
                secure=bool(item.get("secure")),
                expires=item.get("expires"),
                discard=item.get("expires") is None,
                comment=None,
                comment_url=None,
                rest={},
            )
            self.client.cookies.jar.set_cookie(cookie)
        print(f"[session] 已加载 {len(items)} 条 Cookie")

    def save(self) -> None:
        items = [
            {
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain,
                "path": cookie.path,
                "secure": cookie.secure,
                "expires": cookie.expires,
            }
            for cookie in self.client.cookies.jar
        ]
        self.path.write_text(
            json.dumps({"cookies": items}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[session] Cookie 已保存到 {self.path}")

    def close(self) -> None:
        self.client.close()
