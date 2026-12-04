# core/graph/schema.py
"""노드 종류마다의 이름·기본값·설정 설명.

편집기(ui_qt)와 MCP 서버가 함께 본다. MCP 서버는 PySide6 를 끌고 오지
않아야 하므로 UI 쪽이 아니라 여기에 둔다.
"""
from __future__ import annotations

from typing import Any, Dict

#: 화면에 보이는 노드 이름
LABEL: Dict[str, str] = {
    "start": "시작", "stop": "종료",
    "mouse_click": "마우스 클릭", "mouse_move": "마우스 이동",
    "mouse_down": "마우스 누르기", "mouse_up": "마우스 떼기",
    "key_press": "키 누르기", "key_down": "키 누르고 있기", "key_up": "키 떼기",
    "delay": "대기",
    "notify": "알림",
    "image_match": "이미지 검색", "rgb_match": "색상 일치",
    "ask": "AI 판단", "ai_point": "AI 위치 찾기", "ai_act": "AI 입력",
    "loop": "반복",
}

#: 매크로마다 하나씩만 두고, 지울 수 없는 노드
FIXED_TYPES = ("start", "stop")

#: 새 노드를 만들 때 들어가는 설정
NODE_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "start": {"hotkey": "", "step_delay": 0.03, "mouse_move_duration": 0.0,
              "key_hold": None},
    "stop": {"hotkey": ""},
    "mouse_click": {"button": "left", "pos": {"x": 0, "y": 0}},
    "mouse_move": {"pos": {"x": 0, "y": 0}},
    "mouse_down": {"button": "left"},
    "mouse_up": {"button": "left"},
    "key_press": {"key": "enter", "hold": None},
    "key_down": {"key": "shift"},
    "key_up": {"key": "shift"},
    "delay": {"seconds": 0.5},
    "notify": {"title": "Clikey", "message": "", "seconds": 5, "sound": True},
    "ask": {"prompt": "", "choices": ["1번", "2번", "3번", "4번"], "region": None},
    "ai_point": {"prompt": "", "region": None},
    "ai_act": {"prompt": "", "region": None, "rounds": 5},
    "loop": {"max": 10},
    "rgb_match": {"pos": {"x": 0, "y": 0}, "color": [255, 255, 255], "tolerance": 0},
    "image_match": {"template": "", "region": None, "threshold": 0.9},
}

_POS = ('{"x": 정수, "y": 정수} — 화면 픽셀 좌표(가상 화면 기준, 다른 모니터는 '
        '음수일 수 있음). 축마다 {"ref": "노드id"} 를 넣으면 그 노드(이미지 검색·'
        '색상 일치·AI 위치 찾기)가 찾은 좌표를 쓴다.')
_REGION = "[x1, y1, x2, y2] 화면 픽셀 범위. null 이면 화면 전체."
_BUTTON = '"left" | "right" | "middle"'
_KEY = ('keyboard 라이브러리 키 이름 하나. 예: "enter", "a", "f5", "shift", '
        '"space", "esc", "up"')

#: Claude 가 노드를 고칠 때 보는 설명. 출력 포트는 model.NODE_PORTS 가 정한다.
PARAM_DOCS: Dict[str, Dict[str, str]] = {
    "start": {
        "hotkey": "실행 단축키. 예: \"f8\", \"ctrl+1\", \"num 3\". 빈 문자열이면 없음.",
        "step_delay": "노드 하나를 실행한 뒤 쉬는 초.",
        "mouse_move_duration": "마우스를 옮기는 데 들이는 초. 0 이면 곧바로.",
        "key_hold": "키 누르기 노드의 hold 가 비어 있을 때 누르고 있을 초. null 이면 바로 뗌.",
    },
    "stop": {"hotkey": "실행 중인 이 매크로를 멈추는 단축키."},
    "mouse_click": {"button": _BUTTON, "pos": _POS},
    "mouse_move": {"pos": _POS},
    "mouse_down": {"button": _BUTTON + " — 지금 커서 자리에서 누른다."},
    "mouse_up": {"button": _BUTTON + " — 지금 커서 자리에서 뗀다."},
    "key_press": {
        "key": _KEY,
        "hold": "누르고 있을 초. null 이면 시작 노드의 key_hold, 0 이면 바로 뗌.",
    },
    "key_down": {"key": _KEY + " — 누르기만 한다. 뒤에 key_up 을 꼭 둔다."},
    "key_up": {"key": _KEY},
    "delay": {"seconds": "기다릴 초."},
    "notify": {
        "title": "알림 제목.", "message": "알림 내용.",
        "seconds": "보이는 초.", "sound": "true 면 소리를 낸다.",
    },
    "image_match": {
        "template": "찾을 이미지 PNG 의 절대 경로. capture_template 로 만들 수 있다.",
        "region": _REGION + " 좁힐수록 빠르다.",
        "threshold": "일치율 0~1. 낮추면 조금 달라도 찾는다. 기본 0.9.",
    },
    "rgb_match": {
        "pos": _POS,
        "color": "[r, g, b] 0~255.",
        "tolerance": "채널마다 허용하는 차이 0~255.",
    },
    "loop": {"max": "몸통(loop 출력)을 돌릴 횟수. 0 이면 멈출 때까지."},
    "ask": {
        "prompt": "Claude 에게 물을 말.",
        "choices": "선택지 목록. 하나가 출력 포트 하나가 된다.",
        "region": _REGION,
    },
    "ai_point": {"prompt": "무엇을 찾을지.", "region": _REGION + " 반드시 지정."},
    "ai_act": {
        "prompt": "무엇을 할지.", "region": _REGION + " 반드시 지정.",
        "rounds": "주고받을 최대 횟수.",
    },
}

#: 모든 노드가 가질 수 있는 공통 설정
COMMON_DOCS: Dict[str, str] = {
    "note": "노드 카드에 보일 설명. 비어 있으면 자동 요약이 보인다.",
}
