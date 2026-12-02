"""core.hotkeys 이름 옮기기 테스트 — 실제 키를 걸거나 보내지 않는다.

    python tests/test_hotkeys.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import hotkeys  # noqa: E402


# ---------------------------------------------------------------- 숫자 패드


def test_qt_numpad_name_is_merged():
    # Qt 가 적는 표기, 그리고 예전에 그대로 저장된 값
    assert hotkeys.normalize("Num+3") == "num 3"
    assert hotkeys.normalize("num+3") == "num 3"
    assert hotkeys.normalize("Ctrl+Num+3") == "ctrl+num 3"
    assert hotkeys.normalize("Num++") == "num plus"
    assert hotkeys.normalize("Ctrl+Num+-") == "ctrl+num minus"


def test_numpad_names_survive_normalize():
    for name in hotkeys.NUMPAD_SCAN:
        assert hotkeys.normalize(name) == name, name
        assert hotkeys.normalize("ctrl+" + name) == "ctrl+" + name, name


def test_numpad_display():
    assert hotkeys.display("num 3") == "Num 3"
    assert hotkeys.display("ctrl+num 3") == "Ctrl+Num 3"
    assert hotkeys.display("num plus") == "Num +"
    assert hotkeys.display("num minus") == "Num -"
    assert hotkeys.display("num *") == "Num *"


def test_display_then_normalize_roundtrips():
    for name in list(hotkeys.NUMPAD_SCAN) + ["f8", "ctrl+1", "alt+num 7"]:
        assert hotkeys.normalize(hotkeys.display(name)) == name, name


def test_for_keyboard_uses_numpad_scan_code():
    assert hotkeys.for_keyboard("num 3") == [81]
    assert hotkeys.for_keyboard("ctrl+num 3") == ["ctrl", 81]
    assert hotkeys.for_keyboard("Num+3") == [81]           # 옛 값도
    assert hotkeys.for_keyboard("f8") == "f8"               # 나머지는 그대로
    assert hotkeys.for_keyboard("ctrl+1") == "ctrl+1"


def test_keyboard_accepts_numpad_hotkeys():
    """keyboard 가 실제로 알아듣는지. 키를 걸지는 않는다."""
    import keyboard as kb

    assert kb.parse_hotkey(hotkeys.for_keyboard("num 3")) == (((81,),),)
    steps = kb.parse_hotkey(hotkeys.for_keyboard("ctrl+num 3"))
    assert len(steps) == 1 and steps[0][1] == (81,), steps
    # 이름 "3" 은 윗줄(4)과 숫자 패드(81)를 함께 묶는다 — 그래서 코드로 건다
    assert set(kb.parse_hotkey("3")[0][0]) >= {4, 81}
    for name in hotkeys.NUMPAD_SCAN:
        kb.parse_hotkey(hotkeys.for_keyboard(name))


def test_numpad_is_not_bare_modifier():
    assert not hotkeys.is_bare_modifier("num 3")
    assert not hotkeys.is_bare_modifier("ctrl+num 3")


# ---------------------------------------------------------------- 입력 칸


def _press(field, key, mods):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent

    field.listening = True
    field.keyPressEvent(QKeyEvent(QEvent.KeyPress, key, mods))
    return field.value


def test_hotkey_field_records_numpad():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)  # noqa: F841
    from ui_qt.fields import HotkeyField

    got = []
    field = HotkeyField("", got.append)
    field.grabKeyboard = field.releaseKeyboard = lambda: None
    pad = Qt.KeypadModifier

    assert _press(field, Qt.Key_3, pad) == "num 3"
    assert _press(field, Qt.Key_PageDown, pad) == "num 3"      # NumLock 꺼짐
    assert _press(field, Qt.Key_Plus, pad) == "num plus"
    assert _press(field, Qt.Key_Minus, pad) == "num minus"
    assert _press(field, Qt.Key_3, pad | Qt.ControlModifier) == "ctrl+num 3"
    assert _press(field, Qt.Key_3, Qt.NoModifier) == "3"       # 윗줄 3 은 그대로
    assert _press(field, Qt.Key_PageDown, Qt.NoModifier) == "pgdown"    # keyboard 도 아는 이름
    assert got[0] == "num 3", got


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
