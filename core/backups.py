# core/backups.py
"""MCP 로 고치기 전의 매크로를 남겨 두었다가 되돌린다.

`~/.clikey/backups/<경로 지문>/` 아래에 고치기 전 내용과, 고친 뒤 내용의
지문을 함께 적어 둔다. 되돌릴 때 지금 파일이 그 지문과 다르면 — 그 사이
사용자가 편집기에서 손봤다면 — 덮어쓰지 않고 멈춘다. 사람이 한 일을 말없이
지우지 않기 위해서다.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import List, Optional

#: 매크로 하나마다 남기는 개수
KEEP = 30


class UndoError(RuntimeError):
    pass


def _root() -> Path:
    return Path(os.path.expanduser("~")) / ".clikey" / "backups"


def _folder(path: Path) -> Path:
    key = hashlib.sha1(str(Path(path).resolve()).lower().encode("utf-8")).hexdigest()[:16]
    return _root() / key


def digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _entries(path: Path) -> List[Path]:
    folder = _folder(path)
    try:
        return sorted(folder.glob("*.json"))
    except OSError:
        return []


def save(path: Path, before: str, after: str, summary: str = "") -> None:
    """고치기 전 내용(before)과 고친 뒤 지문을 남긴다."""
    folder = _folder(path)
    folder.mkdir(parents=True, exist_ok=True)
    record = {
        "path": str(Path(path).resolve()),
        "saved_at": time.time(),
        "before": before,
        "after_digest": digest(after),
        "summary": summary,
    }
    name = f"{time.time_ns():020d}.json"
    (folder / name).write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")

    for old in _entries(path)[:-KEEP]:
        try:
            old.unlink()
        except OSError:
            pass


def count(path: Path) -> int:
    return len(_entries(path))


def latest_summary(path: Path) -> Optional[str]:
    entries = _entries(path)
    if not entries:
        return None
    try:
        return json.loads(entries[-1].read_text(encoding="utf-8")).get("summary", "")
    except (OSError, ValueError):
        return ""


def undo(path: Path, force: bool = False) -> str:
    """가장 최근 고치기를 되돌린다. 되돌린 고치기의 요약을 돌려준다."""
    path = Path(path)
    entries = _entries(path)
    if not entries:
        raise UndoError("되돌릴 고치기가 없습니다.")
    record_path = entries[-1]
    record = json.loads(record_path.read_text(encoding="utf-8"))

    try:
        current = path.read_text(encoding="utf-8")
    except OSError:
        current = None
    if not force and current is not None and digest(current) != record.get("after_digest"):
        raise UndoError(
            "마지막 고치기 뒤에 매크로가 바뀌었습니다(편집기에서 저장했을 수 있음). "
            "되돌리면 그 변경이 사라집니다. 그래도 되돌리려면 force 를 true 로 주세요.")

    path.write_text(record["before"], encoding="utf-8")
    record_path.unlink()
    return record.get("summary", "")
