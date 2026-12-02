"""结果通知：PushPlus / Server酱，都能把消息推到微信。"""
from __future__ import annotations

import httpx

TIMEOUT = 10.0


def send(cfg: dict, title: str, content: str) -> bool:
    conf = cfg.get("notify") or {}
    provider = (conf.get("provider") or "none").lower()
    token = (conf.get("token") or "").strip()
    if provider == "none" or not token:
        print("[notify] 未配置通知渠道或 token，跳过")
        return False
    try:
        if provider == "pushplus":
            resp = httpx.post(
                "https://www.pushplus.plus/send",
                json={"token": token, "title": title, "content": content, "template": "html"},
                timeout=TIMEOUT,
            )
            ok = resp.status_code == 200 and resp.json().get("code") == 200
        elif provider == "serverchan":
            endpoint = conf.get("endpoint") or f"https://sctapi.ftqq.com/{token}.send"
            resp = httpx.post(endpoint, data={"title": title, "desp": content}, timeout=TIMEOUT)
            ok = resp.status_code == 200
        else:
            raise ValueError(f"未知通知渠道: {provider}")
    except Exception as exc:  # 通知失败不能影响抢场主流程
        print(f"[notify] 发送失败: {exc!r}")
        return False
    print(f"[notify] 已发送: {title}")
    return bool(ok)


def test(cfg: dict) -> bool:
    return send(cfg, "测试：杭电抢场地通知", "如果你看到这条，说明微信通知已经接通。")
