"""本地假适配器：不联网就能跑通整条链路（demo 与单元测试用）。"""
from __future__ import annotations

from datetime import datetime

from .. import config
from .base import BookResult, CourtAdapter, CourtOption


def _plus_hour(hhmm: str) -> str:
    try:
        hour, minute = (int(x) for x in hhmm.split(":"))
    except ValueError:
        return ""
    return f"{(hour + 1) % 24:02d}:{minute:02d}"


class MockAdapter(CourtAdapter):
    name = "mock"

    def __init__(self, cfg: dict) -> None:
        super().__init__(cfg, session=None)
        self.rounds = 0
        self.busy = int(config.get(cfg, "mock.busy_rounds", 0) or 0)

    def login(self) -> None:
        print(f"[mock] 假装已登录；前 {self.busy} 轮查询返回空（模拟放号瞬间还没刷出来）")

    def list_options(self, date: str) -> list[CourtOption]:
        self.rounds += 1
        if self.rounds <= self.busy:
            return []
        courts = [str(c) for c in (config.get(self.cfg, "target.courts") or [])] or ["1号场", "2号场", "3号场"]
        slots = [str(s) for s in (config.get(self.cfg, "target.slots") or [])] or ["18:00", "19:00"]
        out: list[CourtOption] = []
        for ci, court in enumerate(courts, start=1):
            for si, start in enumerate(slots, start=1):
                out.append(
                    CourtOption(
                        date=date,
                        court_id=f"C{ci}",
                        court_name=court,
                        slot_id=f"S{si}",
                        start=start,
                        end=_plus_hour(start),
                        left=1,
                    )
                )
        return out

    def book(self, option: CourtOption, dry_run: bool = False) -> BookResult:
        if dry_run:
            return BookResult(
                ok=True,
                message=f"[演练] POST /mock/book court={option.court_name} slot={option.start}",
            )
        order_id = f"MOCK-{datetime.now().strftime('%H%M%S')}-{option.court_id}{option.slot_id}"
        return BookResult(ok=True, message="预约成功", order_id=order_id, raw={"mock": True})

    def invite(self, booking: dict, companion: str, dry_run: bool = False) -> BookResult:
        if dry_run:
            return BookResult(ok=True, message=f"[演练] 邀请 {companion}")
        return BookResult(ok=True, message=f"已通知 {companion}")
