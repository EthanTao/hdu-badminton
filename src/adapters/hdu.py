"""通用 HTTP 重放适配器：接口全部来自 api.yaml（由 har2api 从抓包生成）。

换学校 / 版本升级只改 api.yaml，不用动 Python。
"""
from __future__ import annotations

import json
import re
from urllib.parse import urljoin

from .. import apispec, config
from .base import BookResult, CourtAdapter, CourtOption

_HHMM = re.compile(r"(\d{1,2}):(\d{2})")


def _hhmm(value) -> str:
    """"18:00:00" / "2026-12-03 18:00:00" / 秒数都归一成 HH:MM。"""
    s = str(value)
    m = _HHMM.search(s)
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    return s[:5]


def _str(node, expr) -> str:
    if not expr:
        return ""
    val = apispec.one(node, expr, "")
    return "" if val is None else str(val)


def _expand(data, expr: str) -> list:
    """walk 的「再展开一层」版本：路径命中的是列表就摊平，命中的是单个对象就保留。

    这样 api.yaml 里 items 写 "data" 和写 "data.list[*]" 都能用（前者更贴近抓包所见）。
    """
    out = []
    for node in apispec.walk(data, expr):
        if isinstance(node, list):
            out.extend(node)
        else:
            out.append(node)
    return out


def parse_options(parse: dict, data, day: str) -> list[CourtOption]:
    """按 parse 段把接口 JSON 解析成 CourtOption 列表。

    支持两种结构：
      A. 场地嵌套时段（写了 parse.slots）：
         items -> [{courtId, courtName, slots: [{id, begin, end, left}]}]
      B. 扁平行（不写 parse.slots）：
         items -> [{venueId, venueName, begin, end, ...}]
    """
    if not parse:
        raise ValueError("api.yaml 缺少 parse 段，无法解析可约场次")
    out: list[CourtOption] = []
    for item in _expand(data, parse.get("items") or ""):
        if not isinstance(item, dict):
            continue
        if parse.get("date"):
            got = _str(item, parse["date"])[:10]
            if got and got != day:
                continue
        court_id = _str(item, parse.get("court_id"))
        court_name = _str(item, parse.get("court_name"))
        slots_path = parse.get("slots")
        nodes = _expand(item, slots_path) if slots_path else [item]
        for slot in nodes:
            if not isinstance(slot, dict):
                continue
            start = _hhmm(apispec.one(slot, parse.get("start") or "", ""))
            end = _hhmm(apispec.one(slot, parse.get("end") or "", ""))
            if not start:
                continue
            left = None
            if parse.get("left"):
                raw = apispec.one(slot, parse["left"], None)  # 余量通常在时段层
                if raw is None:
                    raw = apispec.one(item, parse["left"], None)  # 兼容按场地给余量
                try:
                    left = int(raw) if raw not in (None, "") else None
                except (TypeError, ValueError):
                    left = None
            out.append(
                CourtOption(
                    date=day,
                    court_id=court_id,
                    court_name=court_name or court_id,
                    slot_id=_str(slot, parse.get("slot_id")),
                    start=start,
                    end=end,
                    left=left,
                    raw={"court": item, "slot": slot},
                )
            )
    return out


class HttpApiAdapter(CourtAdapter):
    name = "http"

    def __init__(self, cfg: dict, session) -> None:
        super().__init__(cfg, session)
        self.spec = apispec.load(config.get(cfg, "api.file") or "api.yaml")
        self.base = str(self.spec["base_url"]).rstrip("/") + "/"
        self.parse = self.spec.get("parse") or {}

    # ---------------- 请求组装 ----------------
    def _prepare(self, section: str, ctx: dict) -> tuple[str, str, dict]:
        spec = apispec.render(self.spec[section], ctx)
        url = urljoin(self.base, str(spec["path"]))
        kwargs: dict = {}
        if spec.get("params") is not None:
            kwargs["params"] = spec["params"]
        if spec.get("query") is not None:
            kwargs["params"] = spec["query"]
        if spec.get("json") is not None:
            kwargs["json"] = spec["json"]
        if spec.get("data") is not None:
            kwargs["data"] = spec["data"]
        headers = dict(self.spec.get("headers") or {})
        headers.update(spec.get("headers") or {})
        if headers:
            kwargs["headers"] = headers
        return str(spec.get("method") or "GET").upper(), url, kwargs

    def _call(self, section: str, ctx: dict) -> dict:
        method, url, kwargs = self._prepare(section, ctx)
        resp = self.session.client.request(method, url, **kwargs)
        if resp.status_code >= 400:
            raise RuntimeError(f"{section} HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            return resp.json()
        except ValueError as exc:
            raise RuntimeError(f"{section} 返回的不是 JSON: {resp.text[:300]}") from exc

    def _preview(self, section: str, ctx: dict) -> str:
        method, url, kwargs = self._prepare(section, ctx)
        body = kwargs.get("json") if kwargs.get("json") is not None else kwargs.get("data")
        tail = f" body={json.dumps(body, ensure_ascii=False)}" if body is not None else ""
        return f"{method} {url}{tail}"

    # ---------------- 接口 ----------------
    def login(self) -> None:
        jar = list(self.session.client.cookies.jar) if self.session else []
        if not jar:
            raise RuntimeError(
                "没有可用 Cookie。请先在钉钉里打开「场馆速约」登录，再把 Cookie 导出到 "
                "state/session.json（格式见 README）；或先用 --adapter mock 演练。"
            )
        print(f"[http] 已加载 {len(jar)} 条 Cookie，放号前会做一次预热查询验证登录态")

    def list_options(self, date: str) -> list[CourtOption]:
        data = self._call("list", {"date": date})
        return parse_options(self.parse, data, date)

    def _ctx(self, option: CourtOption) -> dict:
        return {
            "date": option.date,
            "court_id": option.court_id,
            "court_name": option.court_name,
            "slot_id": option.slot_id,
            "start": option.start,
            "end": option.end,
        }

    def book(self, option: CourtOption, dry_run: bool = False) -> BookResult:
        ctx = self._ctx(option)
        if dry_run:
            return BookResult(ok=True, message="[演练] " + self._preview("book", ctx))
        try:
            data = self._call("book", ctx)
        except Exception as exc:
            return BookResult(ok=False, message=f"请求失败: {exc}")
        ok = True
        success_path = self.spec["book"].get("success")
        if success_path:
            vals = apispec.walk(data, success_path)
            ok = bool(vals and vals[0])
        order_id = None
        order_path = self.spec["book"].get("order_id")
        if order_path:
            vals = apispec.walk(data, order_path)
            if vals and vals[0] not in (None, ""):
                order_id = str(vals[0])
        message = "已预约" if ok else "被拒绝: " + json.dumps(data, ensure_ascii=False)[:200]
        return BookResult(ok=ok, message=message, order_id=order_id, raw=data)

    def invite(self, booking: dict, companion: str, dry_run: bool = False) -> BookResult:
        section = "invite"
        if not self.spec.get(section):
            return BookResult(ok=False, message="api.yaml 未配置 invite 段，请手动邀请同伴")
        ctx = {
            "date": booking.get("date", ""),
            "court": booking.get("court", ""),
            "start": booking.get("start", ""),
            "end": booking.get("end", ""),
            "order_id": booking.get("order_id") or "",
            "companion": companion,
        }
        if dry_run:
            return BookResult(ok=True, message="[演练] " + self._preview(section, ctx))
        try:
            data = self._call(section, ctx)
        except Exception as exc:
            return BookResult(ok=False, message=f"请求失败: {exc}")
        return BookResult(ok=True, message="已发送邀请", raw=data)
