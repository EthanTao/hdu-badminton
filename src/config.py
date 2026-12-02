"""读取并校验 config.yaml。"""
from __future__ import annotations

import os
from pathlib import Path

import yaml


class ConfigError(SystemExit):
    """配置错误直接退出，避免带着错误参数去抢。"""


def load(path: str | os.PathLike | None = None) -> dict:
    cfg_path = Path(path or os.environ.get("HDU_CFG", "config.yaml"))
    if not cfg_path.exists():
        raise ConfigError(
            f"找不到配置文件 {cfg_path}。\n"
            "先复制模板：cp config.example.yaml config.yaml，然后填写学号密码。"
        )
    with cfg_path.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    _check(cfg)
    return cfg


def get(cfg: dict, dotted: str, default=None):
    """按 "a.b.c" 取值。"""
    cur = cfg
    for key in dotted.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def _check(cfg: dict) -> None:
    required = ["target.day_offset", "release.time"]
    adapter = str(get(cfg, "api.adapter") or "http")
    if adapter == "http":
        # 通用 api.yaml 重放器走 Cookie 登录，需要账号（旧方案，保留兼容）
        required += ["account.student_id", "account.password"]
    missing = [key for key in required if not get(cfg, key)]
    if missing:
        raise ConfigError("config.yaml 缺少字段: " + ", ".join(missing))
    release_time = str(get(cfg, "release.time"))
    if len(release_time.split(":")) != 3:
        raise ConfigError(f"release.time 格式应为 HH:MM:SS，当前是 {release_time!r}")
