"""booking：目标日期、候选排序、单轮下单、演练不落盘。"""
from datetime import datetime

from src import booking
from src.adapters.base import BookResult, CourtAdapter, CourtOption


def make_cfg(tmp_path, **target_over):
    cfg = {
        "account": {"student_id": "x", "password": "y"},
        "api": {"adapter": "mock", "file": "api.yaml"},
        "target": {
            "day_offset": 2,
            "date": "",
            "courts": ["2号场", "1号场"],
            "slots": ["19:00", "18:00"],
            "max_bookings": 1,
            "companions": [],
            "dry_run": True,
        },
        "release": {
            "time": "20:00:00",
            "time_sync": False,
            "poll_early_ms": 0,
            "retry_window_ms": 1000,
            "poll_interval_ms": 50,
        },
        "notify": {"provider": "none", "token": ""},
        "runtime": {"state_dir": str(tmp_path), "log_dir": str(tmp_path)},
    }
    cfg["target"].update(target_over)
    return cfg


class FakeAdapter(CourtAdapter):
    def __init__(self, cfg, *, failures=()):
        super().__init__(cfg)
        self.booked = []
        self.failures = set(failures)

    def login(self):
        pass

    def list_options(self, date):
        return [
            CourtOption(date=date, court_id="C1", court_name="1号场", slot_id="S1", start="18:00", end="19:00", left=1),
            CourtOption(date=date, court_id="C2", court_name="2号场", slot_id="S2", start="19:00", end="20:00", left=1),
            CourtOption(date=date, court_id="C3", court_name="3号场", slot_id="S3", start="20:00", end="21:00", left=1),
        ]

    def book(self, option, dry_run=False):
        if option.court_name in self.failures:
            return BookResult(ok=False, message="已被抢")
        self.booked.append(option)
        return BookResult(ok=True, message="ok", order_id="O-" + option.court_id)

    def invite(self, booking_item, companion, dry_run=False):
        return BookResult(ok=True, message="invited")


def test_resolve_target_before_release():
    at = datetime(2026, 12, 1, 19, 0, tzinfo=booking.TZ)
    release, day = booking.resolve_target(make_cfg("/tmp"), at)
    assert release.strftime("%Y-%m-%d %H:%M:%S") == "2026-12-01 20:00:00"
    assert day.isoformat() == "2026-12-03"


def test_resolve_target_after_release_rolls_to_next_day():
    at = datetime(2026, 12, 1, 21, 0, tzinfo=booking.TZ)
    release, day = booking.resolve_target(make_cfg("/tmp"), at)
    assert release.strftime("%Y-%m-%d %H:%M:%S") == "2026-12-02 20:00:00"
    assert day.isoformat() == "2026-12-04"


def test_resolve_target_explicit_date():
    at = datetime(2026, 12, 1, 19, 0, tzinfo=booking.TZ)
    _, day = booking.resolve_target(make_cfg("/tmp", date="2026-12-09"), at)
    assert day.isoformat() == "2026-12-09"


def test_rank_respects_priority_and_filters_sold_out(tmp_path):
    cfg = make_cfg(tmp_path)
    options = [
        CourtOption(date="2026-12-03", court_id="C1", court_name="1号场", slot_id="S1", start="18:00", end="19:00", left=1),
        CourtOption(date="2026-12-03", court_id="C2", court_name="2号场", slot_id="S2", start="19:00", end="20:00", left=1),
        CourtOption(date="2026-12-03", court_id="C3", court_name="3号场", slot_id="S3", start="19:00", end="20:00", left=1),
        CourtOption(date="2026-12-03", court_id="C4", court_name="1号场", slot_id="S4", start="20:00", end="21:00", left=0),
    ]
    ranked = booking.rank(options, cfg)
    assert [(o.start, o.court_name) for o in ranked] == [("19:00", "2号场"), ("18:00", "1号场")]


def test_try_once_books_first_candidate(tmp_path):
    cfg = make_cfg(tmp_path)
    adapter = FakeAdapter(cfg)
    booker = booking.Booker(adapter, cfg)
    results = booker.try_once(booking.resolve_target(cfg)[1])
    assert len(results) == 1
    assert results[0]["start"] == "19:00"
    assert results[0]["court"] == "2号场"
    assert adapter.booked[0].court_name == "2号场"


def test_try_once_falls_back_to_next_candidate(tmp_path):
    cfg = make_cfg(tmp_path)
    adapter = FakeAdapter(cfg, failures={"2号场"})
    booker = booking.Booker(adapter, cfg)
    results = booker.try_once(booking.resolve_target(cfg)[1])
    assert [r["court"] for r in results] == ["1号场"]


def test_dry_run_never_writes_state(tmp_path):
    cfg = make_cfg(tmp_path)
    booker = booking.Booker(FakeAdapter(cfg), cfg)
    booker.try_once(booking.resolve_target(cfg)[1])
    assert not (tmp_path / "bookings.json").exists()


def test_real_run_writes_state(tmp_path):
    cfg = make_cfg(tmp_path, dry_run=False)
    booker = booking.Booker(FakeAdapter(cfg), cfg)
    day = booking.resolve_target(cfg)[1]
    results = booker.try_once(day)
    assert results
    state = (tmp_path / "bookings.json").read_text(encoding="utf-8")
    assert day.isoformat() in state
