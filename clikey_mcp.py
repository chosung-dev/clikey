# clikey_mcp.py
"""Clikey 를 MCP 서버로 내놓는다 — 목록 보기와 실행, 그리고 판단 받기.

화면을 찍는 툴도, 마우스를 움직이는 툴도 내놓지 않는다. 그것을 열면 좌표를
주고받아야 하고 스크린샷 배율·크롭 원점·멀티모니터 음수 오프셋·DPI 가
한꺼번에 얽힌다. 좌표는 사용자가 편집기에서 픽커로 찍어 그래프 안에 두고,
Claude 는 판단 노드의 선택지 가운데 하나를 이름으로 고르기만 한다.

판단이 필요하면 실행을 그 자리에 세우고 `run_macro` 가 먼저 돌아온다.
`resume_macro` 로 답을 넣으면 이어서 돈다. MCP 의 sampling 을 쓰면 한 번에
끝나지만 Claude Code 가 아직 그것을 지원하지 않아 평범한 툴 두 개로 만든다.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import replace
from typing import Any, Dict, List, Optional

from mcp.server import MCPServer
from mcp.server.mcpserver.utilities.types import Image
from mcp_types import TextContent

from core import (backups, capture, hotkeys, library, prefs, runlock,
                  runlog, runreport)
from core.graph import Graph, GraphExecutor
from core.graph import edit as graph_edit
from core.graph import layout as graph_layout
from core.graph.model import Node

mcp = MCPServer("Clikey")

#: 판단을 기다리는 시간. 기다리는 동안 매크로는 마우스·키보드를 붙들고 있으므로
#: 넉넉하게 잡을 수 없다. 사람이 승인 버튼을 눌러야 하는 경우까지는 견디되,
#: Claude 가 답하지 않고 사라지면 실행을 접고 실행권을 놓는다.
DECISION_TIMEOUT = 180.0

#: 툴 호출 하나가 붙들려 있을 수 있는 시간의 위쪽 한계
MAX_RUN_SECONDS = 900.0

_runs: Dict[str, "_Run"] = {}
_runs_guard = threading.Lock()

#: 앱이 켜져 있을 때 ui_qt.mcp_bridge 가 넣어준다. 없으면 알림 노드는 조용히
#: 지나간다 — 서버만 따로 띄웠을 때는 화면에 손댈 방법이 없다.
_toast = None


def set_toast(fn) -> None:
    """알림 노드가 쓸 방법을 건넨다. 엔진의 notify 와 같은 규칙이다."""
    global _toast
    _toast = fn


#: 앱이 켜져 있을 때 ui_qt.mcp_bridge 가 넣어준다. editor_state(path),
#: changed(path), run_started(path, run) 를 가진다. 없으면(서버만 띄웠을 때)
#: 편집기를 살피지 않는다.
_ui = None


def set_ui(hook) -> None:
    global _ui
    _ui = hook


# ---------------------------------------------------------------- 실행 하나


class _Run:
    """돌고 있는 매크로 하나. 판단을 기다리는 동안에도 살아 있다."""

    def __init__(self, name: str, graph: Graph, repeat: int, interval: float,
                 max_seconds: float, breakpoints=(), trace: bool = False,
                 shot_at_end: bool = False, shot_region=None):
        self.name = name
        self.graph = graph
        self.repeat = repeat
        self.interval = interval
        self.max_seconds = max_seconds
        #: 앱에서 돌릴 때와 같은 정지 키 (종료 노드 → 기본 정지 키 → F9)
        self.stop_key = runreport.stop_key_for(graph, prefs.load())

        #: 이 노드에 들어가기 직전에 멈추고 화면을 보여준다
        self.breakpoints = set(breakpoints or ())
        #: 다음 노드에서 또 멈춘다 (continue_macro 의 step)
        self.stepping = False
        self.trace = bool(trace)
        self.visited: List[str] = []
        self.shot_at_end = bool(shot_at_end)
        self.shot_region = shot_region
        self.final_shot = None              # (png, meta)
        self._executor: Optional[GraphExecutor] = None

        self.token = secrets.token_hex(4)
        self.stop = threading.Event()
        self.answered = threading.Event()   # resume 이 답을 넣었다
        self.surfaced = threading.Event()   # 물어볼 것이 생겼거나 끝났다

        self.question: Optional[Dict[str, Any]] = None
        self.answer: Optional[str] = None
        self.result = None
        self.path: List[str] = []
        self.done = False
        self.finished_at = 0.0
        #: 답을 기다리다 시간이 다 됐다. 정지와 같은 방법으로 실행을 접지만
        #: 사용자에게는 다른 이유를 보여야 한다.
        self.expired = False
        self.thread: Optional[threading.Thread] = None
        #: 앱이 켜져 있으면 이 실행을 화면(편집기)에 보이는 쪽. node(id) 와
        #: done(result) 를 가진다. 실행 스레드에서 불리므로 화면 쪽이 넘겨받는다.
        self.watch = None

    def _tell(self, what: str, value) -> None:
        """화면 쪽에 알린다. 화면 사정으로 실행이 넘어지면 안 된다."""
        if self.watch is None:
            return
        try:
            getattr(self.watch, what)(value)
        except Exception:
            pass

    # ------------------------------------------------------------ 판단

    def ask(self, node: Node):
        """엔진이 판단 노드에 닿으면 불린다. 답이 올 때까지 이 자리에 선다.

        고르는 노드(ask)에는 선택지 하나를, 짚는 노드(ai_point)에는 영역 안의
        비율을 돌려준다. 어느 쪽을 물었는지는 kind 로 알린다.
        """
        kind = {"ai_point": "point", "ai_act": "act"}.get(node.type, "choice")
        self.question = {
            "kind": kind,
            "prompt": str(node.params.get("prompt") or ""),
            "choices": list(node.ports) if kind == "choice" else [],
            "shot": _screenshot(node.params.get("region")),
        }
        self.answer = None
        self.answered.clear()
        self.surfaced.set()          # run_macro / resume_macro 를 깨운다

        # 답과 정지를 함께 기다린다. 답만 기다리면 판단 대기 중에 정지 키가 듣지
        # 않아, 사용자가 멈출 방법이 사라진다.
        end = time.monotonic() + DECISION_TIMEOUT
        while not self.answered.is_set():
            if self.stop.is_set():
                return None
            if time.monotonic() > end:
                self.expired = True
                self.stop.set()
                return None
            self.answered.wait(0.05)
        return self.answer

    # ------------------------------------------------------------ 멈춤점

    #: 지나온 노드를 이만큼까지만 적는다
    TRACE_LIMIT = 400

    def on_node(self, node_id: str) -> None:
        """엔진이 노드에 들어가기 직전에 부른다."""
        self._tell("node", node_id)
        if self.trace:
            if len(self.visited) < self.TRACE_LIMIT:
                self.visited.append(node_id)
            elif len(self.visited) == self.TRACE_LIMIT:
                self.visited.append("…")
        if self.stepping or node_id in self.breakpoints:
            self._pause(node_id)

    def _pause(self, node_id: str) -> None:
        """그 노드를 실행하기 전에 서서 화면을 보여주고 continue 를 기다린다.

        기다리는 동안에도 정지 키는 듣는다. 답이 없으면 판단 노드와 같이 시간이
        다 되어 실행을 접는다 — 매크로가 마우스·키보드를 붙들고 있으므로.
        """
        try:
            shot = capture.snapshot(self.shot_region)
        except Exception:
            shot = None
        self.question = {"kind": "pause", "node": node_id, "snapshot": shot}
        self.answer = None
        self.answered.clear()
        self.surfaced.set()

        began = time.perf_counter()
        end = time.monotonic() + DECISION_TIMEOUT
        try:
            while not self.answered.is_set():
                if self.stop.is_set():
                    return
                if time.monotonic() > end:
                    self.expired = True
                    self.stop.set()
                    return
                self.answered.wait(0.05)
        finally:
            # 서 있던 시간은 최대 실행 시간에서 빼 준다
            if self._executor is not None:
                self._executor._waited += time.perf_counter() - began
            self.question = None

    # ------------------------------------------------------------ 실행

    def _work(self) -> None:
        recorder = runreport.PathRecorder(self.graph)
        result = None
        steps = 0
        spent = 0.0
        # 앱에서 돌릴 때와 같은 실행 설정을 쓴다. 빼면 노드 사이 간격이 0 이
        # 되어, 고치려고 돌려 본 실행이 실제 실행과 다르게 움직인다.
        settings = self.graph.run_settings(prefs.load())
        try:
            with runreport.stop_hotkey(self.stop, self.stop_key):
                for turn in range(max(1, self.repeat)):
                    if self.stop.is_set():
                        break
                    if turn and self.stop.wait(max(0.0, self.interval)):
                        break
                    executor = GraphExecutor(
                        self.graph,
                        stop_callback=self.stop.is_set,
                        on_node=self.on_node,
                        on_exit=recorder,
                        ask=self.ask,
                        notify=_notify,
                        step_delay=settings["step_delay"],
                        mouse_move_duration=settings["mouse_move_duration"],
                        max_seconds=self.max_seconds,
                    )
                    self._executor = executor
                    result = executor.run()
                    # 회차마다 실행기를 새로 만들므로 그대로 두면 마지막 한
                    # 바퀴만 셈에 남는다. 몇 번을 돌았든 합쳐서 보고한다.
                    steps += result.steps
                    spent += result.elapsed
                    if result.reason not in runreport.GOOD_REASONS:
                        break
                if result is not None:
                    result = replace(result, steps=steps,
                                     elapsed=round(spent, 3))
        finally:
            if self.shot_at_end:
                try:
                    self.final_shot = capture.snapshot(self.shot_region)
                except Exception:
                    self.final_shot = None
            self.result = result
            self.path = recorder.result()
            self.question = None
            self.done = True
            self.finished_at = time.monotonic()
            self.surfaced.set()
            runlock.release()
            self._tell("done", result)

    def start(self) -> None:
        self.thread = threading.Thread(target=self._work, daemon=True,
                                       name="clikey-run-" + self.token)
        self.thread.start()

    def budget(self) -> float:
        """이 실행이 걸릴 수 있는 시간. repeat 을 셈에 넣는다.

        회차마다 실행기를 새로 만들어 max_seconds 도 회차마다 다시 센다.
        한 회차분만 기다리면 반복 매크로는 늘 '아직 돌고 있음' 으로 돌아간다.
        """
        turns = max(1, self.repeat)
        return min(self.max_seconds * turns + self.interval * (turns - 1) + 5.0,
                   MAX_RUN_SECONDS)

    def wait(self) -> None:
        self.surfaced.wait(self.budget())

    # ------------------------------------------------------------ 결과

    def payload(self) -> list:
        """지금 상태를 툴 결과로. 판단 요청이면 화면 그림을 함께 담는다."""
        if self.done:
            _forget(self.token)
            if self.result is None:
                return [_text({"ok": False, "status": "finished",
                               "reason": "stopped",
                               "text": "실행을 시작하지 못했습니다"})]
            summary = runreport.summarize_run(self.result, self.path)
            if self.expired:
                summary["ok"] = False
                summary["reason"] = "decision_timeout"
                summary["text"] = (
                    "판단을 기다리다 " + str(int(DECISION_TIMEOUT)) +
                    "초가 지나 실행을 접었습니다. 매크로가 마우스·키보드를 "
                    "붙들고 있으므로 오래 기다릴 수 없습니다.")
            if self.trace:
                summary["visited"] = list(self.visited)
            blocks = [_text(summary)]
            if self.final_shot is not None:
                png, meta = self.final_shot
                blocks.append(_text({"final_screen": meta}))
                blocks.append(Image(data=png, format="png"))
            return blocks

        question = self.question
        if question is not None and question["kind"] == "pause":
            return self._pause_payload(question)
        if question is None:
            # 기다린 시간 안에 아무 소식이 없다. 실행은 계속 돌고 있다.
            return [_text({
                "ok": True, "status": "running", "token": self.token,
                "text": "아직 돌고 있습니다. 잠시 뒤 check_macro 에 이 token 을 "
                        "넘겨 결과를 받으세요. 사용자는 "
                        + hotkeys.display(self.stop_key) + " 로 멈출 수 있습니다.",
            })]

        if question["kind"] == "act":
            body = {
                "ok": True,
                "status": "needs_action",
                "token": self.token,
                "prompt": question["prompt"],
                "text": "그림을 보고 할 일을 act_macro 로 보내세요. 좌표는 "
                        "픽셀이 아니라 그림 안의 비율입니다 — 왼쪽 위가 0,0 "
                        "이고 오른쪽 아래가 1,1 입니다. 이 범위 밖은 건드릴 수 "
                        "없습니다. 결과를 보고 더 할 일이 있으면 more 를 true 로 "
                        "두면 화면을 다시 보여줍니다. token 은 "
                        + self.token + " 입니다.",
                "actions": _ACTION_HELP,
            }
        elif question["kind"] == "point":
            body = {
                "ok": True,
                "status": "needs_point",
                "token": self.token,
                "prompt": question["prompt"],
                "text": "그림에서 짚을 자리를 찾아 point_macro 를 부르세요. "
                        "x·y 는 픽셀이 아니라 그림 안의 비율입니다 — 왼쪽 위가 "
                        "0,0 이고 오른쪽 아래가 1,1 입니다. 찾지 못했으면 "
                        "found 를 false 로 두세요. token 은 "
                        + self.token + " 입니다.",
            }
        else:
            body = {
                "ok": True,
                "status": "needs_decision",
                "token": self.token,
                "prompt": question["prompt"],
                "choices": question["choices"],
                "text": "화면을 보고 choices 가운데 하나를 골라 resume_macro 를 "
                        "부르세요. token 은 " + self.token + " 입니다.",
            }
        blocks = [_text(body)]
        if question["shot"] is not None:
            blocks.append(Image(data=question["shot"], format="png"))
        return blocks


    def _pause_payload(self, question) -> list:
        node_id = question["node"]
        node = self.graph.node(node_id)
        here: Dict[str, Any] = {"id": node_id}
        if node is not None:
            here.update({"type": node.type, "name": node.name,
                         "params": node.params, "ports": list(node.ports),
                         "next": {p: self.graph.next_id(node_id, p)
                                  for p in node.ports}})
        body: Dict[str, Any] = {
            "ok": True,
            "status": "paused",
            "token": self.token,
            "node": here,
            "text": "이 노드를 실행하기 직전에 멈췄습니다. 화면을 보고 "
                    "continue_macro 로 이어가세요(step 이면 다음 노드에서 또 "
                    "멈춤). 그만두려면 stop_macro. 오래 두면 "
                    + str(int(DECISION_TIMEOUT)) + "초 뒤 실행을 접습니다.",
        }
        if self.trace:
            body["visited"] = list(self.visited)
        blocks = [_text(body)]
        if question.get("snapshot") is not None:
            png, meta = question["snapshot"]
            blocks.append(_text({"screen": meta}))
            blocks.append(Image(data=png, format="png"))
        return blocks


# ---------------------------------------------------------------- 도우미


#: act_macro 에 넣을 수 있는 동작들. 툴 설명만으로는 모양이 잘 안 잡혀
#: 요청할 때마다 함께 보낸다.
_ACTION_HELP = [
    {"type": "click", "x": 0.5, "y": 0.5, "button": "left|right|middle"},
    {"type": "move", "x": 0.5, "y": 0.5},
    {"type": "drag", "x": 0.1, "y": 0.1, "to_x": 0.9, "to_y": 0.9,
     "button": "left"},
    {"type": "key", "key": "enter"},
    {"type": "text", "text": "칠 글자"},
    {"type": "wait", "seconds": 0.5},
]


#: 물어온 종류마다 답하는 툴이 다르다. 엉뚱한 툴을 부르면 어느 것을 불러야
#: 하는지 알려준다 — 종류를 늘릴 때 이 표만 채우면 된다.
_ANSWER_TOOL = {"choice": "resume_macro", "point": "point_macro",
                "act": "act_macro", "pause": "continue_macro"}


def _wrong_tool(run, question) -> list:
    """이 자리에서 부를 툴이 아니라고 알린다."""
    body = {
        "ok": False,
        "status": {"choice": "needs_decision", "pause": "paused"}.get(
            question["kind"], "needs_" + question["kind"]),
        "token": run.token,
        "text": "이 자리에서는 "
                + _ANSWER_TOOL.get(question["kind"], "resume_macro")
                + " 를 불러야 합니다.",
    }
    if question["kind"] == "choice":
        body["choices"] = question["choices"]
    return [_text(body)]


def _text(body: Dict[str, Any]) -> TextContent:
    return TextContent(type="text",
                       text=json.dumps(body, ensure_ascii=False, indent=2))


def _notify(title: str, message: str, sound: bool, seconds: float) -> None:
    if _toast is not None:
        _toast(title, message, sound, seconds)


def _screenshot(region) -> Optional[bytes]:
    """판단에 쓸 화면. 못 찍으면 None — 글자만으로도 물을 수는 있다."""
    try:
        import cv2

        from core.image_matcher import ImageMatcher

        box = (tuple(region)
               if isinstance(region, (list, tuple)) and len(region) == 4
               else None)
        frame = ImageMatcher._take_screenshot(box)
        ok, buffer = cv2.imencode(".png", frame)
        return buffer.tobytes() if ok else None
    except Exception:
        return None


def _remember(run: _Run) -> None:
    with _runs_guard:
        _runs[run.token] = run


def _forget(token: str) -> None:
    with _runs_guard:
        _runs.pop(token, None)


def _find(token: str) -> Optional[_Run]:
    with _runs_guard:
        return _runs.get(token)


#: 끝난 실행을 이만큼 두었다가 치운다. 결과를 아직 안 읽어간 것을 곧바로
#: 버리면 '만료된 토큰' 만 돌려주게 된다.
KEEP_FINISHED = 600.0


def _sweep() -> None:
    """읽어가지 않은 채 끝난 실행을 치운다.

    payload() 는 결과를 돌려주면서 지우지만, 아무도 부르지 않으면 그대로
    남는다 — 판단을 받고 답하지 않았거나, 오래 도는 실행을 다시 확인하지
    않은 경우다. 앱이 계속 켜져 있는 프로그램이라 쌓이면 그대로 샌다.
    """
    now = time.monotonic()
    with _runs_guard:
        stale = [t for t, r in _runs.items()
                 if r.done and now - r.finished_at > KEEP_FINISHED]
        for token in stale:
            _runs.pop(token, None)


def _load(name: str):
    """이름으로 매크로를 찾는다. '폴더/이름' 도 받는다."""
    wanted = name.strip().replace(chr(92), "/")
    folder, _, leaf = wanted.rpartition("/")

    hits = [m for m in library.scan()
            if m.folder != library.UNFILED and m.name == leaf
            and (not folder or m.folder == folder)]
    if not hits:
        return None, ("‘" + name + "’ 매크로를 찾을 수 없습니다. "
                      "list_macros 로 이름을 확인하세요.")
    if len(hits) > 1:
        where = ", ".join(m.folder + "/" + m.name for m in hits)
        return None, "같은 이름이 여럿입니다. 폴더까지 적어주세요 — " + where
    return hits[0], ""


# ---------------------------------------------------------------- 툴


@mcp.tool()
def list_macros() -> list:
    """저장된 매크로 목록. run_macro 에 넘길 이름을 여기서 확인한다.

    needs_decision 이 true 인 매크로는 도는 도중에 판단을 물어온다.
    """
    _sweep()
    rows = []
    for entry in library.scan():
        if entry.folder == library.UNFILED:
            continue
        rows.append({
            "name": entry.name,
            "folder": entry.folder,
            "nodes": entry.nodes,
            "enabled": entry.enabled,
            "needs_decision": entry.mcp_only,
            "broken": entry.broken,
        })
    return [_text({"macros": rows, "count": len(rows)})]


@mcp.tool()
def run_macro(name: str, repeat: int = 1, interval: float = 0.0,
              max_seconds: float = 60.0, breakpoints: Optional[list] = None,
              trace: bool = False, screenshot_at_end: bool = False,
              screenshot_region: Optional[list] = None) -> list:
    """매크로를 실행한다.

    끝까지 돌면 결과를, 판단 노드에 닿으면 판단 요청(화면 그림과 선택지)을
    돌려준다. 판단 요청을 받으면 resume_macro 로 답해야 이어서 돈다.

    repeat 와 interval 은 반복을 Clikey 쪽에서 돌기 위한 것이다. 같은 매크로를
    여러 번 부르는 대신 여기에 적으면 툴 호출 한 번으로 끝난다.

    고치면서 돌려 볼 때:
    - breakpoints: 노드 id 목록. 그 노드를 실행하기 직전에 멈추고 화면을
      보여준다(status "paused"). continue_macro 로 이어간다.
    - trace: 지나간 노드 id 를 모두 visited 로 돌려준다.
    - screenshot_at_end: 끝난 뒤의 화면을 함께 돌려준다.
    - screenshot_region: 멈춤·끝 화면을 이 범위 [x1, y1, x2, y2] 로만 찍는다.

    오래 걸려 status "running" 으로 돌아오면 함께 온 token 을 wait_for_macro
    에 넘겨 마저 기다린다.

    사용자는 언제든 그 매크로의 정지 단축키(종료 노드의 키, 없으면 설정의
    기본 정지 키)로 멈출 수 있다.
    """
    _sweep()
    entry, problem = _load(name)
    if entry is None:
        return [_text({"ok": False, "status": "finished", "text": problem})]
    if not entry.enabled:
        return [_text({"ok": False, "status": "finished",
                       "text": "‘" + entry.name + "’ 은 사용 안 함 상태입니다."})]

    busy = runlock.holder()
    if busy is not None:
        return [_text({"ok": False, "status": "busy",
                       "text": "‘" + busy + "’ 가 돌고 있습니다. 끝나기를 "
                               "기다리거나 정지 단축키로 멈춘 뒤 다시 부르세요."})]

    try:
        graph = Graph.from_json(entry.path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [_text({"ok": False, "status": "finished",
                       "text": "매크로를 읽을 수 없습니다 — " + str(exc)})]

    problems = graph.validate()
    if problems:
        return [_text({"ok": False, "status": "finished",
                       "text": "실행할 수 없는 매크로입니다",
                       "problems": problems[:5]})]

    stops = [str(b) for b in (breakpoints or [])]
    unknown = [b for b in stops if b not in graph.nodes]
    if unknown:
        return [_text({"ok": False, "status": "finished",
                       "text": "없는 노드에 멈춤점을 걸었습니다: " + ", ".join(unknown)
                               + ". get_macro 로 id 를 확인하세요."})]
    try:
        shot_region = capture.normalize_region(screenshot_region)
    except ValueError as exc:
        return [_text({"ok": False, "status": "finished", "text": str(exc)})]

    # 실행권은 하나뿐이다. 앱에서 돌리는 것과도 같은 것을 본다.
    if not runlock.acquire(entry.name):
        return [_text({"ok": False, "status": "busy",
                       "text": "다른 매크로가 먼저 시작했습니다. 잠시 뒤 다시 부르세요."})]

    run = _Run(entry.name, graph, int(repeat), float(interval),
               min(float(max_seconds), MAX_RUN_SECONDS),
               breakpoints=stops, trace=bool(trace),
               shot_at_end=bool(screenshot_at_end), shot_region=shot_region)
    _remember(run)
    # Claude 가 돌린 것도 실행이다 — 목록의 '마지막 실행' 에 남긴다
    try:
        runlog.mark(entry.path)
    except Exception:
        pass
    # 앱의 편집기도 이 실행을 보고 멈출 수 있게 한다. 편집기가 열려 있으면
    # 이 매크로의 정지 키를 편집기가 쥐고 있기 때문이다.
    if _ui is not None and hasattr(_ui, "run_started"):
        try:
            run.watch = _ui.run_started(entry.path, run)
        except Exception:
            run.watch = None
    run.start()
    run.wait()
    return run.payload()


@mcp.tool()
def resume_macro(token: str, choice: str) -> list:
    """판단 요청에 답하고 실행을 이어간다.

    choice 는 판단 요청의 choices 에 있던 값 그대로여야 한다. 다른 값을 주면
    엉뚱한 곳으로 가지 않고 그 자리에서 멈춘다.
    """
    run = _find(token)
    if run is None:
        return [_text({"ok": False, "status": "finished",
                       "text": "만료되었거나 없는 요청입니다. "
                               "run_macro 로 다시 실행하세요."})]
    if run.done:
        return run.payload()

    question = run.question
    if question is None:
        return [_text({"ok": True, "status": "running", "token": token,
                       "text": "지금은 판단을 기다리는 중이 아닙니다."})]
    if question["kind"] != "choice":
        return _wrong_tool(run, question)

    allowed = question["choices"]
    if choice not in allowed:
        return [_text({"ok": False, "status": "needs_decision", "token": token,
                       "choices": allowed,
                       "text": "‘" + str(choice) + "’ 는 선택지에 없습니다. "
                               + ", ".join(allowed) + " 가운데 하나를 고르세요."})]

    run.surfaced.clear()
    run.answer = choice
    run.answered.set()
    run.wait()
    return run.payload()


@mcp.tool()
def continue_macro(token: str, step: bool = False,
                   breakpoints: Optional[list] = None) -> list:
    """멈춤점에서 멈춘 실행을 이어간다.

    step 이면 다음 노드 하나를 실행하고 다시 멈춘다. breakpoints 를 주면
    멈춤점을 그 목록으로 바꾼다(빈 목록이면 모두 지운다).
    """
    _sweep()
    run = _find(token)
    if run is None:
        return [_text({"ok": False, "status": "finished",
                       "text": "만료되었거나 없는 요청입니다. "
                               "run_macro 로 다시 실행하세요."})]
    if run.done:
        return run.payload()
    question = run.question
    if question is None:
        return [_text({"ok": True, "status": "running", "token": token,
                       "text": "지금은 멈춰 있지 않습니다."})]
    if question["kind"] != "pause":
        return _wrong_tool(run, question)

    if breakpoints is not None:
        stops = [str(b) for b in breakpoints]
        unknown = [b for b in stops if b not in run.graph.nodes]
        if unknown:
            return [_text({"ok": False, "status": "paused", "token": token,
                           "text": "없는 노드입니다: " + ", ".join(unknown)})]
        run.breakpoints = set(stops)
    run.stepping = bool(step)
    run.surfaced.clear()
    run.answered.set()
    run.wait()
    return run.payload()


@mcp.tool()
def stop_macro(token: str) -> list:
    """돌고 있거나 멈춰 있는 실행을 그만둔다. 정지 단축키와 같다."""
    run = _find(token)
    if run is None:
        return [_text({"ok": False, "status": "finished",
                       "text": "만료되었거나 없는 토큰입니다."})]
    run.stop.set()
    run.answered.set()
    run.surfaced.clear()
    run.wait()
    return run.payload()


@mcp.tool()
def check_macro(token: str) -> list:
    """아직 돌고 있는 실행의 결과를 받아온다.

    run_macro 가 status "running" 으로 돌아왔을 때 쓴다. 기다리지 않고 지금
    상태를 그대로 준다 — 끝났으면 결과를, 판단을 기다리는 중이면 그 요청을.
    기다리려면 wait_for_macro 를 쓴다.
    """
    return _peek(token, 0.0)


@mcp.tool()
def wait_for_macro(token: str, wait_seconds: float = 30.0) -> list:
    """돌고 있는 실행이 끝나거나 판단을 물어올 때까지 기다린다.

    check_macro 를 여러 번 부르는 대신 한 번에 기다린다. 그 안에 끝나지
    않으면 다시 "running" 으로 돌아오므로 또 부르면 된다.
    """
    return _peek(token, max(0.0, min(float(wait_seconds), 300.0)))


def _peek(token: str, seconds: float) -> list:
    _sweep()
    run = _find(token)
    if run is None:
        return [_text({"ok": False, "status": "finished",
                       "text": "만료되었거나 없는 토큰입니다. "
                               "run_macro 로 다시 실행하세요."})]
    if seconds and not run.done and run.question is None:
        run.surfaced.wait(seconds)
    return run.payload()


@mcp.tool()
def point_macro(token: str, x: float = 0.0, y: float = 0.0,
                found: bool = True) -> list:
    """‘AI 위치 찾기’ 요청에 자리를 짚어주고 실행을 이어간다.

    x 와 y 는 픽셀이 아니라 받은 그림 안의 비율이다 — 왼쪽 위가 (0, 0),
    오른쪽 아래가 (1, 1). 그림은 오가는 길에 줄어들 수 있어 픽셀로 주고받으면
    조용히 어긋나지만, 비율은 얼마로 줄어들든 같은 자리를 가리킨다.

    찾지 못했으면 found 를 false 로 둔다 — 그러면 '못 찾음' 갈래로 나간다.
    """
    _sweep()
    run = _find(token)
    if run is None:
        return [_text({"ok": False, "status": "finished",
                       "text": "만료되었거나 없는 요청입니다. "
                               "run_macro 로 다시 실행하세요."})]
    if run.done:
        return run.payload()

    question = run.question
    if question is None:
        return [_text({"ok": True, "status": "running", "token": token,
                       "text": "지금은 짚을 자리를 기다리는 중이 아닙니다."})]
    if question["kind"] != "point":
        return _wrong_tool(run, question)

    if found and not (0.0 <= float(x) <= 1.0 and 0.0 <= float(y) <= 1.0):
        return [_text({"ok": False, "status": "needs_point", "token": token,
                       "text": "x 와 y 는 0 과 1 사이의 비율이어야 합니다. "
                               "픽셀 값을 넣지 마세요."})]

    run.surfaced.clear()
    run.answer = {"x": float(x), "y": float(y)} if found else None
    run.answered.set()
    run.wait()
    return run.payload()


@mcp.tool()
def act_macro(token: str, actions: list, more: bool = False,
              give_up: bool = False) -> list:
    """‘AI 입력’ 요청에 할 일을 보내고 실행을 이어간다.

    actions 는 차례로 할 동작의 목록이다. 좌표(x, y, to_x, to_y)는 픽셀이
    아니라 받은 그림 안의 비율이다 — 왼쪽 위가 (0, 0), 오른쪽 아래가 (1, 1).
    범위 밖을 가리키면 아무것도 하지 않고 그 자리에서 멈춘다.

        {"type": "click", "x": 0.5, "y": 0.5, "button": "left"}
        {"type": "move",  "x": 0.5, "y": 0.5}
        {"type": "drag",  "x": 0.1, "y": 0.1, "to_x": 0.9, "to_y": 0.9}
        {"type": "key",   "key": "enter"}
        {"type": "text",  "text": "칠 글자"}
        {"type": "wait",  "seconds": 0.5}

    더 하고 나서 결과를 봐야 하면 more 를 true 로 둔다 — 동작을 마친 뒤 화면을
    다시 찍어 보여준다. 할 수 없는 일이면 give_up 을 true 로 둔다.
    """
    _sweep()
    run = _find(token)
    if run is None:
        return [_text({"ok": False, "status": "finished",
                       "text": "만료되었거나 없는 요청입니다. "
                               "run_macro 로 다시 실행하세요."})]
    if run.done:
        return run.payload()

    question = run.question
    if question is None:
        return [_text({"ok": True, "status": "running", "token": token,
                       "text": "지금은 할 일을 기다리는 중이 아닙니다."})]
    if question["kind"] != "act":
        return _wrong_tool(run, question)

    if not give_up and not isinstance(actions, list):
        return [_text({"ok": False, "status": "needs_action", "token": token,
                       "actions": _ACTION_HELP,
                       "text": "actions 는 동작의 목록이어야 합니다."})]

    run.surfaced.clear()
    run.answer = None if give_up else {"actions": list(actions),
                                       "more": bool(more)}
    run.answered.set()
    run.wait()
    return run.payload()


# ---------------------------------------------------------------- 화면 보기


@mcp.tool()
def screenshot(region: Optional[list] = None, grid: bool = True) -> list:
    """화면을 찍어 보여준다. 매크로 좌표를 정하거나 실행 결과를 확인할 때 쓴다.

    region 은 [x1, y1, x2, y2] 화면 픽셀. 없으면 모든 모니터 전체.
    grid 면 화면 좌표 눈금을 그린다 — 눈금 숫자가 곧 노드에 넣을 픽셀 좌표다.
    그림이 줄었으면 scale 이 1 보다 작다. 좌표를 정밀하게 잡아야 하면 region
    을 좁혀 다시 찍는다(좁으면 줄지 않는다).
    """
    try:
        png, meta = capture.snapshot(region, grid=bool(grid))
    except ValueError as exc:
        return [_text({"ok": False, "text": str(exc)})]
    except Exception as exc:
        return [_text({"ok": False, "text": "화면을 찍지 못했습니다 — " + str(exc)})]
    meta["ok"] = True
    return [_text(meta), Image(data=png, format="png")]


@mcp.tool()
def capture_template(region: list, name: str = "캡처한 이미지") -> list:
    """화면의 한 부분을 잘라 이미지 검색(image_match) 노드의 템플릿으로 저장한다.

    region 은 [x1, y1, x2, y2] 화면 픽셀. 찾을 대상만 딱 맞게 감싸고, 바뀌는
    부분(숫자·애니메이션)은 빼는 편이 잘 찾는다. 돌려받은 path 를 노드의
    template 에 넣는다.
    """
    try:
        box = capture.normalize_region(region)
        if box is None:
            raise ValueError("region 을 주세요.")
        bgr, origin = capture.grab(box)
        import cv2

        ok, buffer = cv2.imencode(".png", bgr)
        if not ok:
            raise RuntimeError("PNG 로 만들지 못했습니다.")
        path = library.save_png(buffer.tobytes(), name)
    except ValueError as exc:
        return [_text({"ok": False, "text": str(exc)})]
    except Exception as exc:
        return [_text({"ok": False, "text": "저장하지 못했습니다 — " + str(exc)})]
    return [_text({"ok": True, "path": str(path),
                   "region": [origin[0], origin[1],
                              origin[0] + bgr.shape[1], origin[1] + bgr.shape[0]],
                   "size": [bgr.shape[1], bgr.shape[0]]}),
            Image(data=buffer.tobytes(), format="png")]


# ---------------------------------------------------------------- 매크로 고치기


_OPS_HELP = [
    {"op": "add_node", "type": "delay", "id": "(선택) 새 id — 같은 호출의 뒤 명령에서 쓸 수 있다",
     "name": "(선택)", "params": {"seconds": 1},
     "after": {"node": "앞 노드 id", "port": "(선택) 출력, 기본은 첫 출력"}},
    {"op": "update_node", "id": "n3", "params": {"바꿀 설정": "값"},
     "unset": ["지울 설정"], "name": "(선택) 새 이름"},
    {"op": "remove_node", "id": "n4", "heal": "(선택, 기본 true) 출력이 하나면 앞뒤를 잇는다"},
    {"op": "connect", "from": "n3", "port": "true", "to": "n5"},
    {"op": "disconnect", "from": "n3", "port": "false"},
]


@mcp.tool()
def macro_reference() -> list:
    """노드 종류마다의 출력 포트·설정 설명과 edit_macro 명령 모양.

    처음 매크로를 고치기 전에 한 번 읽는다.
    """
    return [_text({
        "nodes": graph_edit.node_reference(),
        "common_params": {"note": "노드 카드에 보일 설명"},
        "edit_ops": _OPS_HELP,
        "notes": [
            "좌표는 화면 픽셀이다. screenshot 으로 화면을 보고 정한다.",
            "실행은 시작 노드에서 출력 연결을 따라간다. 출력이 이어지지 않으면 거기서 끝난다.",
            "조건 노드(image_match·rgb_match)는 true/false, 반복(loop)은 loop/done 으로 갈라진다.",
            "고친 뒤에는 run_macro 로 돌려 보고, breakpoints 로 원하는 노드에서 화면을 본다.",
        ],
    })]


@mcp.tool()
def get_macro(name: str) -> list:
    """매크로의 노드와 연결을 모두 읽는다.

    nodes 의 next 는 {출력: 다음 노드 id} 다. problems 가 있으면 실행할 수 없다.
    unreachable 은 시작에서 닿지 않는 노드다.
    """
    entry, problem = _load(name)
    if entry is None:
        return [_text({"ok": False, "text": problem})]
    try:
        graph = Graph.from_json(entry.path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [_text({"ok": False, "text": "매크로를 읽을 수 없습니다 — " + str(exc)})]

    body = {"ok": True, "name": entry.name, "folder": entry.folder}
    body.update(graph_edit.describe(graph))
    body["undo_available"] = backups.count(entry.path)
    return [_text(body)]


def _editor_blocks(entry) -> Optional[str]:
    """편집기 때문에 고칠 수 없으면 그 까닭."""
    if _ui is None:
        return None
    state = _ui.editor_state(entry.path)
    if state == "dirty":
        return ("‘" + entry.name + "’ 이 편집기에 열려 있고 저장하지 않은 변경이 "
                "있습니다. 덮어쓰지 않도록 고치지 않았습니다. 사용자에게 저장하거나 "
                "닫아 달라고 하세요.")
    if state == "running":
        return ("‘" + entry.name + "’ 이 편집기에서 실행 중입니다. 끝난 뒤 다시 "
                "부르세요.")
    return None


@mcp.tool()
def edit_macro(name: str, ops: list, dry_run: bool = False,
               tidy: bool = False) -> list:
    """매크로를 명령 목록으로 고친다. 모양은 macro_reference 의 edit_ops 를 본다.

    명령은 차례로, 모두 함께 적용된다. 하나라도 틀리면 아무것도 바꾸지 않고
    몇 번째가 왜 틀렸는지 알린다. dry_run 이면 저장하지 않고 결과만 보인다.
    tidy 면 노드 자리를 흐름대로 다시 정렬한다.

    고치기 전 내용은 남겨 두므로 undo_macro_edit 로 되돌릴 수 있다. 편집기에
    열려 있으면 저장된 상태일 때만 고치고, 편집기가 새 내용을 다시 읽는다.
    매크로를 실행하지는 않는다.
    """
    entry, problem = _load(name)
    if entry is None:
        return [_text({"ok": False, "text": problem})]

    blocked = None if dry_run else _editor_blocks(entry)
    if blocked:
        return [_text({"ok": False, "text": blocked})]

    try:
        before = entry.path.read_text(encoding="utf-8")
        graph = Graph.from_json(before)
    except Exception as exc:
        return [_text({"ok": False, "text": "매크로를 읽을 수 없습니다 — " + str(exc)})]

    try:
        result = graph_edit.apply(graph, ops)
    except graph_edit.EditError as exc:
        return [_text({"ok": False, "text": str(exc), "changed": False})]

    edited = result.graph
    if tidy:
        edited.layout = {k: list(v) for k, v in graph_layout.arrange(edited).items()}

    body: Dict[str, Any] = {
        "ok": True,
        "saved": not dry_run,
        "changes": result.changes,
        "added": result.added,
    }
    if result.warnings:
        body["warnings"] = result.warnings
    problems = edited.validate()
    if problems:
        body["problems"] = problems
        body["text"] = "저장은 했지만 이대로는 실행할 수 없습니다 — problems 를 고치세요." \
            if not dry_run else "이대로는 실행할 수 없습니다."
    unreachable = edited.unreachable_ids()
    if unreachable:
        body["unreachable"] = unreachable

    if dry_run:
        return [_text(body)]

    after = edited.to_json()
    try:
        entry.path.write_text(after, encoding="utf-8")
    except OSError as exc:
        return [_text({"ok": False, "text": "저장하지 못했습니다 — " + str(exc)})]
    backups.save(entry.path, before, after, summary="; ".join(result.changes)[:500])
    if _ui is not None:
        _ui.changed(entry.path)
    body["undo_available"] = backups.count(entry.path)
    return [_text(body)]


@mcp.tool()
def undo_macro_edit(name: str, force: bool = False) -> list:
    """edit_macro 로 고친 것을 하나씩 되돌린다.

    그 뒤에 사용자가 편집기에서 저장했다면 사람의 변경을 지우지 않도록 멈춘다.
    force 를 true 로 주면 그래도 되돌린다 — 사용자에게 먼저 물어볼 것.
    """
    entry, problem = _load(name)
    if entry is None:
        return [_text({"ok": False, "text": problem})]
    blocked = _editor_blocks(entry)
    if blocked:
        return [_text({"ok": False, "text": blocked})]
    try:
        summary = backups.undo(entry.path, force=bool(force))
    except backups.UndoError as exc:
        return [_text({"ok": False, "text": str(exc)})]
    if _ui is not None:
        _ui.changed(entry.path)
    return [_text({"ok": True, "undone": summary,
                   "undo_available": backups.count(entry.path)})]


@mcp.tool()
def create_macro(folder: str, name: str) -> list:
    """시작·종료 노드만 있는 새 매크로를 만든다. 폴더가 없으면 만든다.

    실행 단축키는 비워 둔다 — 같은 폴더의 다른 매크로와 키가 겹쳐 함께
    실행되지 않게. 사용자가 편집기나 목록에서 정한다.
    """
    folder = (folder or "").strip()
    # 있는 폴더라도 이름 검사는 한다 — '..' 같은 이름으로 라이브러리 밖에
    # 쓰지 않게. allow 는 '이미 있음' 만 넘어가게 한다.
    bad = library.check_folder_name(folder, allow=folder)
    if not bad and folder.startswith("."):
        bad = "점으로 시작하는 폴더는 쓸 수 없습니다."
    if bad:
        return [_text({"ok": False, "text": bad})]
    bad = library.check_macro_name(name, folder)
    if bad:
        return [_text({"ok": False, "text": bad})]

    defaults = prefs.load()
    graph = Graph()
    graph.add_node("start", {
        "hotkey": "",
        "step_delay": defaults["step_delay"],
        "mouse_move_duration": defaults["mouse_move_duration"],
        "key_hold": None,
    }, node_id="start")
    graph.add_node("stop", {"hotkey": defaults["default_stop_key"]}, node_id="end")
    graph.layout["start"] = [0, 0]
    graph.layout["end"] = [0, 320]
    try:
        path = library.create_macro(folder, name.strip(), graph.to_json())
    except OSError as exc:
        return [_text({"ok": False, "text": "만들 수 없습니다 — " + str(exc)})]
    if _ui is not None:
        _ui.changed(path)
    return [_text({"ok": True, "name": folder + "/" + name.strip(),
                   "nodes": {"start": "시작", "end": "종료"},
                   "text": "만들었습니다. start 와 end 사이를 edit_macro 로 채우세요."})]


def shutdown() -> None:
    """앱을 닫을 때 기다리고 있는 실행을 모두 접는다."""
    with _runs_guard:
        runs = list(_runs.values())
        _runs.clear()
    for run in runs:
        run.stop.set()
        run.answered.set()
