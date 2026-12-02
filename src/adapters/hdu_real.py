# -*- coding: utf-8 -*-
"""杭电「场馆速约」（sportmeta.hdu.edu.cn /book）真实适配器。

与 HttpApiAdapter 的通用 api.yaml 重放不同，这里直接按接口语义调用：
  - 一律 POST JSON，认证头 Authorization: Bearer <钉钉免登 JWT>
  - token 由 tools/refresh_token.py 从钉钉 PC 内置标签页的 localStorage 抓取

接口（2026-12-02 实测）：
  /client/post_server_time   {}                          -> {"data": epoch_ms}
  /client/choose_venue       {"venue_type":"badminton"}   -> {"venue_list":[{venue_name,...}]}
  /client/post_venue_info    {date,venue_name,venue_type} -> {time_list,days_can_appoint,base_price,rest_list}
  /client/post_site_situation{date,venue_name,venue_type} -> {site_situation:[{site_id,book_time_list,oci_time_list}],extra_list}
  /client/creat_book_info    {"orderData":{...}}          -> 200 {conflict_times,available_times} / 201 {message}
  /client/creat_order        {"orderData":{...}}          -> {data:{...order_num...}}
  /client/post_order_info    {"openid"}                   -> {"order_info":[...]}
  /client/friends_out_of_order {"openid","order_num"}     -> {"friends":[{proc_uid,nickname,...}]}
  /client/add_playing_partner  {"order_num","openid","proc_uid":[...]}
  /client/cancel_book        {"order_num"} 或 {"openid"}

开放时段判定（反编译 pages-book/soloBook.js initSite）：
    open(i) = (i in rest_list) == (i in oci_time_list)
  —— 前端把「rest 与 oci 不一致」的时段标记为「未开放」；book_time_list 里的时段已被别人预约。
  实测校验：12-03 site1 rest={0,1,2,3,9,10,11,12}、oci={5,6,7,8,10,11,12} -> open={4,10,11,12}，
  恰好等于 book_time_list（开放的全被抢光）。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import httpx

from .. import config
from .base import BookResult, CourtAdapter, CourtOption


class HduApiError(RuntimeError):
    """接口返回非 2xx，且不是 token 失效。"""

    def __init__(self, path: str, status: int, body) -> None:
        self.path = path
        self.status = status
        self.body = body
        text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        super().__init__(f"{path} -> HTTP {status}: {str(text)[:300]}")


class TokenExpiredError(HduApiError):
    """401：token 过期/无效，需要跑 tools/refresh_token.py 重新抓。"""


def split_continuous_groups(idxs: list[int]) -> list[list[int]]:
    """把下标数组切成连续段，如 [4,5,7,8] -> [[4,5],[7,8]]。"""
    out: list[list[int]] = []
    for i in sorted(idxs):
        if out and i == out[-1][-1] + 1:
            out[-1].append(i)
        else:
            out.append([i])
    return out


class HduAdapter(CourtAdapter):
    name = "hdu"

    def __init__(self, cfg: dict, session=None) -> None:
        super().__init__(cfg, session)
        self.base = str(config.get(cfg, "api.base_url") or "https://sportmeta.hdu.edu.cn/book").rstrip("/")
        self.token_file = Path(str(config.get(cfg, "api.token_file") or "state/token.json"))
        self.venue_name = str(config.get(cfg, "target.venue_name") or "综合馆羽毛球")
        self.venue_type = str(config.get(cfg, "target.venue_type") or "badminton")
        self.max_span = int(config.get(cfg, "target.max_span_slots") or 2)
        self.verify_tls = bool(config.get(cfg, "api.verify_tls", True))
        self.request_timeout = float(config.get(cfg, "api.timeout_s") or 8)
        self.client = httpx.Client(timeout=self.request_timeout, verify=self.verify_tls)
        self.token = ""
        self.openid = ""
        self.nickname = ""
        self.phone = ""
        self.exp = 0
        self._venue_cache: dict[str, dict] = {}
        self._situation_cache: dict[str, list[dict]] = {}

    # ---------------- 底层请求 ----------------
    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        url = self.base + path
        try:
            resp = self.client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise HduApiError(path, 0, repr(exc)) from exc
        try:
            body = resp.json()
        except ValueError:
            body = {"_text": resp.text[:500]}
        if resp.status_code == 401:
            raise TokenExpiredError(path, 401, body)
        return resp.status_code, body

    # ---------------- 登录态 ----------------
    def _load_token(self) -> None:
        if not self.token_file.exists():
            raise SystemExit(
                f"缺少 token 文件 {self.token_file}；先运行：python -m src.cli refresh-token"
            )
        try:
            data = json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SystemExit(f"读取 {self.token_file} 失败: {exc!r}")
        self.token = str(data.get("token") or "")
        self.openid = str(data.get("openid") or "")
        self.nickname = str(data.get("nickname") or "")
        self.phone = str(data.get("phone") or "")
        self.exp = int(data.get("exp") or 0)
        if not self.token or not self.openid:
            raise SystemExit(f"{self.token_file} 里缺少 token/openid，重新跑 refresh-token")

    def login(self) -> None:
        self._load_token()
        left = (self.exp - time.time()) / 60 if self.exp else None
        when = time.strftime("%H:%M:%S", time.localtime(self.exp)) if self.exp else "?"
        print(
            f"[hdu] 已加载 token openid={self.openid} nickname={self.nickname} "
            f"exp={when}" + (f"（剩 {left:.0f} 分钟）" if left is not None else ""),
            flush=True,
        )
        status, body = self._post("/client/post_order_info", {"openid": self.openid})
        if status != 200:
            raise SystemExit(f"[hdu] token 校验失败（HTTP {status}）：{body}；请跑 refresh-token")

    # ---------------- 只读信息 ----------------
    def server_time(self) -> float:
        """服务器当前时间（秒，epoch）。"""
        t0 = time.time()
        status, body = self._post("/client/post_server_time", {})
        t1 = time.time()
        if status != 200:
            raise HduApiError("/client/post_server_time", status, body)
        ms = body.get("data")
        if not isinstance(ms, (int, float)):
            raise HduApiError("/client/post_server_time", status, body)
        self._server_sample = (float(ms) / 1000.0, t0, t1)
        return float(ms) / 1000.0

    def server_offset(self) -> float:
        """(服务器时间 - 本地时间)，单位秒；与 clock.time_offset() 语义一致。"""
        best = None
        for _ in range(3):
            try:
                self.server_time()
            except HduApiError:
                continue
            server, t0, t1 = self._server_sample
            delay = t1 - t0
            est = server - (t0 + t1) / 2
            if best is None or delay < best[0]:
                best = (delay, est)
        if best is None:
            print("[clock] 服务器时间接口不可用，退回本地时钟", flush=True)
            return 0.0
        print(f"[clock] 服务器对时偏移 {best[1] * 1000:+.0f} ms（往返 {best[0] * 1000:.0f} ms）", flush=True)
        return best[1]

    def venue_info(self, date: str) -> dict:
        if date in self._venue_cache:
            return self._venue_cache[date]
        status, body = self._post(
            "/client/post_venue_info",
            {"date": date, "venue_name": self.venue_name, "venue_type": self.venue_type},
        )
        if status != 200:
            raise HduApiError("/client/post_venue_info", status, body)
        self._venue_cache[date] = body
        return body

    def site_situation(self, date: str, refresh: bool = False) -> list[dict]:
        if not refresh and date in self._situation_cache:
            return self._situation_cache[date]
        status, body = self._post(
            "/client/post_site_situation",
            {"date": date, "venue_name": self.venue_name, "venue_type": self.venue_type},
        )
        if status != 200:
            raise HduApiError("/client/post_site_situation", status, body)
        sits = body.get("site_situation") or []
        self._situation_cache[date] = sits
        return sits

    @staticmethod
    def _runs(idxs: list[int]) -> list[list[int]]:
        return split_continuous_groups(idxs)

    def list_options(self, date: str) -> list[CourtOption]:
        """返回全部「可下单」的场地×连续时段块（已扣掉被预约的时段）。"""
        vi = self.venue_info(date)
        times: list[str] = [str(t) for t in (vi.get("time_list") or [])]
        rest = set(int(i) for i in (vi.get("rest_list") or []))
        base_price = float(vi.get("base_price") or 0.0)
        sits = self.site_situation(date, refresh=True)
        n_iv = max(len(times) - 1, 0)
        out: list[CourtOption] = []
        for site in sits:
            site_id = int(site.get("site_id") or 0)
            book = set(int(i) for i in (site.get("book_time_list") or []))
            oci = set(int(i) for i in (site.get("oci_time_list") or []))
            open_idx = [i for i in range(n_iv) if ((i in rest) == (i in oci)) and i not in book]
            for run in self._runs(open_idx):
                for pos, start_i in enumerate(run):
                    # 每块最多 max_span 个连续区间；max_span<=0 表示整段
                    span = len(run) - pos if self.max_span <= 0 else min(self.max_span, len(run) - pos)
                    idxs = list(range(start_i, start_i + span))
                    end_i = idxs[-1]
                    duration_h = self._duration_hours(times, start_i, end_i)
                    out.append(
                        CourtOption(
                            date=date,
                            court_id=str(site_id),
                            court_name=f"{site_id}号场",
                            slot_id=str(start_i),
                            start=times[start_i],
                            end=times[end_i + 1],
                            left=1,
                            raw={
                                "site_id": site_id,
                                "interval_idxs": idxs,
                                "price": round(base_price * duration_h, 2),
                                "duration_h": duration_h,
                                "time_list": times,
                            },
                        )
                    )
        return out

    @staticmethod
    def _duration_hours(times: list[str], start_i: int, end_i: int) -> float:
        def mins(t: str) -> int:
            h, m = (int(x) for x in t.split(":"))
            return h * 60 + m

        return max(mins(times[end_i + 1]) - mins(times[start_i]), 0) / 60.0

    # ---------------- 下单 ----------------
    def _order_data(self, option: CourtOption, idxs: list[int], times: list[str]) -> dict:
        return {
            "openid": self.openid,
            "nickname": self.nickname,
            "phone": self.phone,
            "date": option.date,
            "venue_name": self.venue_name,
            "venue_type": self.venue_type,
            "site_id": int(option.court_id),
            "total_price": option.raw.get("price", 0.0),
            "time_list": idxs,
            "start_time": times[idxs[0]],
            "end_time": times[idxs[-1] + 1],
        }

    def _creat_order(self, order: dict) -> BookResult:
        """creat_order：前端拿到响应后直接取 c.data.data 当订单详情（不判 message）。"""
        status, body = self._post("/client/creat_order", {"orderData": order})
        detail = body.get("data") if isinstance(body.get("data"), dict) else {}
        order_num = detail.get("order_num") or detail.get("orderNum") or body.get("order_num")
        msg = body.get("message") or body.get("msg") or body.get("error") or ""
        if status == 200 and (detail or order_num or not msg):
            return BookResult(
                ok=True,
                message=f"下单成功 order_num={order_num}",
                order_id=str(order_num) if order_num else None,
                raw=body,
            )
        return BookResult(ok=False, message=f"下单失败 HTTP {status} {msg or body}", raw=body)

    def book(self, option: CourtOption, dry_run: bool = False) -> BookResult:
        times: list[str] = option.raw["time_list"]
        idxs: list[int] = list(option.raw["interval_idxs"])
        order = self._order_data(option, idxs, times)
        if dry_run:
            return BookResult(
                ok=True,
                message=(
                    f"[演练] creat_book_info site={option.court_id} {option.start}-{option.end} "
                    f"time_list={idxs} price={order['total_price']}"
                ),
                raw={"dry_run": True, "orderData": order},
            )

        status, body = self._post("/client/creat_book_info", {"orderData": order})
        if status == 201:
            msg = body.get("message") or body.get("msg") or "预约失败"
            return BookResult(ok=False, message=f"预约校验未通过: {msg}", raw=body)
        if status != 200:
            msg = body.get("message") or body.get("error") or body
            # 放号前的典型返回：400 {"status":"error","message":"预约日期超过限制"}，
            # 这类错误对所有候选都一样，交给 Booker 立刻中止本轮，别把 32 个候选全打一遍。
            text = msg if isinstance(msg, str) else str(msg)
            if status == 400 and ("超过限制" in text or "超过" in text and "日期" in text):
                return BookResult(ok=False, message=f"放号未开始: {text}", raw={"date_not_open": True, **body})
            return BookResult(ok=False, message=f"预约校验失败 HTTP {status}: {msg}", raw=body)

        conflict = body.get("conflict_times") or []
        available = body.get("available_times") or []
        if available:
            # 部分时段冲突：只对仍可约的连续段分别下单
            groups = split_continuous_groups([int(i) for i in available])
            print(f"[hdu] 时段冲突 {conflict}，改为下单可用段 {groups}", flush=True)
        else:
            groups = [idxs] if not conflict else []
        if not groups:
            return BookResult(ok=False, message=f"目标时段已被占：conflict={conflict}", raw=body)

        last: BookResult | None = None
        for group in groups:
            sub = self._order_data(option, group, times)
            last = self._creat_order(sub)
            print(f"[hdu] creat_order time_list={group} -> ok={last.ok} {last.message}", flush=True)
            if last.ok:
                if not last.order_id:
                    # creat_order 响应里没解析出 order_num 时，回查订单列表兜底（邀请同伴必须要它）
                    last.order_id = self._find_order_num(option.date, option.court_id)
                    print(f"[hdu] 回查订单号 -> {last.order_id}", flush=True)
                return last
        return last or BookResult(ok=False, message="没有可下单的连续段")

    def _find_order_num(self, date: str, site_id: str) -> str | None:
        """在 post_order_info 里找刚下的那单（同日期+同场地，creat_time 最新）。"""
        try:
            items = [
                o for o in self.orders()
                if str(o.get("order_date")) == date and str(o.get("site_id")) == str(site_id)
            ]
        except Exception as exc:
            print(f"[hdu] 回查订单失败: {exc}", flush=True)
            return None
        if not items:
            return None
        items.sort(key=lambda o: str(o.get("creat_time") or ""), reverse=True)
        num = items[0].get("order_num")
        return str(num) if num else None

    # ---------------- 同伴 ----------------
    def friends(self, order_num: str) -> list[dict]:
        status, body = self._post(
            "/client/friends_out_of_order", {"openid": self.openid, "order_num": str(order_num)}
        )
        if status != 200:
            raise HduApiError("/client/friends_out_of_order", status, body)
        return list(body.get("friends") or [])

    def resolve_companion(self, companion: str, order_num: str) -> str:
        """把配置里的姓名/学号/proc_uid 解析成 proc_uid。"""
        companion = str(companion).strip()
        if re.fullmatch(r"\d{8,}", companion):
            return companion
        for friend in self.friends(order_num):
            if str(friend.get("nickname") or "").replace(" ", "") == companion.replace(" ", ""):
                return str(friend.get("proc_uid") or "")
        raise HduApiError("/client/friends_out_of_order", 200, f"好友列表里没有 {companion!r}: {[f.get('nickname') for f in self.friends(order_num)]}")

    def invite(self, booking: dict, companion: str, dry_run: bool = False) -> BookResult:
        order_num = str(booking.get("order_id") or "")
        if dry_run:
            return BookResult(ok=True, message=f"[演练] add_playing_partner order={order_num or '<未下单>'} companion={companion}")
        if not order_num:
            return BookResult(ok=False, message="没有 order_id，无法邀请（先确认下单成功）")
        proc_uid = self.resolve_companion(companion, order_num)
        status, body = self._post(
            "/client/add_playing_partner",
            {"order_num": order_num, "openid": self.openid, "proc_uid": [proc_uid]},
        )
        msg = body.get("message") or body.get("msg") or body.get("error") or ""
        ok = status == 200 and not msg and body.get("status") != -1
        return BookResult(
            ok=ok,
            message=f"邀请 {companion}({proc_uid}) -> " + ("成功" if ok else f"失败 HTTP {status} {msg or body}"),
            raw=body,
        )

    # ---------------- 订单 ----------------
    def orders(self) -> list[dict]:
        status, body = self._post("/client/post_order_info", {"openid": self.openid})
        if status != 200:
            raise HduApiError("/client/post_order_info", status, body)
        return list(body.get("order_info") or [])

    def cancel(self, order_num: str | None = None, dry_run: bool = False) -> BookResult:
        """取消订单（cancel_order）；传 order_num=None 时按 openid 取消未确认的 book_info（cancel_book）。"""
        path = "/client/cancel_order" if order_num else "/client/cancel_book"
        payload = {"order_num": str(order_num)} if order_num else {"openid": self.openid}
        if dry_run:
            return BookResult(ok=True, message=f"[演练] {path} {payload}")
        status, body = self._post(path, payload)
        msg = body.get("message") or body.get("msg") or body.get("error") or ""
        ok = status == 200 and not msg and body.get("status") != -1
        return BookResult(ok=ok, message=f"{path} {payload} -> HTTP {status} {msg or ''}", raw=body)
