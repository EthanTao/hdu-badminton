"""从 HAR 抓包里挑出「查询可约」和「提交预约」，生成 api.yaml 骨架。

HAR 是 Chrome DevTools / Fiddler / Charles 导出的网络记录。
在钉钉里点一遍「查场次 → 确认预约」，导出 HAR，跑：

    python -m src.cli har2api --har bookings.har
    python -m src.cli har2api --har bookings.har --list-index 12 --book-index 18 --out api.yaml
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

BOOK_KW = re.compile(r"(book|reserv|order|appoint|yuyue|subscribe|apply|confirm)", re.I)
LIST_KW = re.compile(r"(list|query|slot|venue|site|field|place|court|room|schedule|calendar|option|detail|date)", re.I)
TIME_KW = ("start", "begin", "end", "date", "day", "time", "period", "slot", "hour")
BOOK_RESP_KW = ("orderid", "orderno", "bookingid", "reserveid", "success", "code", "msg", "message", "errmsg")


@dataclass
class Hit:
    index: int
    method: str
    url: str
    status: int
    kind: str = "?"
    score: int = 0
    req_body: Any = None
    resp: Any = None

    @property
    def path(self) -> str:
        return urlsplit(self.url).path


def _json(text: Any) -> Any:
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _dicts(node: Any, out: list[dict], depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(node, dict):
        out.append(node)
        for value in node.values():
            _dicts(value, out, depth + 1)
    elif isinstance(node, list):
        for value in node:
            _dicts(value, out, depth + 1)


def _looks_list(resp: Any) -> bool:
    """返回体里是否有一串带时间字段的对象（典型可约列表）。"""
    if not isinstance(resp, (dict, list)):
        return False
    dicts: list[dict] = []
    _dicts(resp, dicts)
    for node in dicts:
        keys = " ".join(str(k).lower() for k in node.keys())
        if sum(1 for kw in TIME_KW if kw in keys) >= 2 and len(node) >= 3:
            return True
    return False


def _looks_book(resp: Any) -> bool:
    if not isinstance(resp, dict):
        return False
    text = json.dumps(resp, ensure_ascii=False)[:2000].lower()
    has_flag = any(kw in text for kw in BOOK_RESP_KW)
    has_list = any(isinstance(v, list) and len(v) > 2 for v in resp.values())
    return has_flag and not has_list


def _classify(method: str, url: str, body: Any, resp: Any) -> tuple[str, int]:
    score = 0
    if method in ("POST", "PUT", "PATCH"):
        score += 2
    if body is not None:
        score += 2
    if BOOK_KW.search(url):
        score += 3
    if LIST_KW.search(url):
        score += 1
    if _looks_list(resp):
        score += 2
    if _looks_book(resp):
        score += 1

    if method in ("POST", "PUT", "PATCH") and (BOOK_KW.search(url) or _looks_book(resp)) and not _looks_list(resp):
        return "book", score + 2
    if _looks_list(resp):
        return "list", score + 1
    return "other", score


def analyze(har: dict) -> list[Hit]:
    entries = ((har.get("log") or {}).get("entries")) or []
    hits: list[Hit] = []
    for index, entry in enumerate(entries):
        req = entry.get("request") or {}
        resp = entry.get("response") or {}
        url = str(req.get("url") or "")
        if not url.startswith("http"):
            continue
        mime = str((resp.get("content") or {}).get("mimeType") or "").lower()
        text = (resp.get("content") or {}).get("text")
        if "json" not in mime and not (isinstance(text, str) and text.strip().startswith(("{", "["))):
            continue
        data = _json(text)
        if data is None:
            continue
        method = str(req.get("method") or "GET").upper()
        body = _json((req.get("postData") or {}).get("text"))
        kind, score = _classify(method, url, body, data)
        if score <= 0:
            continue
        hits.append(
            Hit(
                index=index,
                method=method,
                url=url,
                status=int(resp.get("status") or 0),
                kind=kind,
                score=score,
                req_body=body,
                resp=data,
            )
        )
    hits.sort(key=lambda h: (-h.score, h.index))
    return hits


def _preview(data: Any, limit: int = 160) -> str:
    try:
        text = json.dumps(data, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(data)
    return text[:limit]


def format_table(hits: list[Hit]) -> str:
    lines = ["idx  类别  分数  方法   状态  路径", "-" * 96]
    for hit in hits[:40]:
        lines.append(
            f"{hit.index:<4} {hit.kind:<5} {hit.score:<5} {hit.method:<6} {hit.status:<5} {hit.path[:60]}"
        )
    lines.append("")
    lines.append("响应样例：")
    for hit in hits[:8]:
        lines.append(f"[{hit.index}] {hit.kind} {hit.method} {hit.url[:110]}")
        lines.append(f"     req : {_preview(hit.req_body)}")
        lines.append(f"     resp: {_preview(hit.resp)}")
    return "\n".join(lines)


def render_skeleton(list_hit: Hit | None, book_hit: Hit | None) -> str:
    netloc = ""
    for hit in (list_hit, book_hit):
        if hit is not None:
            parts = urlsplit(hit.url)
            netloc = f"{parts.scheme}://{parts.netloc}"
            break
    book_path = book_hit.path if book_hit else "/TODO/book"
    list_path = list_hit.path if list_hit else "/TODO/list"
    book_body = ""
    if book_hit is not None and book_hit.req_body is not None:
        book_body = _preview(book_hit.req_body, 600)
    lines = [
        "# 由 har2api 生成；TODO 行按实际返回结构改字段名（即 parse 段）",
        f'base_url: "{netloc}"',
        "headers:",
        '  "Content-Type": "application/json"',
        "",
        "list:",
        f'  path: "{list_path}"',
        f'  method: "{list_hit.method if list_hit else "GET"}"',
        "  query:",
        '    date: "{{date}}"',
        '  success: ""',
        "",
        "parse:",
        '  items: "data"            # TODO 可约列表的路径，如 data.list / data.rows',
        '  court_id: "courtId"      # TODO 场地 ID',
        '  court_name: "courtName"  # TODO 场地名',
        '  slots: "slots"           # TODO 时段嵌套层；扁平结构删掉这一行',
        '  slot_id: "id"            # TODO 时段 ID',
        '  start: "begin"           # TODO 开始时间',
        '  end: "end"               # TODO 结束时间',
        '  left: "left"             # TODO 余量（没有就删掉）',
        "",
        "book:",
        f'  path: "{book_path}"',
        f'  method: "{book_hit.method if book_hit else "POST"}"',
        f'  # 抓到的下单请求体：{book_body}',
        "  json:",
        '    courtId: "{{court_id}}"',
        '    slotId: "{{slot_id}}"',
        '    date: "{{date}}"',
        '  success: "success"          # TODO 成功判定字段',
        '  order_id: "data.orderId"     # TODO 订单号字段',
        "",
        "# 邀请同伴（规则要求发起后 10 分钟内至少邀到 1 人，否则自动取消）",
        "invite: {}",
        "",
    ]
    return "\n".join(lines)


def pick(hits: list[Hit], wanted: str) -> Hit | None:
    for hit in hits:
        if hit.kind == wanted:
            return hit
    return None
