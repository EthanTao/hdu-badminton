"""apispec：JSON 路径与模板渲染。"""
from src import apispec

DATA = {
    "data": {
        "list": [
            {"courtId": 7, "courtName": "2号场", "slots": [{"id": 11, "begin": "18:00", "end": "19:00"}]},
            {"courtId": 8, "courtName": "1号场", "slots": [{"id": 12, "begin": "19:00", "end": "20:00"}]},
        ]
    },
    "total": 2,
}


def test_walk_plain_path():
    assert apispec.walk(DATA, "data.list[0].courtName") == ["2号场"]
    assert apispec.walk(DATA, "total") == [2]


def test_walk_wildcard_and_flatten():
    assert apispec.walk(DATA, "data.list[*].courtName") == ["2号场", "1号场"]
    assert apispec.walk(DATA, "data.list[*].slots[*].id") == [11, 12]


def test_walk_missing_returns_empty():
    assert apispec.walk(DATA, "data.nope.deep") == []
    assert apispec.one(DATA, "data.nope", "默认") == "默认"


def test_render_keeps_type_when_whole_string():
    ctx = {"date": "2026-12-03", "court_id": 7, "flag": True}
    assert apispec.render({"d": "{{date}}", "cid": "{{court_id}}"}, ctx) == {"d": "2026-12-03", "cid": 7}
    assert apispec.render("status={{flag}}", ctx) == "status=True"


def test_render_nested_list():
    ctx = {"slot_id": 11}
    spec = {"json": {"slots": ["{{slot_id}}"], "meta": {"id": "{{slot_id}}"}}}
    assert apispec.render(spec, ctx) == {"json": {"slots": [11], "meta": {"id": 11}}}
