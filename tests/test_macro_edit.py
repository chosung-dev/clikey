"""MCP 로 매크로 고치기·지켜보기 테스트 — 실제 마우스/키보드를 건드리지 않는다.

    python tests/test_macro_edit.py

라이브러리와 앱 상태는 임시 폴더에 둔다. 화면 찍기는 가짜로 바꾼다.
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_HOME = tempfile.mkdtemp()
os.environ["HOME"] = _HOME
os.environ["USERPROFILE"] = _HOME
_LIB = os.path.join(_HOME, "lib")
os.environ["CLIKEY_LIBRARY"] = _LIB

import numpy as np  # noqa: E402

from core import backups, capture  # noqa: E402
from core.graph import Graph  # noqa: E402
from core.graph import edit  # noqa: E402
from core.graph.model import VISION_MAX_TOKENS, vision_tokens  # noqa: E402


def chain():
    """start → a(delay) → b(delay) → end"""
    g = Graph()
    g.add_node("start", node_id="start")
    g.add_node("delay", {"seconds": 0}, node_id="a")
    g.add_node("delay", {"seconds": 0}, node_id="b")
    g.add_node("stop", node_id="end")
    g.connect("start", "a")
    g.connect("a", "b")
    g.connect("b", "end")
    for i, nid in enumerate(("start", "a", "b", "end")):
        g.layout[nid] = [0, i * 120]
    return g


def body(blocks):
    """툴 결과의 첫 글 덩어리를 dict 로."""
    return json.loads(blocks[0].text)


# ---------------------------------------------------------------- 편집 명령


def test_insert_after_splices_into_chain():
    r = edit.apply(chain(), [{"op": "add_node", "type": "key_press", "id": "k",
                              "params": {"key": "a"}, "after": {"node": "a"}}])
    g = r.graph
    assert g.next_id("a", "next") == "k"
    assert g.next_id("k", "next") == "b"
    assert g.nodes["k"].params["key"] == "a"
    assert g.nodes["k"].params["hold"] is None          # 기본값이 채워진다
    assert g.layout["k"] == [0, 120 + edit.STEP_Y]       # 앞 노드 아래
    assert g.validate() == []


def test_new_ids_usable_in_later_ops():
    r = edit.apply(chain(), [
        {"op": "add_node", "type": "image_match", "id": "find"},
        {"op": "connect", "from": "a", "to": "find"},
        {"op": "connect", "from": "find", "port": "true", "to": "b"},
        {"op": "connect", "from": "find", "port": "false", "to": "end"},
    ])
    g = r.graph
    assert g.next_id("a", "next") == "find"
    assert g.next_id("find", "true") == "b"
    assert g.next_id("find", "false") == "end"


def test_error_leaves_original_untouched():
    original = chain()
    before = original.to_json()
    try:
        edit.apply(original, [
            {"op": "update_node", "id": "a", "params": {"seconds": 5}},
            {"op": "connect", "from": "a", "port": "true", "to": "b"},   # delay 엔 true 없음
        ])
    except edit.EditError as exc:
        assert exc.index == 1
        assert "true" in str(exc)
    else:
        raise AssertionError("틀린 포트를 받아들였다")
    assert original.to_json() == before


def test_remove_heals_single_output():
    r = edit.apply(chain(), [{"op": "remove_node", "id": "a"}])
    assert "a" not in r.graph.nodes
    assert r.graph.next_id("start", "next") == "b"


def test_remove_without_heal_warns():
    r = edit.apply(chain(), [{"op": "remove_node", "id": "a", "heal": False}])
    assert r.graph.next_id("start", "next") is None
    assert r.warnings


def test_fixed_nodes_protected():
    for op in ({"op": "remove_node", "id": "start"},
               {"op": "add_node", "type": "stop"}):
        try:
            edit.apply(chain(), [op])
        except edit.EditError:
            continue
        raise AssertionError(f"막지 못했다: {op}")


def test_update_unset_and_name():
    g = chain()
    g.nodes["a"].params["note"] = "메모"
    r = edit.apply(g, [{"op": "update_node", "id": "a", "params": {"seconds": 2},
                        "unset": ["note"], "name": "잠깐"}])
    node = r.graph.nodes["a"]
    assert node.params == {"seconds": 2} and node.name == "잠깐"


def test_unknown_param_warns_but_applies():
    r = edit.apply(chain(), [{"op": "update_node", "id": "a", "params": {"secs": 1}}])
    assert r.warnings and r.graph.nodes["a"].params["secs"] == 1


def test_bad_ops_rejected():
    for ops in ([], [{"op": "explode"}], [{"op": "add_node", "type": "nope"}],
                [{"op": "add_node", "type": "delay", "id": "a"}],          # 겹치는 id
                [{"op": "add_node", "type": "delay", "id": "../x"}],
                [{"op": "update_node", "id": "a"}],                          # 바꿀 것 없음
                [{"op": "disconnect", "from": "end"}]):
        try:
            edit.apply(chain(), ops)
        except edit.EditError:
            continue
        raise AssertionError(f"받아들였다: {ops}")


def test_describe_shows_next():
    d = edit.describe(chain())
    a = next(n for n in d["nodes"] if n["id"] == "a")
    assert a["next"] == {"next": "b"} and a["ports"] == ["next"]
    assert d["problems"] == []


# ---------------------------------------------------------------- 되돌리기


def test_backup_undo_and_guard():
    folder = tempfile.mkdtemp()
    path = os.path.join(folder, "m.clikey")
    with open(path, "w", encoding="utf-8") as f:
        f.write("v1")
    backups.save(path, "v1", "v2", "첫 고치기")
    with open(path, "w", encoding="utf-8") as f:
        f.write("v2")
    assert backups.count(path) == 1
    assert backups.undo(path) == "첫 고치기"
    assert open(path, encoding="utf-8").read() == "v1"
    assert backups.count(path) == 0

    # 고친 뒤에 사람이 바꿨으면 멈춘다
    backups.save(path, "v1", "v2")
    with open(path, "w", encoding="utf-8") as f:
        f.write("사람이 고침")
    try:
        backups.undo(path)
    except backups.UndoError:
        pass
    else:
        raise AssertionError("사람의 변경을 덮어썼다")
    backups.undo(path, force=True)
    assert open(path, encoding="utf-8").read() == "v1"
    shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------- 화면 그림


def test_fit_scale_respects_vision_limits():
    for w, h in ((800, 600), (1920, 1080), (2560, 1440), (3840, 1080),
                 (5120, 1440), (3840, 2160), (7680, 2160)):
        s = capture.fit_scale(w, h)
        iw, ih = int(w * s), int(h * s)
        assert max(iw, ih) <= 2576, (w, h, s)
        assert vision_tokens(iw, ih) <= VISION_MAX_TOKENS, (w, h, s)
    assert capture.fit_scale(1920, 1080) == 1.0
    assert capture.fit_scale(2560, 1440) == 1.0


def test_render_reports_mapping():
    img = np.zeros((2160, 3840, 3), dtype=np.uint8)
    png, meta = capture.render(img, (-1920, 0), grid=True)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert meta["region"] == [-1920, 0, 1920, 2160]
    assert meta["scale"] < 1
    assert "grid" in meta


def test_normalize_region():
    assert capture.normalize_region(None) is None
    assert capture.normalize_region([1, 2, 3.4, 4]) == (1, 2, 3, 4)
    for bad in ([1, 2, 3], [5, 5, 1, 9], "abc"):
        try:
            capture.normalize_region(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


# ---------------------------------------------------------------- MCP 툴


def _mcp():
    import clikey_mcp

    clikey_mcp.set_ui(None)
    # 진짜 화면 대신 작은 검은 그림
    clikey_mcp.capture.snapshot = lambda region=None, grid=True: (
        b"\x89PNG fake", {"region": [0, 0, 10, 10]})
    return clikey_mcp


def test_tools_create_edit_undo():
    m = _mcp()
    made = body(m.create_macro("테스트", "새 매크로"))
    assert made["ok"], made

    got = body(m.get_macro("테스트/새 매크로"))
    assert {n["id"] for n in got["nodes"]} == {"start", "end"}

    dry = body(m.edit_macro("새 매크로", [
        {"op": "add_node", "type": "delay", "id": "w", "params": {"seconds": 0},
         "after": "start"},
        {"op": "connect", "from": "w", "to": "end"}], dry_run=True))
    assert dry["ok"] and not dry["saved"]
    assert body(m.get_macro("새 매크로"))["undo_available"] == 0

    done = body(m.edit_macro("새 매크로", [
        {"op": "add_node", "type": "delay", "id": "w", "params": {"seconds": 0},
         "after": "start"},
        {"op": "connect", "from": "w", "to": "end"}]))
    assert done["ok"] and done["saved"] and done["undo_available"] == 1, done
    got = body(m.get_macro("새 매크로"))
    w = next(n for n in got["nodes"] if n["id"] == "w")
    assert w["next"] == {"next": "end"}

    bad = body(m.edit_macro("새 매크로", [{"op": "remove_node", "id": "nope"}]))
    assert not bad["ok"]
    assert body(m.get_macro("새 매크로"))["undo_available"] == 1

    undone = body(m.undo_macro_edit("새 매크로"))
    assert undone["ok"], undone
    assert {n["id"] for n in body(m.get_macro("새 매크로"))["nodes"]} == {"start", "end"}


def test_create_macro_stays_in_library():
    m = _mcp()
    for folder in ("..", ".images", "a/b", ""):
        assert not body(m.create_macro(folder, "x"))["ok"], folder
    assert not body(m.create_macro("테스트2", "a:b"))["ok"]


class _FakeUi:
    def __init__(self, state):
        self.state = state
        self.changed_paths = []

    def editor_state(self, path):
        return self.state

    def changed(self, path):
        self.changed_paths.append(str(path))


def test_edit_respects_open_editor():
    m = _mcp()
    body(m.create_macro("편집기", "열린 것"))
    op = [{"op": "add_node", "type": "delay", "after": "start"}]

    m.set_ui(_FakeUi("dirty"))
    assert not body(m.edit_macro("열린 것", op))["ok"]

    ui = _FakeUi("clean")
    m.set_ui(ui)
    assert body(m.edit_macro("열린 것", op))["ok"]
    assert ui.changed_paths, "편집기에 다시 읽으라고 알리지 않았다"
    m.set_ui(None)


def _graph_macro(m, folder, name):
    """start → a → b → end, 모두 대기 0초 — 하드웨어를 건드리지 않는다."""
    body(m.create_macro(folder, name))
    body(m.edit_macro(name, [
        {"op": "add_node", "type": "delay", "id": "a", "params": {"seconds": 0},
         "after": "start"},
        {"op": "add_node", "type": "delay", "id": "b", "params": {"seconds": 0},
         "after": "a"},
        {"op": "connect", "from": "b", "to": "end"}]))


def test_breakpoint_pause_step_continue():
    m = _mcp()
    _graph_macro(m, "실행", "멈춤점")

    first = m.run_macro("멈춤점", breakpoints=["a"], trace=True)
    head = body(first)
    assert head["status"] == "paused" and head["node"]["id"] == "a", head
    assert len(first) == 3                    # 글 · 화면 설명 · 그림
    token = head["token"]

    # resume_macro 는 이 자리의 툴이 아니다
    wrong = body(m.resume_macro(token, "x"))
    assert wrong["status"] == "paused" and "continue_macro" in wrong["text"]

    nxt = body(m.continue_macro(token, step=True))
    assert nxt["status"] == "paused" and nxt["node"]["id"] == "b", nxt

    end = body(m.continue_macro(token))
    assert end["status"] == "finished" and end["ok"], end
    assert end["visited"] == ["start", "a", "b", "end"], end["visited"]


def test_bad_breakpoint_rejected():
    m = _mcp()
    _graph_macro(m, "실행", "틀린 멈춤점")
    res = body(m.run_macro("틀린 멈춤점", breakpoints=["zzz"]))
    assert not res["ok"] and "zzz" in res["text"]
    from core import runlock
    assert runlock.holder() is None           # 실행권을 잡지 않았다


def test_stop_while_paused_releases_lock():
    m = _mcp()
    _graph_macro(m, "실행", "멈추기")
    head = body(m.run_macro("멈추기", breakpoints=["b"]))
    assert head["status"] == "paused"
    res = body(m.stop_macro(head["token"]))
    assert res["status"] == "finished" and res["reason"] == "stopped", res
    from core import runlock
    assert runlock.holder() is None


def test_screenshot_at_end():
    m = _mcp()
    _graph_macro(m, "실행", "끝 화면")
    blocks = m.run_macro("끝 화면", screenshot_at_end=True)
    assert body(blocks)["ok"]
    assert len(blocks) == 3, blocks


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
        except Exception as exc:
            failed += 1
            print(f"FAIL  {fn.__name__}")
            print(f"      {type(exc).__name__}: {str(exc)[:300]}")
        else:
            print(f"ok    {fn.__name__}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    shutil.rmtree(_HOME, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
