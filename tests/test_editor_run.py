"""편집기가 대시보드에서 시작한 실행을 넘겨받는지 — 실제로 매크로를 돌리지 않는다.

    python tests/test_editor_run.py
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 앱 상태와 라이브러리는 임시 폴더로 돌린다
_TMP = tempfile.mkdtemp(prefix="clikey-editor-run-")
os.environ["CLIKEY_LIBRARY"] = os.path.join(_TMP, "lib")
os.environ["HOME"] = os.environ["USERPROFILE"] = os.path.join(_TMP, "home")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from core.graph import Graph  # noqa: E402
from core.graph.engine import RunResult, StopReason  # noqa: E402
from ui_qt.runner import MacroRunner  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)


class FakeRunner(MacroRunner):
    """돌지 않고 '도는 중' 이라고만 말하는 실행기."""

    def __init__(self):
        super().__init__()
        self.alive = True
        self.stopped = False

    @property
    def running(self) -> bool:
        return self.alive

    def stop(self) -> None:
        self.stopped = True


def _editor():
    from ui_qt.editor import EditorWindow

    g = Graph()
    start = g.add_node("start", node_id="s")
    wait = g.add_node("delay", {"seconds": 1}, node_id="w")
    end = g.add_node("stop", node_id="e")
    g.connect(start.id, wait.id)
    g.connect(wait.id, end.id)
    path = Path(_TMP) / "lib" / "t" / "run.clikey"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(g.to_json(), encoding="utf-8")
    return EditorWindow(path)


def test_editor_shows_and_stops_dashboard_run():
    editor = _editor()
    try:
        assert editor.run_btn.isEnabled()
        assert not editor.is_running

        fake = FakeRunner()
        editor.adopt_run(fake)
        assert editor.is_running
        assert not editor.run_btn.isEnabled()
        assert editor.stop_btn.isEnabled()
        assert "실행 중" in editor.status.text(), editor.status.text()

        # 지나가는 노드가 캔버스에 표시된다
        fake.node_entered.emit("w")
        app.processEvents()
        assert editor.made["w"].view.running

        # 편집기의 중지(버튼·정지 키)가 그 실행을 멈춘다
        editor.stop_macro()
        assert fake.stopped

        # 끝나면 원래대로
        fake.alive = False
        fake.finished.emit(RunResult(StopReason.STOPPED, 3, 1.0))
        app.processEvents()
        assert not editor.is_running
        assert editor.run_btn.isEnabled()
        assert not editor.stop_btn.isEnabled()
        assert not editor.made["w"].view.running
        assert editor._adopted is None
    finally:
        editor.binder.clear()
        editor.deleteLater()


def test_finished_run_is_not_adopted():
    editor = _editor()
    try:
        fake = FakeRunner()
        fake.alive = False
        editor.adopt_run(fake)
        assert editor._adopted is None
        assert editor.run_btn.isEnabled()
    finally:
        editor.binder.clear()
        editor.deleteLater()


def test_editor_follows_mcp_run():
    """Claude(MCP) 실행도 편집기에 보이고, 편집기의 중지로 멈춘다."""
    import threading
    import time
    from contextlib import nullcontext

    import clikey_mcp
    from core import runlock
    from ui_qt.mcp_bridge import _UiHook

    clikey_mcp.set_ui(None)
    # 실제 전역 키는 걸지 않는다
    clikey_mcp.runreport.stop_hotkey = lambda *a, **k: nullcontext()
    # 멈춤점에서 찍는 화면도 진짜 화면 대신
    clikey_mcp.capture.snapshot = lambda region=None, grid=True: (
        b"\x89PNG fake", {"region": [0, 0, 10, 10]})

    editor = _editor()
    hook = _UiHook()
    g = Graph()
    s = g.add_node("start", node_id="s")
    w = g.add_node("delay", {"seconds": 0.3}, node_id="w")
    e = g.add_node("stop", node_id="e")
    g.connect(s.id, w.id)
    g.connect(w.id, e.id)
    # 'w' 에서 멈춰 세워 둔 채로 편집기 상태를 본다
    run = clikey_mcp._Run("run", g, 1, 0.0, 30.0, breakpoints=["w"])
    view = hook._RunView(run)
    run.watch = view
    try:
        editor.adopt_run(view, "Claude 가")
        assert editor.is_running
        assert not editor.run_btn.isEnabled() and editor.stop_btn.isEnabled()
        assert editor.status.text().startswith("Claude 가 실행 중"), editor.status.text()

        assert runlock.acquire("run")
        worker = threading.Thread(target=run._work, daemon=True)
        worker.start()
        assert run.surfaced.wait(5), "멈춤점에 닿지 않았다"
        app.processEvents()
        assert editor.made["w"].view.running        # 멈춘 노드가 보인다

        editor.stop_macro()                           # 정지 키·버튼과 같다
        worker.join(5)
        assert run.done
        deadline = time.monotonic() + 5
        while editor.is_running and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        assert not editor.is_running
        assert editor.run_btn.isEnabled() and not editor.stop_btn.isEnabled()
        assert not editor.made["w"].view.running
        assert runlock.holder() is None
    finally:
        run.stop.set()
        runlock.release()
        editor.binder.clear()
        editor.deleteLater()


def test_home_list_shows_mcp_run():
    """Claude 실행도 대기 화면 목록에 '실행 중' 으로 뜨고, 다시 읽어도 남는다."""
    from ui_qt.home import RUNNING, WAITING, HomeWindow

    editor = _editor()                     # 라이브러리에 t/run.clikey 를 만든다
    editor.binder.clear()
    editor.deleteLater()

    home = HomeWindow()
    try:
        macro = next(m for m in home.macros if m.name == "run")
        assert macro.status == WAITING

        from core import runlog

        fake = FakeRunner()
        runlog.mark(macro.path)            # MCP 의 run_macro 가 시작하며 적는다
        home.watch_outside_run(macro.path, fake)
        assert macro.status == RUNNING
        assert macro.last_run == runlog.text(macro.path) != "", macro.last_run

        # 실행 중에 디스크를 다시 읽어도(편집기 저장·Claude 수정) 그대로
        home.reload()
        macro = next(m for m in home.macros if m.name == "run")
        assert macro.status == RUNNING

        fake.alive = False
        fake.finished.emit(RunResult(StopReason.COMPLETED, 2, 0.5))
        app.processEvents()
        assert macro.status == WAITING
    finally:
        home.binder.clear()
        home.deleteLater()


def test_narrow_drawer_closes_on_outside_click():
    """좁은 창에서 펼친 폴더 서랍은 오른쪽 빈 자리를 누르면 접힌다."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from ui_qt import theme as T
    from ui_qt.home import HomeWindow

    home = HomeWindow()
    try:
        home.resize(T.BP_HIDE_SIDEBAR - 100, 500)
        home.show()
        app.processEvents()
        assert home._sidebar_floating and not home._drawer_open

        home._toggle_sidebar()                       # 폴더 버튼으로 펼친 것과 같다
        app.processEvents()
        assert home._drawer_open and home.sidebar.isVisible()

        # 서랍 안을 누르면 그대로
        QTest.mouseClick(home.sidebar, Qt.LeftButton, pos=QPoint(20, 300))
        app.processEvents()
        assert home._drawer_open

        # 오른쪽 목록의 빈 자리를 누르면 접힌다
        target = home.scroll.viewport()
        x = home.width() - 40 - target.mapTo(home, QPoint(0, 0)).x()
        QTest.mouseClick(target, Qt.LeftButton, pos=QPoint(x, 300))
        app.processEvents()
        assert not home._drawer_open and not home.sidebar.isVisible()

        # 접힌 뒤에는 클릭을 지켜보지 않는다
        assert not home._watching_outside
    finally:
        home.binder.clear()
        home.close()
        home.deleteLater()


def test_app_runs_have_no_time_limit():
    """앱에서 돌리는 실행은 10분 같은 시간 제한 없이 계속 돈다."""
    from ui_qt import runner as runner_mod

    seen = {}
    real = runner_mod.GraphExecutor

    class Spy(real):
        def __init__(self, *a, **k):
            seen.update(k)
            super().__init__(*a, **k)

    g = Graph()
    g.add_node("start", node_id="s")
    runner_mod.GraphExecutor = Spy
    try:
        r = MacroRunner()
        assert r.start(g, bind_stop_hotkey=False)
        r._thread.join(5)
    finally:
        runner_mod.GraphExecutor = real
    assert seen.get("max_seconds", "없음") is None, seen.get("max_seconds")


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
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
