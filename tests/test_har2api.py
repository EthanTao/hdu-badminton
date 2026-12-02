"""har2api：从 HAR 里认出查询/下单接口并生成骨架。"""
import json

from src import har2api


def _entry(url, method, resp_json, req_json=None):
    entry = {
        "request": {"url": url, "method": method},
        "response": {
            "status": 200,
            "content": {"mimeType": "application/json", "text": json.dumps(resp_json)},
        },
    }
    if req_json is not None:
        entry["request"]["postData"] = {"text": json.dumps(req_json)}
    return entry


def _har():
    slots = {
        "code": 0,
        "data": [
            {
                "courtId": 7,
                "courtName": "2号场",
                "slots": [{"id": 11, "begin": "18:00", "end": "19:00", "left": 2}],
            }
        ],
    }
    book = {"success": True, "msg": "预约成功", "data": {"orderId": "ST-1"}}
    return {
        "log": {
            "entries": [
                _entry("https://x.hdu.edu.cn/static/app.js", "GET", {"a": 1}),
                _entry("https://x.hdu.edu.cn/api/venue/slots?date=2026-12-03", "GET", slots),
                _entry(
                    "https://x.hdu.edu.cn/api/venue/book",
                    "POST",
                    book,
                    {"courtId": 7, "slotId": 11, "date": "2026-12-03"},
                ),
            ]
        }
    }


def test_analyze_classifies_list_and_book():
    hits = har2api.analyze(_har())
    kinds = {h.kind for h in hits}
    assert "list" in kinds and "book" in kinds
    list_hit = har2api.pick(hits, "list")
    book_hit = har2api.pick(hits, "book")
    assert list_hit.path.endswith("/api/venue/slots")
    assert book_hit.method == "POST"
    assert book_hit.req_body["courtId"] == 7


def test_skeleton_contains_base_url_and_paths():
    hits = har2api.analyze(_har())
    text = har2api.render_skeleton(har2api.pick(hits, "list"), har2api.pick(hits, "book"))
    assert 'base_url: "https://x.hdu.edu.cn"' in text
    assert 'path: "/api/venue/slots"' in text
    assert 'path: "/api/venue/book"' in text
    assert "{{court_id}}" in text


def test_skeleton_without_hits_is_still_valid():
    text = har2api.render_skeleton(None, None)
    assert "/TODO/list" in text and "/TODO/book" in text
