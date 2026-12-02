"""接口描述（api.yaml）的加载、模板渲染与极简 JSON 路径取值。

设计目标：抓到接口后只改 YAML，不改代码。查询可约 / 提交预约两个请求的
URL、参数模板、返回字段路径都写在 api.yaml 里，由 adapters/hdu.py 重放。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml


class SpecError(SystemExit):
    """接口描述文件有问题时直接退出，避免带着错配置去抢。"""


_TMPL = re.compile(r"\{\{\s*([A-Za-z_][\w.]*)\s*\}\}")


def load(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        raise SpecError(
            f"找不到接口描述 {p}。\n"
            "抓包后运行：python -m src.cli har2api --har bookings.har --out api.yaml"
        )
    with p.open("r", encoding="utf-8") as f:
        spec = yaml.safe_load(f) or {}
    for key in ("base_url", "list", "book"):
        if not spec.get(key):
            raise SpecError(f"{p} 缺少 {key}：查询可约 list 和提交预约 book 两段都必须有")
    return spec


# ---------------- 极简 JSON 路径 ----------------
# 支持 "data.list[*].slots[*].id"、"a[0].b" 这类写法，够用且可读。

def _split(expr: str) -> list[str]:
    out: list[str] = []
    buf = ""
    i = 0
    while i < len(expr):
        ch = expr[i]
        if ch == ".":
            if buf:
                out.append(buf)
                buf = ""
        elif ch == "[":
            if buf:
                out.append(buf)
                buf = ""
            j = expr.find("]", i)
            if j == -1:
                raise SpecError(f"路径缺少 ]：{expr!r}")
            out.append(expr[i : j + 1])
            i = j
        else:
            buf += ch
        i += 1
    if buf:
        out.append(buf)
    return out


def walk(data: Any, expr: str) -> list[Any]:
    """按路径取出所有命中的值；"*" 展开列表/字典。路径为空返回 [data]。"""
    expr = (expr or "").strip()
    if not expr:
        return [data]
    cur: list[Any] = [data]
    for token in _split(expr):
        nxt: list[Any] = []
        for node in cur:
            if token == "*":
                if isinstance(node, dict):
                    nxt.extend(node.values())
                elif isinstance(node, list):
                    nxt.extend(node)
            elif token.startswith("[") and token.endswith("]"):
                inner = token[1:-1].strip()
                if not isinstance(node, list):
                    continue
                if inner == "*":
                    nxt.extend(node)
                else:
                    try:
                        nxt.append(node[int(inner)])
                    except (ValueError, IndexError):
                        pass
            elif isinstance(node, dict) and token in node:
                nxt.append(node[token])
            elif isinstance(node, list) and token.lstrip("-").isdigit():
                try:
                    nxt.append(node[int(token)])
                except IndexError:
                    pass
        cur = nxt
        if not cur:
            break
    return cur


def one(data: Any, expr: str, default: Any = "") -> Any:
    vals = walk(data, expr)
    return vals[0] if vals else default


# ---------------- 模板渲染 ----------------

def _lookup(ctx: dict, name: str) -> Any:
    cur: Any = ctx
    for part in name.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return ""
    return cur


def render(obj: Any, ctx: dict) -> Any:
    """把 {{var}} 换成 ctx 里的值。

    整个字符串恰好是 {{var}} 时保留原始类型（int/bool 不会变成字符串）。
    """
    if isinstance(obj, str):
        whole = _TMPL.fullmatch(obj)
        if whole:
            return _lookup(ctx, whole.group(1))
        return _TMPL.sub(lambda m: str(_lookup(ctx, m.group(1))), obj)
    if isinstance(obj, dict):
        return {k: render(v, ctx) for k, v in obj.items()}
    if isinstance(obj, list):
        return [render(v, ctx) for v in obj]
    return obj
