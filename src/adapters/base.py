"""场馆系统适配层的通用数据结构。

booking.py 只依赖这里的接口，换学校/换接口只需重写 adapter（或改 api.yaml）。
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CourtOption:
    """一条可预约的场次（场地 × 时段）。"""

    date: str            # 2026-12-03
    court_id: str        # 场地 ID（下单用）
    court_name: str      # 场地名，如 "1号场"
    slot_id: str         # 时段 ID（下单用）
    start: str           # 18:00
    end: str             # 19:00
    left: int | None = None   # 余量；None 表示接口没返回
    raw: dict = field(default_factory=dict)


@dataclass
class BookResult:
    ok: bool
    message: str
    order_id: str | None = None
    raw: dict = field(default_factory=dict)


class CourtAdapter:
    """适配器基类。子类实现 login / list_options / book，可选 invite。"""

    name = "base"

    def __init__(self, cfg: dict, session=None) -> None:
        self.cfg = cfg
        self.session = session

    def login(self) -> None:
        raise NotImplementedError

    def list_options(self, date: str) -> list[CourtOption]:
        raise NotImplementedError

    def book(self, option: CourtOption, dry_run: bool = False) -> BookResult:
        raise NotImplementedError

    def invite(self, booking: dict, companion: str, dry_run: bool = False) -> BookResult:
        raise NotImplementedError("该适配器未实现邀请同伴")
