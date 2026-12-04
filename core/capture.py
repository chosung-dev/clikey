# core/capture.py
"""Claude 에게 보낼 화면 그림을 만든다.

그림은 오가는 길에 줄어들면 글씨가 뭉개지고 짚는 자리가 흔들린다. 그래서
줄어들지 않는 크기(model.VISION_*)에 맞춰 여기서 먼저 줄이고, 얼마나 줄였는지
함께 알린다. 그림 위에는 화면 좌표 눈금을 그려, 그림 속 자리를 화면 픽셀로
곧바로 읽을 수 있게 한다.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Optional, Sequence, Tuple

import numpy as np

from core.graph.model import VISION_MAX_EDGE, VISION_MAX_TOKENS, vision_tokens

#: 눈금 간격 후보 (화면 픽셀)
_STEPS = (25, 50, 100, 200, 250, 500, 1000)


def fit_scale(width: int, height: int) -> float:
    """그림이 줄어들지 않고 전달되도록 곱할 비율. 1 이면 그대로."""
    if width <= 0 or height <= 0:
        return 1.0
    scale = min(1.0, VISION_MAX_EDGE / max(width, height))
    # 칸 수는 넓이에 비례하므로 제곱근으로 한 번에 맞추고, 올림 때문에
    # 넘치는 만큼은 조금씩 더 줄인다
    while vision_tokens(math.floor(width * scale), math.floor(height * scale)) > VISION_MAX_TOKENS:
        cells = vision_tokens(math.floor(width * scale), math.floor(height * scale))
        scale *= min(0.995, math.sqrt(VISION_MAX_TOKENS / cells))
    return scale


def grid_step(width: int) -> int:
    """화면 너비에 맞는 눈금 간격. 선이 10개 안팎이 되게."""
    for step in _STEPS:
        if width / step <= 14:
            return step
    return _STEPS[-1]


def normalize_region(region: Any) -> Optional[Tuple[int, int, int, int]]:
    """[x1, y1, x2, y2] 를 검사해 튜플로. 없으면 None, 틀리면 ValueError."""
    if region is None:
        return None
    if not (isinstance(region, (list, tuple)) and len(region) == 4):
        raise ValueError("region 은 [x1, y1, x2, y2] 여야 합니다.")
    x1, y1, x2, y2 = (int(round(float(v))) for v in region)
    if x2 <= x1 or y2 <= y1:
        raise ValueError("region 은 x2 > x1, y2 > y1 이어야 합니다.")
    return x1, y1, x2, y2


def render(bgr: np.ndarray, origin: Tuple[int, int], grid: bool = True) -> Tuple[bytes, Dict[str, Any]]:
    """화면 조각을 보낼 PNG 와 좌표 설명으로."""
    import cv2

    height, width = bgr.shape[:2]
    scale = fit_scale(width, height)
    image = bgr
    if scale < 1.0:
        size = (max(1, math.floor(width * scale)), max(1, math.floor(height * scale)))
        image = cv2.resize(bgr, size, interpolation=cv2.INTER_AREA)
    else:
        image = bgr.copy()

    step = 0
    if grid:
        step = grid_step(width)
        _draw_grid(image, origin, scale, step)

    ok, buffer = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("그림을 PNG 로 만들지 못했습니다.")

    meta: Dict[str, Any] = {
        "region": [origin[0], origin[1], origin[0] + width, origin[1] + height],
        "image_size": [image.shape[1], image.shape[0]],
        "scale": round(scale, 4),
        "to_screen": "화면 x = %d + 그림 x / %.4f, 화면 y = %d + 그림 y / %.4f"
                     % (origin[0], scale, origin[1], scale),
    }
    if step:
        meta["grid"] = f"눈금은 화면 좌표 {step}px 마다. 숫자가 곧 화면 픽셀이다."
    return buffer.tobytes(), meta


def _draw_grid(image: np.ndarray, origin: Tuple[int, int], scale: float, step: int) -> None:
    import cv2

    h, w = image.shape[:2]
    overlay = image.copy()
    color = (255, 0, 255)       # 화면에 잘 없는 자홍색
    ox, oy = origin

    first_x = math.ceil(ox / step) * step
    first_y = math.ceil(oy / step) * step
    xs = range(first_x, ox + int(w / scale) + 1, step)
    ys = range(first_y, oy + int(h / scale) + 1, step)

    for sx in xs:
        px = int(round((sx - ox) * scale))
        cv2.line(overlay, (px, 0), (px, h - 1), color, 1)
    for sy in ys:
        py = int(round((sy - oy) * scale))
        cv2.line(overlay, (0, py), (w - 1, py), color, 1)
    cv2.addWeighted(overlay, 0.35, image, 0.65, 0, dst=image)

    font = cv2.FONT_HERSHEY_SIMPLEX
    for sx in xs:
        px = int(round((sx - ox) * scale))
        _label(image, str(sx), (px + 2, 12), font)
    for sy in ys:
        py = int(round((sy - oy) * scale))
        if py > 16:
            _label(image, str(sy), (2, py - 3), font)


def _label(image, text: str, at: Sequence[int], font) -> None:
    import cv2

    cv2.putText(image, text, tuple(at), font, 0.38, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(image, text, tuple(at), font, 0.38, (255, 255, 255), 1, cv2.LINE_AA)


def grab(region: Optional[Tuple[int, int, int, int]] = None):
    """화면을 찍는다. (BGR 배열, 왼쪽 위 화면 좌표)."""
    from core.image_matcher import ImageMatcher

    left, top, width, height = ImageMatcher.virtual_screen()
    if region is None:
        box = (left, top, left + width, top + height)
    else:
        # 화면 밖은 잘라낸다. 그대로 두면 BitBlt 가 검은 칸을 채워 넣는다.
        box = (max(left, region[0]), max(top, region[1]),
               min(left + width, region[2]), min(top + height, region[3]))
        if box[2] <= box[0] or box[3] <= box[1]:
            raise ValueError("region 이 화면 밖입니다. 화면: "
                             f"[{left}, {top}, {left + width}, {top + height}]")
    return ImageMatcher._take_screenshot(box), (box[0], box[1])


def virtual_screen() -> list:
    from core.image_matcher import ImageMatcher

    left, top, width, height = ImageMatcher.virtual_screen()
    return [left, top, left + width, top + height]


def snapshot(region: Any = None, grid: bool = True) -> Tuple[bytes, Dict[str, Any]]:
    """찍어서 보낼 모양으로. region 은 [x1, y1, x2, y2] 또는 None."""
    bgr, origin = grab(normalize_region(region))
    png, meta = render(bgr, origin, grid=grid)
    meta["screen"] = virtual_screen()
    try:
        import autoit

        meta["cursor"] = list(autoit.mouse_get_pos())
    except Exception:
        pass
    return png, meta
