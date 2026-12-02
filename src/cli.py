"""命令行入口。

常用命令：
  python -m src.cli demo                       # 本地假接口演练整条链路（不联网）
  python -m src.cli list --date 2026-12-03     # 看某天可约场次
  python -m src.cli book --date 2026-12-03     # 立刻抢一次（dry_run 时只演练）
  python -m src.cli watch                      # 等到 20:00 自动抢（正式用这个）
  python -m src.cli har2api --har bookings.har # 从抓包生成 api.yaml 骨架
  python -m src.cli probe --url https://...    # 带 Cookie 探接口，打印返回结构
"""
from __future__ import annotations

import argparse
import copy
import json
import runpy
import sys
import time
from datetime import date as Date
from datetime import datetime, timedelta
from pathlib import Path

from . import booking, clock, config, har2api, notify
from .adapters.hdu import HttpApiAdapter
from .adapters.hdu_real import HduAdapter
from .adapters.mock import MockAdapter
from .session import Session


def _state_dir(cfg: dict) -> str:
    return str(config.get(cfg, "runtime.state_dir") or "state")


def _make_adapter(cfg: dict, override: str | None = None):
    name = override or str(config.get(cfg, "api.adapter") or "http")
    if name == "mock":
        return MockAdapter(cfg)
    if name in ("hdu", "hdu_real"):
        return HduAdapter(cfg)
    session = Session(cfg, state_dir=_state_dir(cfg))
    return HttpApiAdapter(cfg, session)


def _token_path(cfg: dict) -> Path:
    return Path(str(config.get(cfg, "api.token_file") or "state/token.json"))


def _token_exp(cfg: dict) -> int:
    path = _token_path(cfg)
    try:
        return int(json.loads(path.read_text(encoding="utf-8")).get("exp") or 0)
    except (OSError, ValueError, TypeError):
        return 0


def _refresh_token(dry: bool = False) -> int:
    """调 tools/refresh_token.py：在钉钉 PC 里重开微应用标签页抓新 token。"""
    script = Path(__file__).resolve().parent.parent / "tools" / "refresh_token.py"
    if not script.exists():
        print(f"[cli] 找不到 {script}")
        return 1
    saved = sys.argv[:]
    sys.argv = [str(script)] + (["--dry"] if dry else [])
    try:
        runpy.run_path(str(script), run_name="__main__")
        return 0
    except SystemExit as exc:
        return int(exc.code or 1)
    finally:
        sys.argv = saved


def _ensure_token(cfg: dict, wait_s: float = 0.0) -> None:
    """watch 前检查 token；快过期就先刷新（刷新要动钉钉窗口）。"""
    if not bool(config.get(cfg, "api.auto_refresh_token", True)):
        return
    exp = _token_exp(cfg)
    need = exp <= time.time() + wait_s + 600
    if not need:
        return
    reason = "没有 token 文件" if not exp else f"token 将在 {max(exp - time.time(), 0) / 60:.0f} 分钟后过期"
    print(f"[cli] {reason}，自动刷新 token（需要钉钉已登录且主窗口可操作）", flush=True)
    code = _refresh_token()
    if code != 0:
        print("[cli] 自动刷新失败，请手动跑：python -m src.cli refresh-token", flush=True)
    elif exp and wait_s > 0:
        print(f"[cli] 新 token exp={_token_exp(cfg)}", flush=True)


def _target_date(cfg: dict, raw: str | None) -> Date:
    if raw:
        return Date.fromisoformat(raw)
    return booking.resolve_target(cfg)[1]


# ---------------- 命令 ----------------
def cmd_demo(args) -> int:
    cfg = copy.deepcopy(config.load(args.config))
    at = datetime.now(booking.TZ) + timedelta(seconds=max(args.in_seconds, 2))
    cfg.setdefault("release", {}).update(
        {
            "time": at.strftime("%H:%M:%S"),
            "time_sync": False,
            "retry_window_ms": 8000,
            "poll_early_ms": 500,
            "poll_interval_ms": 200,
        }
    )
    cfg.setdefault("api", {})["adapter"] = "mock"
    cfg.setdefault("target", {})["dry_run"] = True
    cfg.setdefault("runtime", {})["state_dir"] = "state/demo"
    cfg["mock"] = {"busy_rounds": args.busy}
    print(f"[demo] 本地假接口演练，不联网；放号时刻设为 {max(args.in_seconds, 2)} 秒后")
    results = booking.watch(MockAdapter(cfg), cfg)
    if results:
        print("[demo] 演练成功，真实运行时把 target.dry_run 改成 false")
    else:
        print("[demo] 没有抢到（检查 target.courts / target.slots 是否和假数据对得上）")
    return 0


def cmd_list(args) -> int:
    cfg = config.load(args.config)
    adapter = _make_adapter(cfg, args.adapter)
    adapter.login()
    day = _target_date(cfg, args.date)
    options = adapter.list_options(day.isoformat())
    ranked = booking.rank(options, cfg)
    print(f"[list] {day} 共 {len(options)} 个场次，命中目标 {len(ranked)} 个")
    for opt in ranked:
        left = "" if opt.left is None else f" 余 {opt.left}"
        print(f"  {opt.start}-{opt.end}  {opt.court_name}  id={opt.court_id}/{opt.slot_id}{left}")
    return 0


def cmd_book(args) -> int:
    cfg = config.load(args.config)
    adapter = _make_adapter(cfg, args.adapter)
    if isinstance(adapter, HduAdapter):
        _ensure_token(cfg, 0)
        adapter = _make_adapter(cfg, args.adapter)
    adapter.login()
    day = _target_date(cfg, args.date)
    booker = booking.Booker(adapter, cfg)
    results = booker.try_once(day)
    for item in results:
        booker.invite(item)
    if not results:
        print("[book] 没抢到")
        return 1
    notify.send(cfg, f"抢到场地 {day}", json.dumps(results, ensure_ascii=False, indent=2))
    return 0


def cmd_watch(args) -> int:
    cfg = config.load(args.config)
    adapter = _make_adapter(cfg, args.adapter)
    if isinstance(adapter, HduAdapter):
        release, _day = booking.resolve_target(cfg)
        wait_s = max(release.timestamp() - time.time(), 0)
        _ensure_token(cfg, wait_s)
        adapter = _make_adapter(cfg, args.adapter)
    results = booking.watch(adapter, cfg)
    if results:
        notify.send(
            cfg,
            "杭电场馆预约成功",
            json.dumps(results, ensure_ascii=False, indent=2),
        )
    else:
        notify.send(cfg, "杭电场馆预约未成功", "重试窗口内没抢到，需要手动看看。")
    return 0 if results else 1


def cmd_har2api(args) -> int:
    with open(args.har, "r", encoding="utf-8") as f:
        har = json.load(f)
    hits = har2api.analyze(har)
    if not hits:
        print("[har2api] 没在 HAR 里找到 JSON 接口，确认导出时勾选了全部请求")
        return 1
    print(har2api.format_table(hits))
    list_hit = None
    book_hit = None
    if args.list_index is not None:
        list_hit = next((h for h in hits if h.index == args.list_index), None)
        if list_hit is None:
            print(f"[har2api] idx {args.list_index} 不在候选里")
    if args.book_index is not None:
        book_hit = next((h for h in hits if h.index == args.book_index), None)
        if book_hit is None:
            print(f"[har2api] idx {args.book_index} 不在候选里")
    if args.out:
        list_hit = list_hit or har2api.pick(hits, "list")
        book_hit = book_hit or har2api.pick(hits, "book")
        text = har2api.render_skeleton(list_hit, book_hit)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"[har2api] 已写入 {args.out}，接着把 TODO 行按实际返回结构改掉")
    return 0


def _dump_structure(data, prefix: str = "", depth: int = 0) -> list[str]:
    lines: list[str] = []
    if depth > 3:
        return lines
    if isinstance(data, dict):
        for key, value in data.items():
            path = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                lines.append(f"{path}: object")
                lines.extend(_dump_structure(value, path, depth + 1))
            elif isinstance(value, list):
                lines.append(f"{path}: list[{len(value)}]")
                if value:
                    lines.extend(_dump_structure(value[0], path + "[*]", depth + 1))
            else:
                lines.append(f"{path}: {type(value).__name__} = {str(value)[:40]}")
    return lines


def cmd_probe(args) -> int:
    cfg = config.load(args.config)
    session = Session(cfg, state_dir=_state_dir(cfg))
    if not list(session.client.cookies.jar):
        print("[probe] 没有 Cookie，先从浏览器导出到 state/session.json")
        return 1
    payload = json.loads(args.json_body) if args.json_body else None
    resp = session.client.request(
        args.method.upper(),
        args.url,
        params=json.loads(args.params) if args.params else None,
        json=payload,
    )
    print(f"[probe] HTTP {resp.status_code}  {len(resp.content)} bytes")
    try:
        data = resp.json()
    except ValueError:
        print(resp.text[:2000])
        return 0
    for line in _dump_structure(data)[:80]:
        print("  " + line)
    return 0


def cmd_notify_test(args) -> int:
    cfg = config.load(args.config)
    ok = notify.test(cfg)
    print("[notify] 成功" if ok else "[notify] 失败，检查 token")
    return 0 if ok else 1


def cmd_login(args) -> int:
    cfg = config.load(args.config)
    adapter = _make_adapter(cfg, args.adapter)
    adapter.login()
    return 0


def cmd_refresh_token(args) -> int:
    """在钉钉 PC 里重开「场馆速约」标签页，抓一份新 token 写 state/token.json。"""
    return _refresh_token(dry=getattr(args, "dry", False))


def cmd_orders(args) -> int:
    cfg = config.load(args.config)
    adapter = _make_adapter(cfg, args.adapter)
    if not isinstance(adapter, HduAdapter):
        print("[orders] 只有 hdu 适配器支持查订单")
        return 1
    adapter.login()
    items = adapter.orders()
    print(f"[orders] {len(items)} 单")
    for o in items:
        print(
            f"  {o.get('order_date')} {o.get('start_time')}-{o.get('end_time')} "
            f"{o.get('venue_name')} site={o.get('site_id')} order={o.get('order_num')} "
            f"with_friends={o.get('with_friends')} verified={o.get('verified')}"
        )
    return 0


def cmd_time(args) -> int:
    cfg = config.load(args.config)
    adapter = _make_adapter(cfg, args.adapter)
    if not isinstance(adapter, HduAdapter):
        print("[time] 只有 hdu 适配器支持服务器对时")
        return 1
    adapter.login()
    print(f"[time] 本地 {time.strftime('%Y-%m-%d %H:%M:%S')} epoch={time.time():.3f}")
    server = adapter.server_time()
    print(f"[time] 服务器 epoch={server:.3f} -> {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(server))}")
    print(f"[time] 偏移 {adapter.server_offset() * 1000:+.0f} ms")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hdu-badminton", description="杭电「场馆速约」自动预约")
    parser.add_argument("--config", default=None, help="配置文件路径，默认 config.yaml")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("demo", help="本地假接口演练（不联网）")
    p.add_argument("--busy", type=int, default=3, help="前几轮返回空，模拟放号延迟")
    p.add_argument("--in-seconds", type=int, default=5, help="几秒后模拟放号")
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("list", help="查看某天可约场次")
    p.add_argument("--date", default=None)
    p.add_argument("--adapter", default=None)
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("book", help="立刻抢一次")
    p.add_argument("--date", default=None)
    p.add_argument("--adapter", default=None)
    p.set_defaults(func=cmd_book)

    p = sub.add_parser("watch", help="等到放号时刻自动抢")
    p.add_argument("--adapter", default=None)
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("har2api", help="从 HAR 生成 api.yaml 骨架")
    p.add_argument("--har", required=True)
    p.add_argument("--out", default=None)
    p.add_argument("--list-index", type=int, default=None)
    p.add_argument("--book-index", type=int, default=None)
    p.set_defaults(func=cmd_har2api)

    p = sub.add_parser("probe", help="带 Cookie 探接口，打印返回结构")
    p.add_argument("--url", required=True)
    p.add_argument("--method", default="GET")
    p.add_argument("--params", default=None, help="查询串的 JSON，如 '{\"date\":\"2026-12-03\"}'")
    p.add_argument("--json-body", default=None, help="请求体 JSON")
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser("notify-test", help="测试微信通知")
    p.set_defaults(func=cmd_notify_test)

    p = sub.add_parser("login", help="检查登录态")
    p.add_argument("--adapter", default=None)
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("refresh-token", help="从钉钉 PC 抓取新的 token（重开微应用标签页）")
    p.add_argument("--dry", action="store_true", help="只看窗口和计划，不动手")
    p.set_defaults(func=cmd_refresh_token)

    p = sub.add_parser("orders", help="查看我的预约订单")
    p.add_argument("--adapter", default=None)
    p.set_defaults(func=cmd_orders)

    p = sub.add_parser("time", help="服务器时间与本地偏移")
    p.add_argument("--adapter", default=None)
    p.set_defaults(func=cmd_time)

    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
