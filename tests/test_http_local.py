"""本地 HTTP 服务集成测试：证明 api.yaml 驱动的真实 adapter 能跑通。

不联网、不碰真实系统：起一个本地 http.server 模拟「查询可约 / 提交预约」两个接口，
用一份 api.yaml 描述它，然后走 HttpApiAdapter 的完整路径（解析 → 下单）。
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from src import apispec
from src.adapters.hdu import HttpApiAdapter
from src.session import Session

DAY = "2026-12-03"

LIST_BODY = {
    "code": 0,
    "data": [
        {
            "courtId": "C1",
            "courtName": "1号场",
            "slots": [
                {"id": "S1", "begin": "18:00", "end": "19:00", "left": 2},
                {"id": "S2", "begin": "19:00:00", "end": "20:00:00", "left": 0},
            ],
        },
        {
            "courtId": "C2",
            "courtName": "2号场",
            "slots": [
                {"id": "S3", "begin": "2026-12-03 18:00:00", "end": "2026-12-03 19:00:00", "left": 1},
            ],
        },
    ],
}

BOOK_BODY = {"success": True, "data": {"orderId": "R123456"}}

seen: dict = {}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静音
        pass

    def _send(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        seen["list_url"] = self.path
        self._send(LIST_BODY)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        seen["book_body"] = json.loads(self.rfile.read(length) or b"{}")
        seen["book_path"] = self.path
        self._send(BOOK_BODY)


@pytest.fixture()
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def write_spec(tmp_path: Path, base_url: str) -> Path:
    spec = {
        "base_url": base_url,
        "headers": {"Content-Type": "application/json"},
        "list": {"path": "/api/venue/slots", "method": "GET", "query": {"date": "{{date}}"}},
        "parse": {
            "items": "data",
            "court_id": "courtId",
            "court_name": "courtName",
            "slots": "slots",
            "slot_id": "id",
            "start": "begin",
            "end": "end",
            "left": "left",
        },
        "book": {
            "path": "/api/venue/book",
            "method": "POST",
            "json": {"courtId": "{{court_id}}", "slotId": "{{slot_id}}", "date": "{{date}}"},
            "success": "success",
            "order_id": "data.orderId",
        },
    }
    import yaml

    path = tmp_path / "api.yaml"
    path.write_text(yaml.safe_dump(spec, allow_unicode=True), encoding="utf-8")
    return path


def test_list_and_book_against_local_server(server, tmp_path):
    spec_path = write_spec(tmp_path, server)
    cfg = {"api": {"file": str(spec_path)}, "runtime": {}}
    sess = Session(cfg, state_dir=str(tmp_path))
    adapter = HttpApiAdapter(cfg, sess)

    options = adapter.list_options(DAY)

    assert len(options) == 3
    assert seen["list_url"].startswith("/api/venue/slots?date=2026-12-03")

    first = options[0]
    assert (first.court_id, first.court_name, first.slot_id) == ("C1", "1号场", "S1")
    assert (first.start, first.end, first.left) == ("18:00", "19:00", 2)
    # 各种时间格式都归一成 HH:MM
    assert options[1].start == "19:00"
    assert options[2].start == "18:00"

    result = adapter.book(first)

    assert result.ok is True
    assert result.order_id == "R123456"
    assert seen["book_path"] == "/api/venue/book"
    assert seen["book_body"] == {"courtId": "C1", "slotId": "S1", "date": DAY}
    sess.close()


def test_dry_run_sends_nothing(server, tmp_path):
    spec_path = write_spec(tmp_path, server)
    cfg = {"api": {"file": str(spec_path)}, "runtime": {}}
    sess = Session(cfg, state_dir=str(tmp_path))
    adapter = HttpApiAdapter(cfg, sess)

    option = adapter.list_options(DAY)[0]
    seen.pop("book_body", None)
    result = adapter.book(option, dry_run=True)

    assert result.ok is True
    assert "[演练]" in result.message
    assert "book_body" not in seen
    sess.close()


def test_missing_parse_raises(server, tmp_path):
    import yaml

    spec = yaml.safe_load(write_spec(tmp_path, server).read_text(encoding="utf-8"))
    spec.pop("parse")
    path = tmp_path / "api_noparse.yaml"
    path.write_text(yaml.safe_dump(spec, allow_unicode=True), encoding="utf-8")
    cfg = {"api": {"file": str(path)}, "runtime": {}}
    sess = Session(cfg, state_dir=str(tmp_path))
    adapter = HttpApiAdapter(cfg, sess)

    with pytest.raises(ValueError):
        adapter.list_options(DAY)
    sess.close()
