"""抢场核心：候选排序、放号定时、轮询、邀请同伴、结果落盘。

这里不关心具体接口长什么样（那是 adapters 的事），只负责「什么时候打、打哪个、
打到几个就停」。这样换学校/换版本只改 api.yaml。
"""
from __future__ import annotations

import json
import random
import time
from datetime import date as Date
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import clock, config
from .adapters.base import BookResult, CourtAdapter, CourtOption

TZ = ZoneInfo("Asia/Shanghai")


def now() -> datetime:
    return datetime.now(TZ)


def resolve_target(cfg: dict, at: datetime | None = None) -> tuple[datetime, Date]:
    """算出 (放号时刻, 要抢的日期)。

    - target.date 非空：直接用它（调试用），放号时刻仍算最近一次
    - 否则：放号时刻取下一次 release.time，日期 = 放号日 + target.day_offset
      （通知口径：当天 20:00 放后天的场，所以 day_offset 默认 2）
    """
    at = at or now()
    explicit = str(config.get(cfg, "target.date") or "").strip()
    hh, mm, ss = (int(x) for x in str(config.get(cfg, "release.time")).split(":"))
    release = at.replace(hour=hh, minute=mm, second=ss, microsecond=0)
    if explicit:
        return release, Date.fromisoformat(explicit)
    if release <= at:
        release += timedelta(days=1)
    offset = int(config.get(cfg, "target.day_offset") or 2)
    return release, (release + timedelta(days=offset)).date()


def rank(options: list[CourtOption], cfg: dict) -> list[CourtOption]:
    """按配置筛出想要的场次，并按「时段优先 → 场地优先」排序。

    不在 target.courts / target.slots 里的直接丢弃；留空表示不挑。
    """
    want_courts = [str(c).strip() for c in (config.get(cfg, "target.courts") or []) if str(c).strip()]
    want_slots = [str(s).strip() for s in (config.get(cfg, "target.slots") or []) if str(s).strip()]

    picked: list[tuple[int, int, str, str, CourtOption]] = []
    for opt in options:
        if opt.left is not None and opt.left <= 0:
            continue
        if want_courts and opt.court_name not in want_courts:
            continue
        if want_slots and opt.start not in want_slots:
            continue
        court_rank = want_courts.index(opt.court_name) if want_courts else 0
        slot_rank = want_slots.index(opt.start) if want_slots else 0
        picked.append((slot_rank, court_rank, opt.court_name, opt.start, opt))
    picked.sort(key=lambda t: (t[0], t[1], t[2], t[3]))
    return [t[-1] for t in picked]


class Booker:
    """一轮一轮地打：每轮先查可约，再按优先级逐个下单，成功后停。"""

    def __init__(self, adapter: CourtAdapter, cfg: dict) -> None:
        self.adapter = adapter
        self.cfg = cfg
        self.dry_run = bool(config.get(cfg, "target.dry_run", True))
        self.max_bookings = max(int(config.get(cfg, "target.max_bookings") or 1), 1)
        self.state_path = Path(config.get(cfg, "runtime.state_dir") or "state") / "bookings.json"
        self.results: list[dict] = []

    # ---------- 单轮 ----------
    def try_once(self, day: Date) -> list[dict]:
        options = self.adapter.list_options(day.isoformat())
        candidates = rank(options, self.cfg)
        if not candidates:
            if options:
                print(f"[book] 有 {len(options)} 个可约场次，但都不在目标范围内", flush=True)
            return []

        booked: list[dict] = []
        tried: set[tuple[str, str]] = set()
        max_attempts = max(int(config.get(self.cfg, "target.max_attempts_per_round") or 8), 1)
        for opt in candidates:
            if len(booked) >= self.max_bookings:
                break
            key = (opt.start, opt.court_name)
            if key in tried:
                continue
            if any(b["start"] == opt.start for b in booked):
                continue  # 同一时间只约一片
            tried.add(key)
            if len(tried) > max_attempts:
                print(f"[book] 本轮已试 {max_attempts} 个候选，止损等下一轮", flush=True)
                break
            try:
                res = self.adapter.book(opt, dry_run=self.dry_run)
            except Exception as exc:  # 单个场次失败不影响后面的候选
                print(f"[book] {opt.start} {opt.court_name} 下单异常: {exc!r}", flush=True)
                continue
            print(
                f"[book] {'[演练]' if self.dry_run else ''}{opt.date} {opt.start}-{opt.end} "
                f"{opt.court_name} -> ok={res.ok} {res.message}",
                flush=True,
            )
            if isinstance(res.raw, dict) and res.raw.get("date_not_open"):
                print("[book] 放号未开始（日期超限），本轮直接中止等下一轮", flush=True)
                break
            if res.ok:
                item = {
                    "date": opt.date,
                    "start": opt.start,
                    "end": opt.end,
                    "court": opt.court_name,
                    "order_id": res.order_id,
                    "dry_run": self.dry_run,
                }
                booked.append(item)
                self.results.append(item)
                if not self.dry_run:
                    self._record(item)
        return booked

    def invite(self, booking: dict) -> None:
        """预约发起后必须在 10 分钟内邀请到同伴，否则系统自动取消。"""
        companions = [str(c).strip() for c in (config.get(self.cfg, "target.companions") or []) if str(c).strip()]
        if not companions:
            print("[invite] 未配置 target.companions，记得手动邀请同伴，否则 10 分钟后自动取消", flush=True)
            return
        for name in companions:
            try:
                res = self.adapter.invite(booking, name, dry_run=self.dry_run)
            except Exception as exc:
                print(f"[invite] 邀请 {name} 失败: {exc!r}", flush=True)
                continue
            print(f"[invite] {'[演练]' if self.dry_run else ''}{name} -> ok={res.ok} {res.message}", flush=True)

    # ---------- 落盘 ----------
    def _record(self, item: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        data: dict = {}
        if self.state_path.exists():
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                data = {}
        data.setdefault(item["date"], []).append(item)
        self.state_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def watch(adapter: CourtAdapter, cfg: dict) -> list[dict]:
    """等到放号时刻，反复「查 + 抢」直到成功或用完重试窗口。"""
    at = now()
    release, day = resolve_target(cfg, at)
    if release <= at:
        release = at + timedelta(seconds=1)
    offset = 0.0
    if config.get(cfg, "release.time_sync", True):
        # 优先用接口自带的服务器时间（hdu 适配器），否则退回 NTP
        server_offset = getattr(adapter, "server_offset", None)
        if callable(server_offset):
            try:
                offset = float(server_offset())
            except Exception as exc:
                print(f"[watch] 服务器对时失败({exc!r})，退回 NTP", flush=True)
                offset = clock.time_offset()
        else:
            offset = clock.time_offset()
    local_release = release.timestamp() - offset
    early = max(int(config.get(cfg, "release.poll_early_ms") or 0), 0) / 1000
    window = max(int(config.get(cfg, "release.retry_window_ms") or 0), 500) / 1000
    interval = max(int(config.get(cfg, "release.poll_interval_ms") or 150), 30) / 1000

    print(
        f"[watch] 放号 {release:%Y-%m-%d %H:%M:%S}（目标 {day}），"
        f"本地还有 {local_release - time.time():.1f} 秒，提前 {early:.1f}s 开始轮询",
        flush=True,
    )
    adapter.login()
    try:
        pre = adapter.list_options(day.isoformat())
        print(f"[watch] 预热查询成功：放号前可见 {len(pre)} 个场次，连接与登录态正常", flush=True)
    except Exception as exc:
        print(f"[watch] 预热查询失败（先检查登录态/接口路径）: {exc!r}", flush=True)

    booker = Booker(adapter, cfg)
    clock.sleep_until(local_release - early)
    deadline = local_release + window
    attempt = 0
    while True:
        attempt += 1
        try:
            booker.try_once(day)
        except Exception as exc:
            print(f"[watch] 第 {attempt} 轮查询失败: {exc!r}", flush=True)
        if len(booker.results) >= booker.max_bookings:
            print(f"[watch] 抢到 {len(booker.results)} 片，共 {attempt} 轮", flush=True)
            break
        remain = deadline - time.time()
        if remain <= 0:
            print(f"[watch] 重试窗口用完，未抢到（{attempt} 轮）", flush=True)
            break
        wait = min(interval * random.uniform(0.85, 1.15), remain)
        to_release = local_release - time.time()
        if 0 < to_release < wait:
            wait = to_release  # 别睡过放号瞬间
        time.sleep(max(wait, 0.0))

    for item in booker.results:
        booker.invite(item)
    return booker.results
