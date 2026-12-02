# ui_qt/node_view.py
"""core.graph 그래프를 NodeGraphQt 캔버스에 그린다.

NodeGraphQt 기본 노드는 세로 모드에서 이름을 카드 밖에 그리고 본문이 빈
색 슬래브라, 시안의 카드 모양이 나오도록 QGraphicsItem 을 직접 그린다.
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Dict

from NodeGraphQt import BaseNode, NodeGraph
from NodeGraphQt.constants import (
    LayoutDirectionEnum,
    NodeEnum,
    PipeEnum,
    PipeLayoutEnum,
    ViewerEnum,
)
from NodeGraphQt.qgraphics.node_abstract import AbstractNodeItem
from NodeGraphQt.qgraphics.node_base import NodeItem
from NodeGraphQt.qgraphics.pipe import PipeItem
from NodeGraphQt.qgraphics.port import PortItem
from NodeGraphQt.widgets.viewer import NodeViewer
from Qt import QtCore, QtGui, QtWidgets

from core.graph import Graph
from core.graph.model import CHOICE_TYPES
from ui_qt import theme as T

# ---------------------------------------------------------------- 노드 종류

CATEGORY = {
    "start": "flow", "stop": "flow",
    "mouse_click": "input", "mouse_move": "input",
    "mouse_down": "input", "mouse_up": "input",
    "key_press": "input", "key_down": "input", "key_up": "input",
    "delay": "wait",
    "notify": "wait",
    "image_match": "condition", "rgb_match": "condition",
    "ask": "ai", "ai_point": "ai", "ai_act": "ai",
    "loop": "loop",
}

#: 매크로마다 하나씩만 두고, 지울 수 없는 노드
FIXED_TYPES = ("start", "stop")

LABEL = {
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

def _rgb(hex_color: str):
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


SKIN = {
    "input":     {"border": _rgb("#C5D3F0"), "accent": _rgb(T.ACCENT)},
    "wait":      {"border": _rgb("#D3D6DD"), "accent": _rgb("#6B7280")},
    "condition": {"border": _rgb("#EBD5AE"), "accent": _rgb("#C07818")},
    "loop":      {"border": _rgb("#D3C7EC"), "accent": _rgb("#7350B8")},
    # 판단을 밖에 맡기는 노드. 다른 갈래들과 한눈에 구별되게 따로 둔다.
    "ai":        {"border": _rgb("#B3D6D0"), "accent": _rgb("#1F7A6E")},
    "flow":      {"border": _rgb("#E8C4C1"), "accent": _rgb(T.DANGER)},
}

INK_RGB = _rgb(T.INK)
INK2_RGB = _rgb(T.INK_2)


# ---------------------------------------------------------------- 노드 카드


SNAP_DISTANCE = 8        # 이만큼 가까우면 달라붙는다 (씬 좌표)
GUIDE_REACH = 4000       # 안내선을 이 정도 길이로 그린다

#: 자리를 코드로 옮기는 동안에는 달라붙기를 멈춘다. 자동 정렬이 계산한
#: 좌표가 이웃에 이끌려 몇 픽셀씩 밀리면 애써 맞춘 줄이 어긋난다.
_snapping = True


class AlignGuides:
    """끌고 있는 노드가 다른 노드와 맞았을 때 보여주는 안내선.

    씬에 선 두 개(세로·가로)를 만들어두고 보였다 숨겼다 한다.
    """

    def __init__(self, scene):
        pen = QtGui.QPen(QtGui.QColor(*_rgb(T.ACCENT), 200), 0)
        pen.setStyle(QtCore.Qt.DashLine)

        self.lines = []
        for _ in range(2):
            line = QtWidgets.QGraphicsLineItem()
            line.setPen(pen)
            line.setZValue(10_000)
            line.setVisible(False)
            scene.addItem(line)
            self.lines.append(line)

    def show(self, vertical_x, horizontal_y, anchor):
        if vertical_x is None:
            self.lines[0].setVisible(False)
        else:
            self.lines[0].setLine(vertical_x, anchor.y() - GUIDE_REACH,
                                  vertical_x, anchor.y() + GUIDE_REACH)
            self.lines[0].setVisible(True)

        if horizontal_y is None:
            self.lines[1].setVisible(False)
        else:
            self.lines[1].setLine(anchor.x() - GUIDE_REACH, horizontal_y,
                                  anchor.x() + GUIDE_REACH, horizontal_y)
            self.lines[1].setVisible(True)

    def hide(self):
        for line in self.lines:
            line.setVisible(False)


def _guides(scene) -> AlignGuides:
    """씬마다 하나만 만들어 둔다."""
    found = getattr(scene, "_clikey_guides", None)
    if found is None:
        found = AlignGuides(scene)
        scene._clikey_guides = found
    return found


@lru_cache(maxsize=64)
def _preview_pixmap(path: str, stamp) -> QtGui.QPixmap:
    """카드에 얹을 작은 그림. 파일이 바뀌면 stamp 가 달라져 다시 읽는다."""
    return QtGui.QPixmap(path)


def preview_for(node) -> QtGui.QPixmap:
    """이미지 검색 노드가 찾는 그림. 없으면 빈 QPixmap."""
    if node.type != "image_match":
        return QtGui.QPixmap()
    path = str(node.params.get("template") or "")
    if not path:
        return QtGui.QPixmap()
    try:
        info = os.stat(path)
        stamp = (info.st_mtime_ns, info.st_size)
    except OSError:
        return QtGui.QPixmap()
    return _preview_pixmap(path, stamp)


class ClikeyNodeItem(NodeItem):
    RADIUS = 10.0
    PREVIEW_H = 64          # 미리보기가 차지하는 높이
    PREVIEW_GAP = 8
    PORT_LABEL_H = 14       # 아래 포트 이름이 차지하는 띠
    PORT_LABEL_PAD = 12     # 이름 사이 최소 간격
    # 포트 점은 카드 아래 모서리에 중심이 걸려 반지름만큼 위로 올라온다.
    # 그만큼 비워야 글자가 점에 닿지 않는다.
    PORT_LABEL_GAP = 9
    PORT_LABEL_MAX_W = 340  # 이름이 길어도 카드가 이보다 넓어지지는 않는다
    DETAIL_H = 16           # 제목 아래 설명 한 줄이 차지하는 높이

    def __init__(self, name="node", parent=None):
        super().__init__(name, parent)
        self.title = name
        self.detail = ""
        self.accent = SKIN["wait"]["accent"]
        self.running = False                 # 실행 중 이 노드를 지나는 중
        self.dimmed = False                  # 고를 수 없는 노드 (좌표 고르는 중)
        self.pickable = False                # 좌표를 가져올 수 있는 노드
        self._hovered = False
        self.setAcceptHoverEvents(True)
        self._preview = QtGui.QPixmap()      # 이미지 검색 노드의 그림
        #: 출력 포트 위에 적어줄 이름. 판단 노드의 선택지에만 쓴다 — 세로
        #: 배치에서는 NodeGraphQt 가 포트 라벨을 무조건 숨기므로 직접 그린다.
        self.port_labels: list = []
        self.text_item.setVisible(False)     # 내장 라벨은 카드 밖에 그려진다
        # 위치가 바뀔 때 알림을 받아야 끌면서 맞출 수 있다
        self.setFlag(QtWidgets.QGraphicsItem.ItemSendsGeometryChanges, True)

    # ------------------------------------------------------------ 정렬 스냅

    def itemChange(self, change, value):
        if (change == QtWidgets.QGraphicsItem.ItemPositionChange
                and _snapping and self.scene()):
            value = self._align(value)
        return super().itemChange(change, value)

    def _align(self, pos):
        """다른 노드의 변·중심과 가까우면 그 자리에 맞춘다."""
        rect = self.boundingRect()
        w, h = rect.width(), rect.height()

        # (내 기준선, 상대 기준선) 을 x·y 각각 비교한다
        mine_x = (pos.x(), pos.x() + w / 2, pos.x() + w)
        mine_y = (pos.y(), pos.y() + h / 2, pos.y() + h)

        best_x = best_y = None
        gap_x = gap_y = SNAP_DISTANCE + 1

        for other in self.scene().items():
            if other is self or not isinstance(other, ClikeyNodeItem):
                continue
            o_pos, o_rect = other.pos(), other.boundingRect()
            ow, oh = o_rect.width(), o_rect.height()

            for edge in (o_pos.x(), o_pos.x() + ow / 2, o_pos.x() + ow):
                for index, m in enumerate(mine_x):
                    gap = abs(m - edge)
                    if gap < gap_x:
                        gap_x, best_x = gap, (edge, index)

            for edge in (o_pos.y(), o_pos.y() + oh / 2, o_pos.y() + oh):
                for index, m in enumerate(mine_y):
                    gap = abs(m - edge)
                    if gap < gap_y:
                        gap_y, best_y = gap, (edge, index)

        guide_x = guide_y = None
        if best_x is not None:
            edge, index = best_x
            pos.setX(edge - (0, w / 2, w)[index])
            guide_x = edge
        if best_y is not None:
            edge, index = best_y
            pos.setY(edge - (0, h / 2, h)[index])
            guide_y = edge

        guides = _guides(self.scene())
        if guide_x is None and guide_y is None:
            guides.hide()
        else:
            guides.show(guide_x, guide_y,
                        QtCore.QPointF(pos.x() + w / 2, pos.y() + h / 2))
        return pos

    def mouseReleaseEvent(self, event):
        if self.scene():
            _guides(self.scene()).hide()
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------ 고르기 표시

    def set_pickable(self, on: bool) -> None:
        """좌표를 가져올 수 있는 노드로 표시한다. 마우스를 올리면 티가 난다."""
        self.pickable = on
        self.setCursor(QtCore.Qt.PointingHandCursor if on
                       else QtCore.Qt.ArrowCursor)
        if not on:
            self._hovered = False
        self.update()

    def hoverEnterEvent(self, event):
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    # ------------------------------------------------------------ 미리보기

    def set_preview(self, pixmap) -> None:
        """카드 위쪽에 얹을 그림. 폭은 그대로 두고 높이만 늘어난다."""
        before = self._preview.isNull()
        self._preview = pixmap if pixmap is not None else QtGui.QPixmap()
        if before != self._preview.isNull() and self.scene() is not None:
            self.draw_node()          # 높이가 달라졌으니 포트도 다시 앉힌다
        self.update()

    def _preview_block(self) -> float:
        return 0.0 if self._preview.isNull() else self.PREVIEW_H + self.PREVIEW_GAP

    def _label_font(self) -> QtGui.QFont:
        font = QtGui.QFont()
        font.setPointSizeF(8.0)
        return font

    def _label_gap(self, width: float) -> float:
        """이름 하나가 쓸 수 있는 가로 자리.

        포트는 폭을 (개수 + 1) 로 나눈 자리에 앉는다. 이름은 그 점 위에
        가운데를 맞추므로, 이웃과 부딪히지 않으려면 이 간격 안에 들어와야
        한다. 개수로 나누면 그보다 넓게 잡혀 이름끼리 맞붙는다.
        """
        return width / (len(self.port_labels) + 1)

    def _labels_width(self) -> float:
        """포트 이름이 서로 닿지 않으려면 카드가 이만큼은 넓어야 한다."""
        if not self.port_labels:
            return 0.0
        metrics = QtGui.QFontMetricsF(self._label_font())
        widest = max(metrics.horizontalAdvance(str(name))
                     for name in self.port_labels)
        # 가장 넓은 이름을 기준으로 잡는다 — 자리는 모두 같은 폭이다
        need = (len(self.port_labels) + 1) * (widest + self.PORT_LABEL_PAD)
        # 이름이 길다고 카드가 끝없이 넓어지지는 않게 한다. 넘치면 줄여 적는다.
        return min(need, self.PORT_LABEL_MAX_W)

    def calc_size(self, add_w=0.0, add_h=0.0):
        width, height = super().calc_size(add_w, add_h)
        block = self._preview_block()
        if block:
            # 기본 높이(글자 아래 여백을 품은 값) 위에 얹어야 포트가 글자에
            # 닿지 않는다. 내용만큼만 늘리면 그 여백이 사라진다.
            height = max(height, NodeEnum.HEIGHT.value) + block
        if self.port_labels:
            # 이름이 서로 겹치지 않을 만큼 넓히고, 아래에 적을 자리를 둔다
            width = max(width, self._labels_width())
            height = (max(height, NodeEnum.HEIGHT.value)
                      + self.PORT_LABEL_H + self.PORT_LABEL_GAP)
            # 기본 높이는 제목과 설명 두 줄을 담는 값이다. 설명이 없는데도
            # 그만큼 두면 제목과 이름줄 사이가 휑하게 빈다.
            if not self.detail:
                height -= self.DETAIL_H
        return width, height

    def set_detail(self, text: str) -> None:
        """설명 줄을 바꾼다. 있고 없고가 뒤집히면 높이도 다시 잰다."""
        text = text or ""
        was = bool(self.detail)
        self.detail = text
        if self.port_labels and was != bool(text) and self.scene() is not None:
            self.draw_node()
        self.update()

    def set_port_labels(self, names) -> None:
        names = [str(n) for n in (names or [])]
        if names == self.port_labels:
            return
        self.port_labels = names
        if self.scene() is not None:
            self.draw_node()          # 폭·높이가 달라졌으니 포트도 다시 앉힌다
        self.update()

    def _paint_port_labels(self, painter, rect) -> None:
        """포트 점 바로 위에 선택지 이름을 적는다.

        점만 넷이면 어느 것이 몇 번인지 알 수 없다. 자리는 포트를 앉히는
        규칙(폭을 개수+1 로 나눈 자리)과 똑같이 계산한다.
        """
        ports = [p for p in self.outputs if p.isVisible()]
        if not ports or len(ports) != len(self.port_labels):
            return

        painter.save()
        painter.setFont(self._label_font())
        painter.setPen(QtGui.QColor(*INK2_RGB))
        metrics = QtGui.QFontMetricsF(self._label_font())
        # 이웃한 이름 사이에 손가락 하나쯤은 남긴다
        room = max(24.0, self._label_gap(rect.width()) - 6)
        top = rect.bottom() - self.PORT_LABEL_GAP - self.PORT_LABEL_H

        # 이름줄이 어디서 시작하는지 옅은 선으로 한 번 끊어준다. 없으면 설명
        # 글씨와 같은 덩어리로 읽혀 무엇을 가리키는 이름인지 알기 어렵다.
        painter.setPen(QtGui.QPen(QtGui.QColor(*_rgb(T.RULE_1)), 1.0))
        painter.drawLine(QtCore.QPointF(rect.left() + 10, top - 3),
                         QtCore.QPointF(rect.right() - 10, top - 3))

        painter.setPen(QtGui.QColor(*INK2_RGB))
        for port, name in zip(ports, self.port_labels):
            text = metrics.elidedText(str(name), QtCore.Qt.ElideRight, room)
            middle = port.pos().x() + port.boundingRect().width() / 2
            box = QtCore.QRectF(middle - room / 2, top, room, self.PORT_LABEL_H)
            painter.drawText(box, QtCore.Qt.AlignCenter, text)
        painter.restore()

    def setToolTip(self, text):
        """마우스를 올렸을 때 나오는 안내를 없앤다.

        NodeGraphQt 는 노드 이름(우리 쪽에서는 내부 id)과 종류를 띄우는데,
        카드에 이미 제목과 설명이 적혀 있어 알려줄 것이 없다.
        """
        super().setToolTip("")

    def paint(self, painter, option, widget=None):
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        # 좌표를 가져올 노드를 고르는 중에는 고를 수 없는 것들을 물린다
        if self.dimmed:
            painter.setOpacity(0.25)

        rect = self.boundingRect().adjusted(1.0, 1.0, -1.0, -1.0)
        path = QtGui.QPainterPath()
        path.addRoundedRect(rect, self.RADIUS, self.RADIUS)

        painter.setPen(QtCore.Qt.NoPen)
        painter.fillPath(path, QtGui.QColor(255, 255, 255))

        # 왼쪽 종류 색 띠
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(
            QtCore.QRectF(rect.left(), rect.top(), 6.0, rect.height()),
            QtGui.QColor(*self.accent),
        )
        painter.restore()

        if self.pickable and self._hovered:
            # 고를 수 있는 노드에 마우스를 올렸을 때 — 누르면 된다는 표시
            halo = QtGui.QPainterPath()
            halo.addRoundedRect(
                self.boundingRect().adjusted(-3.0, -3.0, 3.0, 3.0),
                self.RADIUS + 3.0, self.RADIUS + 3.0)
            painter.setPen(QtGui.QPen(QtGui.QColor(*_rgb(T.ACCENT), 60), 4.0))
            painter.drawPath(halo)
            painter.fillPath(path, QtGui.QColor(*_rgb(T.ACCENT_BG)))
            border = QtGui.QColor(*_rgb(T.ACCENT))
            weight = 2.0
        elif self.running:
            # 실행 중인 노드는 초록 테두리 + 바깥 발광으로 눈에 띄게
            glow = QtGui.QPainterPath()
            glow.addRoundedRect(
                self.boundingRect().adjusted(-2.5, -2.5, 2.5, 2.5),
                self.RADIUS + 2.5, self.RADIUS + 2.5)
            painter.setPen(QtGui.QPen(QtGui.QColor(*_rgb(T.RUN), 70), 3.0))
            painter.drawPath(glow)
            border = QtGui.QColor(*_rgb(T.RUN))
            weight = 2.0
        elif self.selected:
            border = QtGui.QColor(*_rgb(T.ACCENT))
            weight = 1.8
        else:
            border = QtGui.QColor(*self.border_color[:3])
            weight = 1.0

        painter.setPen(QtGui.QPen(border, weight))
        painter.drawPath(path)

        left = rect.left() + 16
        width = rect.width() - 24
        top = rect.top() + self._preview_block()

        if not self._preview.isNull():
            box = QtCore.QRectF(left, rect.top() + self.PREVIEW_GAP,
                                width, self.PREVIEW_H)
            shot = self._preview
            if shot.width() > box.width() or shot.height() > box.height():
                shot = shot.scaled(int(box.width()), int(box.height()),
                                   QtCore.Qt.KeepAspectRatio,
                                   QtCore.Qt.SmoothTransformation)
            painter.drawPixmap(
                QtCore.QPointF(box.center().x() - shot.width() / 2,
                               box.center().y() - shot.height() / 2), shot)

        font = painter.font()
        font.setPointSizeF(9.5)
        font.setWeight(QtGui.QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QtGui.QColor(*INK_RGB))
        painter.drawText(
            QtCore.QRectF(left, top + 9, width, 18),
            QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter,
            self.title,
        )

        if self.detail:
            font.setPointSizeF(8.5)
            font.setWeight(QtGui.QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(QtGui.QColor(*INK2_RGB))
            painter.drawText(
                QtCore.QRectF(left, top + 28, width, 16),
                QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter,
                self.detail,
            )

        if self.port_labels:
            self._paint_port_labels(painter, rect)

        painter.restore()


class ClikeyNode(BaseNode):
    __identifier__ = "clikey"
    NODE_NAME = "clikey"

    def __init__(self):
        super().__init__(qgraphics_item=ClikeyNodeItem)


# ---------------------------------------------------------------- 요약 문구


def summarize(node) -> str:
    p = node.params
    # 직접 적은 설명이 있으면 그것을 보여준다. 자동으로 만든 요약보다
    # "확인 버튼 누르기" 같은 말이 그래프를 읽기 쉽게 한다.
    note = str(p.get("note") or "").strip()
    if note:
        return note
    if node.type == "delay":
        return f"{p.get('seconds', 0)}초"
    if node.type == "notify":
        return str(p.get("message", ""))
    if node.type == "image_match":
        return os.path.basename(str(p.get("template", "")))
    if node.type == "rgb_match":
        color = p.get("color")
        return f"RGB{tuple(color)}" if color else ""
    if node.type in ("ask", "ai_point", "ai_act"):
        return str(p.get("prompt", ""))
    if node.type == "loop":
        limit = int(p.get("max", 0) or 0)
        return "무한 반복" if limit <= 0 else f"최대 {limit}회"
    if node.type in ("mouse_click", "mouse_move"):
        pos = p.get("pos") or {}
        x, y = pos.get("x"), pos.get("y")
        if isinstance(x, dict) or isinstance(y, dict):
            ref = (x if isinstance(x, dict) else y).get("ref")
            return f"@{ref} 좌표"
        return f"{x}, {y}"
    if node.type == "key_press" and p.get("hold"):
        return f"{p.get('key', '')} · {p['hold']}초"
    if node.type.startswith("key_"):
        return str(p.get("key", ""))
    if node.type in ("mouse_down", "mouse_up"):
        return "좌클릭" if p.get("button", "left") == "left" else "우클릭"
    return ""      # 시작·종료는 제목만으로 충분하다


# ---------------------------------------------------------------- 캔버스


def _install_port_painting() -> None:
    """포트 점을 직접 그린다.

    NodeGraphQt 는 이어진 포트를 한 가지 색으로만 칠해서, 거짓 갈래의 점까지
    흐름과 같은 색이 됐다. 게다가 기본 배색이 형광 초록이라 나머지 화면과
    따로 논다. 흰 알맹이에 가는 테두리로 바꾸고, 색은 그 포트의 갈래를
    따르게 한다.
    """
    if getattr(PortItem, "_clikey_painting", False):
        return

    def paint(self, painter, option, widget):
        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)

        size = self._width / 2.2
        center = self.boundingRect().center()
        dot = QtCore.QRectF(center.x() - size / 2, center.y() - size / 2, size, size)

        # PORT_COLORS 는 16진수 문자열, port_color() 는 RGBA 튜플을 준다.
        # 여기서는 문자열이 필요하다.
        tint = PORT_COLORS.get(self.name, T.FLOW)
        # 아직 잇지 않았어도 갈래 색을 입힌다 — 어느 쪽이 어느 갈래인지
        # 연결하기 전에 알아야 잘못 잇지 않는다.
        # 이어졌는지는 가운데를 채우는 것으로 구분한다.
        if self._hovered:
            ring, fill = T.ACCENT, T.ACCENT_BG
        else:
            ring, fill = tint, T.BG

        painter.setPen(QtGui.QPen(QtGui.QColor(*_rgb(ring)), 1.6))
        painter.setBrush(QtGui.QColor(*_rgb(fill)))
        painter.drawEllipse(dot)

        # 이어져 있으면 가운데를 채워 한눈에 구분되게
        if self.connected_pipes and not self._hovered:
            inner = size / 2.6
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(QtGui.QColor(*_rgb(tint)))
            painter.drawEllipse(QtCore.QRectF(
                center.x() - inner / 2, center.y() - inner / 2, inner, inner))

        painter.restore()

    PortItem.paint = paint
    PortItem._clikey_painting = True


def _theme_pipe_constants() -> None:
    """연결선 기본색·강조색을 시안 색으로.

    기본색은 초록이다 — 실행이 흘러가는 길이 곧 기본이고, 거기서 비껴가는
    갈래만 회색으로 물러난다.

    NodeGraphQt 는 이 값들을 Enum 상수에서 직접 읽는다. Enum 은 `.value` 대입을
    막으므로 내부 `_value_` 를 바꾼다. 기본 강조색(노랑)이 밝은 테마에서 튀어
    보여 어쩔 수 없이 쓰는 우회다.
    """
    for member, color in (
        (PipeEnum.COLOR, (*_rgb(T.FLOW), 255)),
        (PipeEnum.HIGHLIGHT_COLOR, (*_rgb(T.ACCENT), 255)),
        (PipeEnum.ACTIVE_COLOR, (*_rgb(T.ACCENT), 255)),
    ):
        try:
            member._value_ = color
        except Exception:
            pass


# 되돌아가는 연결(목표가 출발보다 위) 을 옆으로 우회시킬 때 쓰는 값.
# 기준을 넉넉히 잡으면 촘촘히 붙여둔 앞방향 연결까지 우회해버리므로,
# 목표가 출발과 같은 높이이거나 위일 때만으로 좁힌다.
BACK_MIN_DROP = 12        # 목표가 이보다 아래면 평범한 앞방향 연결
BACK_STUB = 26            # 포트에서 곧장 빠져나오는 길이
BACK_LANE_GAP = 70        # 노드 오른쪽 바깥으로 비켜나는 거리
BACK_CORNER = 10          # 모서리를 둥글리는 반지름


def _rounded_polyline(path, points, radius: float) -> None:
    """직각으로 꺾이는 선을 모서리만 둥글려 그린다."""
    path.moveTo(points[0])
    for index in range(1, len(points) - 1):
        prev, corner, nxt = points[index - 1], points[index], points[index + 1]

        def pull(a, b):
            dx, dy = b.x() - a.x(), b.y() - a.y()
            length = max((dx * dx + dy * dy) ** 0.5, 1e-6)
            step = min(radius, length / 2)
            return QtCore.QPointF(a.x() + dx / length * step,
                                  a.y() + dy / length * step)

        path.lineTo(pull(corner, prev))
        path.quadTo(corner, pull(corner, nxt))
    path.lineTo(points[-1])


def _install_back_edge_routing() -> None:
    """되돌아가는 연결을 옆으로 우회시켜 그린다.

    NodeGraphQt 의 세로 각진 라우팅은 목표가 출발보다 아래에 있다고 가정한다.
    되돌아가는 연결에서는 아래로 내려갔다 위로 올라오는 경로가 나와 그래프
    전체를 가로지른다. 그런 경우만 가로채 오른쪽 여백으로 돌린다.
    """
    if getattr(PipeItem, "_clikey_back_routing", False):
        return

    original = PipeItem.draw_path

    def center_of(port):
        spot = port.scenePos()
        rect = port.boundingRect()
        return QtCore.QPointF(spot.x() + rect.width() / 2,
                              spot.y() + rect.height() / 2)

    def draw_path(self, start_port, end_port=None, cursor_pos=None):
        out_port, in_port = self.output_port, self.input_port
        vertical = self.viewer_layout_direction() == LayoutDirectionEnum.VERTICAL.value

        # 끌고 있는 임시 선, 가로 배치, 한쪽 포트가 없는 경우는 원래대로
        if cursor_pos or not vertical or out_port is None or in_port is None:
            return original(self, start_port, end_port, cursor_pos)

        source, target = center_of(out_port), center_of(in_port)
        if target.y() > source.y() + BACK_MIN_DROP:
            return original(self, start_port, end_port, cursor_pos)

        out_node, in_node = out_port.node, in_port.node
        lane = max(out_node.scenePos().x() + out_node.boundingRect().width(),
                   in_node.scenePos().x() + in_node.boundingRect().width()) + BACK_LANE_GAP

        points = [
            source,
            QtCore.QPointF(source.x(), source.y() + BACK_STUB),
            QtCore.QPointF(lane, source.y() + BACK_STUB),
            QtCore.QPointF(lane, target.y() - BACK_STUB),
            QtCore.QPointF(target.x(), target.y() - BACK_STUB),
            target,
        ]

        path = QtGui.QPainterPath()
        _rounded_polyline(path, points, BACK_CORNER)
        self.setPath(path)
        self._draw_direction_pointer()

    PipeItem.draw_path = draw_path
    PipeItem._clikey_back_routing = True


#: 일이 이어지는 길은 모두 초록(기본색)이고, 비껴가는 갈래만 회색이다.
#: 예전에 붙여 두었던 갈래 이름을 뺀 뒤로 둘이 구분되지 않았다.
#: 여기 없는 포트(다음 · 참 · 반복 · 완료)는 기본색을 그대로 쓴다.
PORT_COLORS = {
    "false": T.INK_3,
    "못 찾음": T.INK_3,
    "못 함": T.INK_3,
}


def port_color(name: str):
    """포트 이름에 맞는 (r, g, b, a). 갈래가 하나뿐인 포트는 None."""
    hex_color = PORT_COLORS.get(name)
    return (*_rgb(hex_color), 255) if hex_color else None


def scene_is_picking(item) -> bool:
    """지금 이 캔버스가 '좌표를 가져올 노드 고르기' 중인가."""
    scene = item.scene()
    return bool(scene is not None and getattr(scene, "_clikey_picking", False))


def _quiet_pipe_hover() -> None:
    """좌표를 고르는 중에는 선이 마우스에 반응하지 않게 한다.

    NodeGraphQt 는 선에 마우스가 스치면 강조색으로 켠다. 고를 노드를 찾아
    화면을 훑는 동안 선이 계속 번쩍여서, 무엇을 눌러야 하는지 흐려진다.
    """
    if getattr(PipeItem, "_clikey_quiet_hover", False):
        return

    enter, leave = PipeItem.hoverEnterEvent, PipeItem.hoverLeaveEvent

    def hover_enter(self, event):
        if scene_is_picking(self):
            return
        return enter(self, event)

    def hover_leave(self, event):
        if scene_is_picking(self):
            return
        return leave(self, event)

    PipeItem.hoverEnterEvent = hover_enter
    PipeItem.hoverLeaveEvent = hover_leave
    PipeItem._clikey_quiet_hover = True


def _install_port_colors() -> None:
    """연결선을 출발한 포트 색으로 그린다.

    NodeGraphQt 는 모든 선을 한 색으로 그려서, 조건 노드의 두 갈래 선이
    똑같이 보였다. 어느 쪽이 참인지 보드에서 알 수 없다.
    """
    if getattr(PipeItem, "_clikey_port_colors", False):
        return

    def resolved(self):
        out = self.output_port
        tinted = port_color(out.name) if out is not None else None
        return tinted or self._color

    PipeItem.color = property(resolved, lambda self, value: setattr(self, "_color", value))

    original = PipeItem.draw_path

    def draw_path(self, start_port, end_port=None, cursor_pos=None):
        original(self, start_port, end_port, cursor_pos)
        # 고르거나 실행 중일 때의 색은 건드리지 않는다
        if not (self._active or self._highlight):
            self.set_pipe_styling(color=self.color, width=2, style=self.style)

    PipeItem.draw_path = draw_path
    PipeItem._clikey_port_colors = True


def item_at(viewer, scene_pos):
    """그 자리에 있는 (노드, 연결선). 없으면 None.

    노드가 선을 덮고 있으면 노드가 먼저다 — NodeGraphQt 가 고르는 차례와 같다.
    """
    node = pipe = None
    for item in viewer._items_near(scene_pos, None, 5, 5):
        if isinstance(item, AbstractNodeItem) and node is None:
            node = item
        elif isinstance(item, PipeItem) and pipe is None:
            pipe = item
    return node, pipe


def _install_right_drag_pan() -> None:
    """우클릭을 가운데 버튼처럼 — 눌러 끌면 화면이 따라온다.

    NodeGraphQt 의 우클릭 메뉴에는 되돌리기·선택 같은 항목이 들어 있는데 이
    앱에는 맞지 않는다. 메뉴를 없애고 그 자리를 화면 끌기로 채운다.

    메뉴를 띄우는 기본 처리가 우클릭을 누른 시점에 RMB_state 를 꺼 버리므로,
    그 처리를 통째로 막아야 끌기가 이어진다.
    """
    if getattr(NodeViewer, "_clikey_right_pan", False):
        return

    original_move = NodeViewer.mouseMoveEvent
    original_release = NodeViewer.mouseReleaseEvent

    def context_menu_event(self, event):
        event.accept()          # 메뉴 없음. RMB_state 도 건드리지 않는다.

    def mouse_move(self, event):
        if self.RMB_state and not self.ALT_state:
            before = self.mapToScene(self._previous_pos)
            now = self.mapToScene(event.pos())
            delta = before - now
            self._set_viewer_pan(delta.x(), delta.y())
            self._previous_pos = event.pos()
            self.setCursor(QtCore.Qt.ClosedHandCursor)
            return
        return original_move(self, event)

    def mouse_release(self, event):
        if event.button() == QtCore.Qt.RightButton:
            self.unsetCursor()
        return original_release(self, event)

    NodeViewer.contextMenuEvent = context_menu_event
    NodeViewer.mouseMoveEvent = mouse_move
    NodeViewer.mouseReleaseEvent = mouse_release
    NodeViewer._clikey_right_pan = True


def _hide_pipe_arrows() -> None:
    """연결선 가운데 화살표를 없앤다.

    흐름은 세로 배치와 포트 위치(위=입력, 아래=출력)로 이미 읽히고,
    노드가 늘어나면 화살표가 시끄럽다. NodeGraphQt 에 끄는 설정이 없어
    화살표를 그리는 함수를 숨기기만 하도록 바꾼다.
    """
    if getattr(PipeItem, "_clikey_no_arrow", False):
        return

    def no_arrow(self):
        self._dir_pointer.setVisible(False)

    PipeItem._draw_direction_pointer = no_arrow
    PipeItem._clikey_no_arrow = True


def _click_only_selects_pipes() -> None:
    """연결선을 누르면 고르기만 한다.

    NodeGraphQt 는 선을 누르면 가까운 쪽 절반을 판단해 그 끝을 잡아 떼고
    다시 잇게 해준다. 선을 지우거나 살펴보려고 눌렀을 때도 연결이 끊겨
    헷갈린다. 그래서 선을 눌렀을 때는 원래 처리를 건너뛴다 — 고르는 일은
    그 뒤에 이어 도는 Qt 기본 처리가 알아서 한다.

    다시 이으려면 노드의 포트에서 끌어다 놓으면 된다.
    """
    if getattr(NodeViewer, "_clikey_pipe_click_only", False):
        return

    original = NodeViewer.sceneMousePressEvent

    def pipe_at(viewer, pos):
        """그 자리에 노드·포트 없이 선만 있는가."""
        for item in viewer._items_near(pos, None, 5, 5):
            if isinstance(item, (AbstractNodeItem, PortItem)):
                return None
            if isinstance(item, PipeItem):
                return item
        return None

    def patched(self, event):
        # 선 자르기(Alt+Shift)·화면 밀기(Alt)·이어 그리는 중일 때는 건드리지 않는다
        busy = self.ALT_state or self._LIVE_PIPE.isVisible()
        if not busy and pipe_at(self, event.scenePos()) is not None:
            return
        return original(self, event)

    NodeViewer.sceneMousePressEvent = patched
    NodeViewer._clikey_pipe_click_only = True


def remap_modifiers(viewer, ctrl: bool, shift: bool, alt: bool) -> None:
    """뷰어가 보는 조합키 상태를 실제로 눌린 것에 맞춘다.

    Ctrl 은 더하기로 친다. Alt 가 함께라면 더하기 쪽은 손대지 않는다 —
    화면 밀기(Alt)와 선 자르기(Alt+Shift)가 같은 값을 읽기 때문이다.
    """
    viewer.ALT_state = alt
    if alt:
        return
    viewer.CTRL_state = False
    viewer.SHIFT_state = ctrl or shift
    if ctrl:
        # 원본이 띄운 "CTRL: Deselect Nodes" 는 이제 사실이 아니다
        viewer._cursor_text.setPlainText("")
        viewer._cursor_text.setVisible(False)


#: 선을 잡을 수 있는 두께. 선 자체는 2px 라 그대로 겨누기에는 가늘다.
PIPE_HIT_WIDTH = 16.0


def _pipe_hit_near_line() -> None:
    """선은 가까이 갔을 때만 잡힌다.

    QGraphicsPathItem 의 기본 shape() 은 그린 경로를 굵게 두른 뒤 경로 자체를
    더한다(qt_graphicsItem_shapeFromPath). 곧게 내려가는 선은 감싸는 넓이가
    없어 티가 나지 않지만, 되돌아가는 반복선은 옆으로 크게 돌아 사각형을
    이룬다. 그러면 그 안쪽이 통째로 선의 몫이 되어, 네모 안 어디에 마우스를
    올려도 반복선이 잡혔다. 두른 테두리만 남긴다.
    """
    if getattr(PipeItem, "_clikey_thin_hit", False):
        return

    def shape(self):
        stroker = QtGui.QPainterPathStroker()
        stroker.setWidth(PIPE_HIT_WIDTH)
        stroker.setCapStyle(QtCore.Qt.RoundCap)
        stroker.setJoinStyle(QtCore.Qt.RoundJoin)
        return stroker.createStroke(self.path())

    PipeItem.shape = shape
    PipeItem._clikey_thin_hit = True


def cancel_live_pipe(viewer) -> bool:
    """포트에서 끌어내던 선을 물린다. 그리던 것이 없었으면 False.

    우클릭이 하는 일과 같다 (빈 곳을 누른 것으로 친다). 이미 이어져 있던 선을
    떼어내 끌던 중이었다면 그 선은 잡은 순간 지워졌으므로, 우클릭과 마찬가지로
    끊긴 채로 남는다.
    """
    if not viewer._LIVE_PIPE.isVisible():
        return False
    viewer.end_live_connection()
    viewer._detached_port = None
    return True


def _keep_zoom_on_resize() -> None:
    """뷰 크기가 바뀌어도 확대율은 건드리지 않는다.

    NodeGraphQt 는 뷰가 커지거나 작아지면 보이던 만큼을 새 크기에 다시 맞춰
    넣는다(resizeEvent -> _set_viewer_zoom -> fitInView). 옆 패널이 드나드는
    것뿐인데 캔버스가 28% 씩 줄었다 늘었다 하고, 한 번 오갈 때마다 확대율이
    조금씩 밀려 원래대로 돌아오지 않는다. 창 크기는 볼 수 있는 넓이를 바꾸는
    것이지 그림의 크기를 바꾸는 것이 아니다.
    """
    if getattr(NodeViewer, "_clikey_keep_zoom", False):
        return

    def resize(self, event):
        w, h = self.size().width(), self.size().height()
        if 0 in (w, h):                     # 원본이 지키던 것 — 0 이면 되돌린다
            self.resize(self._last_size)
        self._last_size = self.size()
        QtWidgets.QGraphicsView.resizeEvent(self, event)

    NodeViewer.resizeEvent = resize
    NodeViewer._clikey_keep_zoom = True


def _ctrl_adds_to_selection() -> None:
    """Ctrl 을 누른 채 노드를 눌러 하나씩 더 고른다.

    NodeGraphQt 는 Maya 식이라 Shift 가 더하기, Ctrl 이 빼기다. Windows 에서
    여러 개를 고르는 손버릇은 Ctrl 이라, 눌러 봐도 골라지기는커녕 골라둔 것이
    풀려 고장으로 보인다. 뷰어에게는 Shift 라고 알려 준다.

    Shift 는 그대로 둔다 — 이미 익숙한 손을 뺏을 이유가 없다.
    """
    if getattr(NodeViewer, "_clikey_ctrl_adds", False):
        return

    def held(event, released=None):
        """(ctrl, shift, alt). `released` 는 방금 뗀 키.

        뗀 사건의 modifiers 는 플랫폼에 따라 그 키를 아직 달고 온다. 그대로
        믿으면 손을 뗀 뒤에도 계속 더하기가 된다.
        """
        mods = event.modifiers()
        ctrl = bool(mods & QtCore.Qt.ControlModifier)
        shift = bool(mods & QtCore.Qt.ShiftModifier)
        alt = bool(mods & QtCore.Qt.AltModifier)
        if released == QtCore.Qt.Key_Control:
            ctrl = False
        elif released == QtCore.Qt.Key_Shift:
            shift = False
        elif released == QtCore.Qt.Key_Alt:
            alt = False
        return ctrl, shift, alt

    original_press = NodeViewer.mousePressEvent
    original_key_press = NodeViewer.keyPressEvent
    original_key_release = NodeViewer.keyReleaseEvent

    def mouse_press(self, event):
        # 상태 값은 키 이벤트로만 갱신된다. 캔버스가 초점을 잡기 전에 Ctrl 을
        # 눌렀으면 그 값이 비어 있고, Alt+Tab 처럼 누른 채 창을 떠나면 뗀 것을
        # 못 듣고 눌린 채로 남는다. 누른 사건이 들고 온 것이 진실이다.
        remap_modifiers(self, *held(event))
        return original_press(self, event)

    def key_press(self, event):
        original_key_press(self, event)
        remap_modifiers(self, *held(event))

    def key_release(self, event):
        original_key_release(self, event)
        remap_modifiers(self, *held(event, released=event.key()))

    original_focus_out = NodeViewer.focusOutEvent

    def focus_out(self, event):
        # 누른 채 창을 떠나면 뗀 것을 듣지 못한다. Alt 가 눌린 채로 남으면
        # 왼쪽 끌기가 화면 밀기가 되어 노드를 고를 수 없다 — 아무 키나 누르면
        # 풀려서, 왜 나았는지도 알기 어렵다. 떠날 때 잊는다.
        self.clear_key_state()
        return original_focus_out(self, event)

    NodeViewer.mousePressEvent = mouse_press
    NodeViewer.keyPressEvent = key_press
    NodeViewer.keyReleaseEvent = key_release
    NodeViewer.focusOutEvent = focus_out
    NodeViewer._clikey_ctrl_adds = True


UNDO_KEYS = {"Ctrl+Z", "Ctrl+Y", "Ctrl+Shift+Z", "Alt+Backspace",
             "Alt+Shift+Backspace"}


def _drop_builtin_undo_shortcuts(viewer) -> None:
    """NodeGraphQt 가 뷰어에 달아둔 Undo/Redo 액션의 단축키를 뗀다.

    그대로 두면 편집기 쪽 되돌리기와 같은 키를 다투게 되고, Qt 는 이런 경우
    '모호함'으로 보고 **양쪽 다 실행하지 않는다**. 게다가 NodeGraphQt 의
    undo 스택에는 선택 변경까지 쌓여서 우리 모델과 어긋난다.
    """
    from PySide6.QtGui import QAction, QKeySequence

    for action in viewer.findChildren(QAction):
        if {s.toString() for s in action.shortcuts()} & UNDO_KEYS:
            action.setShortcuts([QKeySequence()])
            action.setEnabled(False)


def make_graph_widget() -> NodeGraph:
    _theme_pipe_constants()
    _install_port_painting()
    _install_right_drag_pan()
    _hide_pipe_arrows()
    _install_back_edge_routing()
    _install_port_colors()
    _quiet_pipe_hover()
    _click_only_selects_pipes()
    _ctrl_adds_to_selection()
    _keep_zoom_on_resize()
    _pipe_hit_near_line()

    ng = NodeGraph(layout_direction=LayoutDirectionEnum.VERTICAL.value)

    # Clikey 그래프는 되돌아가는 반복(재시도, 반복 노드)이 핵심이라 순환을 허용해야
    # 한다. NodeGraphQt 는 기본이 비순환이고, 걸리면 연결을 조용히 거부한다.
    ng.set_acyclic(False)

    ng.set_pipe_style(PipeLayoutEnum.ANGLE.value)
    ng.set_grid_mode(ViewerEnum.GRID_DISPLAY_DOTS.value)
    ng.set_background_color(*_rgb(T.CANVAS))
    ng.set_grid_color(*_rgb("#D3D6DD"))
    ng.register_node(ClikeyNode)

    # 뷰어는 QGraphicsView — 기본 테두리를 지운다
    viewer = ng.viewer()
    viewer.setFrameShape(QtWidgets.QFrame.NoFrame)
    viewer.setFrameShadow(QtWidgets.QFrame.Plain)
    viewer.setLineWidth(0)
    _drop_builtin_undo_shortcuts(viewer)
    return ng


def populate(model: Graph, ng: NodeGraph) -> Dict[str, object]:
    """모델을 캔버스에 그리고 {모델 노드 id: 화면 노드} 를 돌려준다."""
    made = {}

    for node_id, node in model.nodes.items():
        ui = ng.create_node(
            "clikey.ClikeyNode",
            name=node_id,                       # NodeGraphQt 는 이름 중복을 못 견딘다
            pos=model.layout.get(node_id, [0, 0]),
            push_undo=False,
        )
        dress_node(ui, node)
        made[node_id] = ui

    for edge in model.edges:
        src, dst = made.get(edge.src), made.get(edge.dst)
        if not src or not dst:
            continue
        try:
            src.get_output(edge.port).connect_to(dst.get_input("in"), push_undo=False)
        except Exception:
            pass

    return made


def read_edges(made: Dict[str, object]) -> list:
    """캔버스에 그려진 연결을 모델 엣지로 되읽는다.

    사용자가 포트를 끌어 연결하거나 끊을 수 있으므로, 모델의 엣지는 저장 직전에
    캔버스에서 다시 만든다.
    """
    from core.graph.model import Edge

    by_ui_name = {ui.name(): node_id for node_id, ui in made.items()}
    edges = []

    for node_id, ui in made.items():
        for port_name, port in ui.outputs().items():
            for target in port.connected_ports():
                target_id = by_ui_name.get(target.node().name())
                if target_id:
                    edges.append(Edge(src=node_id, dst=target_id, port=port_name))

    edges.sort(key=lambda e: (e.src, e.port, e.dst))
    return edges


def dress_node(ui, model_node) -> None:
    """카드 모습과 포트를 갖춘다.

    새로 놓을 때와 파일에서 불러올 때가 똑같아야 한다. 두 곳에 나눠 적었더니
    한쪽에만 multi_output=False 가 들어가, 팔레트로 놓은 노드만 출력 하나에서
    선이 둘 나가는 일이 있었다.
    """
    refresh_card(ui, model_node)

    ui.add_input("in", multi_input=True, display_name=False)
    # 선택지가 포트가 되는 노드는 이름을 적어야 한다. true/false 둘은 위아래
    # 자리로 구별되지만, 선택지가 넷이면 이름 없이는 어느 것이 몇 번인지
    # 알 수 없다.
    named = model_node.type in CHOICE_TYPES
    # 선택지는 편집 중에 바뀐다. 바뀌면 포트를 다시 만들어야 하므로 지울 수
    # 있게 열어 둔다.
    ui.set_port_deletion_allowed(named)
    for port in model_node.ports:
        # 출력 하나에서 갈 수 있는 다음 노드는 하나뿐이다. 여럿을 허용하면
        # 화면에는 선이 둘 그려지는데 실행은 하나만 따라가 조용히 어긋난다.
        ui.add_output(port, display_name=False, multi_output=False)
    if named:
        ui.view.set_port_labels(model_node.ports)

    skin = SKIN[CATEGORY.get(model_node.type, "wait")]
    ui.view.border_color = (*skin["border"], 255)
    ui.view.accent = skin["accent"]


def add_node(model_node, ng: NodeGraph, pos) -> object:
    """모델 노드 하나를 캔버스에 올린다."""
    ui = ng.create_node(
        "clikey.ClikeyNode",
        name=model_node.id,
        pos=[round(pos[0]), round(pos[1])],
        push_undo=False,
    )
    dress_node(ui, model_node)
    return ui


def rebuild_ports(ui, model_node) -> list:
    """선택지가 바뀐 노드의 출력 포트를 다시 만든다.

    이름이 그대로 남은 선택지는 연결도 그대로 잇는다. 사라진 선택지에 걸려
    있던 연결은 갈 곳이 없어져 끊긴다 — 돌려줄 목록에 그 이름을 담아 부르는
    쪽이 사용자에게 알릴 수 있게 한다.
    """
    wanted = list(model_node.ports)
    current = list(ui.outputs().keys())
    if wanted == current:
        return []

    # 어디로 이어져 있었는지 먼저 적어둔다. 포트를 지우면 함께 사라진다.
    linked = {}
    for name, port in ui.outputs().items():
        targets = port.connected_ports()
        if targets:
            linked[name] = targets[0]

    # 이어진 채로 지우면 선만 화면에 남는다. 남은 선은 출발 포트를 잃어
    # 그릴 때마다 예외를 내고, 캔버스가 통째로 멈춘다.
    for name in current:
        port = ui.get_output(name)
        if port is not None:
            port.clear_connections(push_undo=False, emit_signal=False)
        ui.delete_output(name)
    for name in wanted:
        ui.add_output(name, display_name=False, multi_output=False)
    ui.view.set_port_labels(wanted)

    for name, target in linked.items():
        if name in wanted:
            ui.get_output(name).connect_to(target, push_undo=False,
                                           emit_signal=False)

    return [name for name in linked if name not in wanted]


def refresh_card(ui, model_node) -> None:
    """파라미터가 바뀌었을 때 카드의 문구와 미리보기를 갱신."""
    ui.view.title = model_node.name or LABEL.get(model_node.type, model_node.type)
    ui.view.set_detail(summarize(model_node))
    ui.view.set_preview(preview_for(model_node))


def read_sizes(made: Dict[str, object]) -> Dict[str, tuple]:
    """카드의 실제 크기. 이미지 검색 노드는 미리보기만큼 키가 크다."""
    sizes = {}
    for node_id, ui in made.items():
        try:
            rect = ui.view.boundingRect()
            sizes[node_id] = (float(rect.width()), float(rect.height()))
        except Exception:
            pass
    return sizes


def set_positions(made: Dict[str, object], placed: Dict[str, tuple]) -> bool:
    """계산한 자리로 카드를 옮긴다. 하나라도 움직였으면 True."""
    global _snapping
    moved = False
    _snapping = False                 # 계산한 좌표가 이웃에 끌려가지 않게
    try:
        for node_id, (x, y) in placed.items():
            ui = made.get(node_id)
            if ui is None:
                continue
            now = ui.pos()
            if round(now[0]) != x or round(now[1]) != y:
                moved = True
            ui.set_pos(float(x), float(y))
    finally:
        _snapping = True
    return moved


def read_layout(made: Dict[str, object]) -> Dict[str, list]:
    """화면에서 옮긴 노드 위치를 모델 좌표로 되읽는다."""
    layout = {}
    for node_id, ui in made.items():
        try:
            x, y = ui.pos()
            layout[node_id] = [round(x), round(y)]
        except Exception:
            pass
    return layout
