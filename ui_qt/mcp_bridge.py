# ui_qt/mcp_bridge.py
"""앱 안에서 MCP 서버를 함께 띄운다.

별도 프로세스로 두면 실행권(core.runlock)을 나눠 볼 수 없다. 앱에서 돌리는
매크로와 Claude 가 시작한 매크로가 서로 마우스를 뺏는 것을 막으려면 같은
파이썬 안에 있어야 한다.

127.0.0.1 에만 붙는다. 밖에서는 닿지 않는다.
"""
from __future__ import annotations

import asyncio
import socket
import threading
from typing import Optional

PORT = 3001
HOST = "127.0.0.1"

_thread: Optional[threading.Thread] = None
_error: Optional[str] = None
_port: Optional[int] = None
_toaster = None          # 메인 스레드에 사는 알림 다리
#: 돌고 있는 uvicorn 서버. 직접 들고 있어야 내릴 수 있다 — mcp.run() 에 맡기면
#: 손잡이가 없어 앱을 껐다 켜는 수밖에 없다.
_server = None


def url(port: int = PORT) -> str:
    return f"http://{HOST}:{port}/mcp"


def register_command(port: int = PORT) -> str:
    """Claude Code 에 등록하는 명령. 설정창에서 그대로 보여준다."""
    return ("claude mcp add --transport http --scope user clikey " + url(port))


def port_is_free(port: int = PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((HOST, port))
        except OSError:
            return False
    return True


def running() -> bool:
    return _thread is not None and _thread.is_alive()


def status() -> str:
    """설정창에 보여줄 한 줄."""
    if _error:
        return _error
    if running():
        return f"포트 {_port} 에서 대기 중"
    return "꺼져 있음"


def start(port: int = PORT) -> bool:
    """서버를 띄운다. 이미 떠 있으면 아무 일도 하지 않는다."""
    global _thread, _error, _port

    if running():
        return True
    if not port_is_free(port):
        _error = f"포트 {port} 가 이미 쓰이고 있습니다"
        return False

    _error = None
    _port = port
    ready = threading.Event()

    # 알림 다리는 반드시 여기서, 메인 스레드에서 만든다. 서버 스레드에서
    # 만들면 그 QObject 가 서버 스레드에 속하게 되고, 실행 스레드가 보낸
    # 신호는 Qt 이벤트 루프가 없는 그곳에 쌓이기만 해 알림이 뜨지 않는다.
    _attach_toast()
    _attach_ui()        # 같은 까닭으로 메인 스레드에서 만든다

    def serve():
        global _error, _server
        try:
            # uvicorn 은 메인 스레드가 아니면 시그널 핸들러를 걸지 않는다.
            # 다만 이벤트 루프는 이 스레드에 직접 만들어 줘야 한다 — 스레드가
            # 처음이라 루프가 없으면 서버가 뜨기도 전에 넘어진다.
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            import uvicorn

            from clikey_mcp import mcp

            # mcp.run() 을 쓰지 않는다. 그쪽은 서버를 안에서 만들고 버려 손잡이가
            # 남지 않아, 끄려면 앱을 통째로 다시 시작해야 한다.
            app = mcp.streamable_http_app(streamable_http_path="/mcp", host=HOST)
            # log_config=None — uvicorn 의 기본 로그 설정은 sys.stdout 에 색을
            # 칠할지 보려고 isatty() 를 부르는데, 창 모드 exe 에서는 stdout 이
            # None 이라 "Unable to configure formatter 'default'" 로 넘어진다.
            _server = uvicorn.Server(uvicorn.Config(
                app, host=HOST, port=port, log_level="warning",
                log_config=None))
            ready.set()
            loop.run_until_complete(_server.serve())
        except Exception as exc:
            _error = f"서버를 띄우지 못했습니다 — {exc}"
        finally:
            _server = None
            ready.set()

    _thread = threading.Thread(target=serve, daemon=True, name="clikey-mcp")
    _thread.start()

    # 임포트에서 넘어지는 것 정도는 바로 알 수 있다. 실제 바인딩까지 기다리지는
    # 않는다 — 앱이 뜨는 것을 붙들 이유가 없다.
    ready.wait(5.0)
    return _error is None


def _attach_toast() -> None:
    """알림 노드를 앱의 토스트에 잇는다.

    화면에 띄우는 일은 UI 스레드에서만 할 수 있으므로 신호를 거쳐 넘긴다 —
    실행 스레드에서 곧바로 부르면 아무것도 뜨지 않는다. 이 함수는 메인
    스레드에서 불러야 한다.
    """
    global _toaster
    try:
        import clikey_mcp

        if _toaster is None:
            _toaster = _Toaster()
        clikey_mcp.set_toast(_toaster.ask)
    except Exception:
        pass


def stop() -> None:
    """서버를 내리고 기다리던 실행을 접는다.

    붙들려 있는 실행부터 풀어준다 — 그대로 두면 마우스를 쥔 채 사라진다.
    """
    global _thread, _server, _port, _error
    try:
        import clikey_mcp

        clikey_mcp.shutdown()
    except Exception:
        pass

    server = _server
    if server is not None:
        # uvicorn 이 제 루프에서 이 값을 들여다본다. 다른 스레드에서 세워도 된다.
        server.should_exit = True

    thread = _thread
    if thread is not None and thread.is_alive():
        thread.join(5.0)

    _thread = None
    _server = None
    _port = None
    _error = None


def apply(enabled: bool, port: int) -> None:
    """설정한 대로 서버를 맞춘다. 이미 그 모습이면 아무 일도 하지 않는다.

    켜고 끄는 데 앱을 다시 시작하지 않아도 되게 한다 — 편집기에 손대던 것이
    있으면 재시작이 그것을 날린다.
    """
    if not enabled:
        if running():
            stop()
        return

    if running():
        if _port == port:
            return
        stop()          # 포트가 바뀌었으면 옮겨 앉는다
    start(port)


class _UiHook:
    """MCP 서버가 화면 쪽에 묻고 알리는 다리.

    MCP 툴은 서버 스레드에서 돈다. 편집기와 목록은 UI 스레드에서만 만질 수
    있으므로, 할 일을 신호로 넘기고 UI 스레드가 끝낼 때까지 기다린다
    (BlockingQueuedConnection). 서버 스레드는 UI 스레드가 아니므로 막히지 않는다.
    """

    def __init__(self):
        from PySide6.QtCore import QObject, Qt, Signal
        from PySide6.QtWidgets import QApplication

        class Bridge(QObject):
            call = Signal(object)

            def __init__(self):
                super().__init__()
                self.call.connect(self._run, Qt.BlockingQueuedConnection)

            @staticmethod
            def _run(box):
                try:
                    box["result"] = box["fn"]()
                except Exception as exc:       # 화면 쪽 사정으로 툴이 넘어지지 않게
                    box["error"] = exc

        class RunView(QObject):
            """MCP 실행을 편집기에 MacroRunner 처럼 보이게 한다.

            편집기의 adopt_run 이 쓰는 것(node_entered·finished 신호, running,
            stop)만 갖춘다. 신호는 실행 스레드에서 나가지만 이 객체는 UI
            스레드에 살므로, 편집기 쪽 처리는 UI 스레드로 넘어가 돈다.
            """
            node_entered = Signal(str)
            finished = Signal(object)

            def __init__(self, run):
                super().__init__()
                self._run = run

            @property
            def running(self) -> bool:
                return not self._run.done

            def stop(self) -> None:
                self._run.stop.set()

            # clikey_mcp._Run 이 실행 스레드에서 부른다
            def node(self, node_id: str) -> None:
                self.node_entered.emit(node_id)

            def done(self, result) -> None:
                self.finished.emit(result)

        self._RunView = RunView
        self._bridge = Bridge()
        app = QApplication.instance()
        if app is not None:
            self._bridge.setParent(app)

    def _on_ui(self, fn):
        box = {"fn": fn}
        self._bridge.call.emit(box)
        return box.get("result")

    @staticmethod
    def _home():
        from PySide6.QtWidgets import QApplication

        from ui_qt.home import HomeWindow

        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, HomeWindow):
                return widget
        return None

    def _editor(self, path):
        home = self._home()
        if home is None:
            return None
        editor = home.editors.get(str(path))
        if editor is None or not editor.isVisible():
            return None
        return editor

    def editor_state(self, path) -> str:
        """'' (열려 있지 않음) · 'clean' · 'dirty' · 'running'."""
        def look():
            editor = self._editor(path)
            if editor is None:
                return ""
            if editor.runner.running:
                return "running"
            editor._check_dirty()
            return "dirty" if editor.dirty else "clean"
        return self._on_ui(look) or ""

    def run_started(self, path, run):
        """MCP 실행이 시작된다. 편집기가 그 실행을 보고 멈출 수 있게 넘긴다.

        돌려준 객체를 실행이 쥐고 노드마다·끝날 때 알린다.
        """
        def attach():
            home = self._home()
            view = self._RunView(run)
            view.setParent(home or self._bridge)
            if home is not None:
                home.watch_outside_run(path, view)
            return view
        return self._on_ui(attach)

    def changed(self, path) -> None:
        """파일을 고쳤다. 열린 편집기와 목록을 새로 읽힌다."""
        def refresh():
            editor = self._editor(path)
            if editor is not None and not editor.dirty:
                editor.reload_from_disk()
            home = self._home()
            if home is not None:
                home.reload()
        self._on_ui(refresh)


def _attach_ui() -> None:
    try:
        import clikey_mcp

        clikey_mcp.set_ui(_UiHook())
    except Exception:
        pass


class _Toaster:
    """알림을 UI 스레드로 넘기는 다리."""

    def __init__(self):
        from PySide6.QtCore import QObject, Signal
        from PySide6.QtWidgets import QApplication

        class Bridge(QObject):
            asked = Signal(str, str, bool, float)

            def __init__(self):
                super().__init__()
                self.asked.connect(self._show)

            @staticmethod
            def _show(title, message, sound, seconds):
                from ui_qt import toast

                toast.show(title, message, sound, seconds)

        self._bridge = Bridge()
        # 앱에 매달아 두어야 가비지 컬렉션에 쓸려가지 않는다
        app = QApplication.instance()
        if app is not None:
            self._bridge.setParent(app)

    def ask(self, title: str, message: str, sound: bool, seconds: float) -> None:
        self._bridge.asked.emit(title, message, sound, seconds)
