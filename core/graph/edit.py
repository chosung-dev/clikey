# core/graph/edit.py
"""그래프를 편집 명령 목록으로 고친다. MCP 서버가 쓴다.

명령은 모두 복사본에 적용한다. 하나라도 틀리면 원본은 그대로 두고 몇 번째
명령이 왜 틀렸는지 알린다 — 반쯤 고친 매크로가 남지 않게.

    {"op": "add_node", "type": "delay", "id": "wait1",
     "params": {"seconds": 1}, "after": {"node": "n3", "port": "next"}}
    {"op": "update_node", "id": "n3", "params": {"pos": {"x": 10, "y": 20}},
     "unset": ["note"], "name": "확인 누르기"}
    {"op": "remove_node", "id": "n4"}
    {"op": "connect", "from": "n3", "port": "true", "to": "n5"}
    {"op": "disconnect", "from": "n3", "port": "false"}
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from core.graph.model import NODE_PORTS, Graph, new_id
from core.graph.schema import COMMON_DOCS, FIXED_TYPES, LABEL, NODE_DEFAULTS, PARAM_DOCS

#: 새 노드가 앞 노드 아래 얼마나 떨어져 앉는지 (편집기 좌표)
STEP_Y = 120

_ID = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")


class EditError(ValueError):
    """명령 하나가 틀렸다. index 는 0 부터 센 명령 번호."""

    def __init__(self, index: int, message: str):
        super().__init__(f"{index + 1}번째 명령: {message}")
        self.index = index


@dataclass
class EditResult:
    graph: Graph
    changes: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    added: List[str] = field(default_factory=list)


def apply(graph: Graph, ops: List[Dict[str, Any]]) -> EditResult:
    """명령들을 복사본에 차례로 적용한다. 틀리면 EditError."""
    if not isinstance(ops, list) or not ops:
        raise EditError(0, "명령 목록이 비어 있습니다.")

    work = Graph.from_dict(copy.deepcopy(graph.to_dict()))
    result = EditResult(graph=work)
    for index, op in enumerate(ops):
        if not isinstance(op, dict):
            raise EditError(index, "명령은 {\"op\": ...} 모양이어야 합니다.")
        kind = op.get("op")
        handler = _HANDLERS.get(kind)
        if handler is None:
            raise EditError(index, f"모르는 명령 '{kind}'. 가능: "
                                   + ", ".join(_HANDLERS))
        try:
            handler(work, op, result)
        except EditError:
            raise
        except (ValueError, TypeError, KeyError) as exc:
            raise EditError(index, str(exc)) from None

    work.reindex()
    _place_new(work, result.added)
    return result


# ---------------------------------------------------------------- 명령들


def _add_node(graph: Graph, op: Dict[str, Any], result: EditResult) -> None:
    node_type = op.get("type")
    if node_type not in NODE_PORTS:
        raise ValueError(f"모르는 노드 종류 '{node_type}'. 가능: "
                         + ", ".join(NODE_PORTS))
    if node_type in FIXED_TYPES and any(n.type == node_type for n in graph.nodes.values()):
        raise ValueError(f"{LABEL[node_type]} 노드는 하나만 둘 수 있습니다.")

    node_id = op.get("id")
    if node_id is None:
        node_id = new_id()
        while node_id in graph.nodes:
            node_id = new_id()
    else:
        node_id = str(node_id)
        if not _ID.match(node_id):
            raise ValueError(f"노드 id '{node_id}' 는 영문·숫자·_·- 로 40자 안이어야 합니다.")
        if node_id in graph.nodes:
            raise ValueError(f"노드 id '{node_id}' 가 이미 있습니다.")

    params = copy.deepcopy(NODE_DEFAULTS.get(node_type, {}))
    params.update(_params(op.get("params"), node_type, result))
    node = graph.add_node(node_type, params, name=str(op.get("name") or ""),
                          node_id=node_id)
    result.added.append(node.id)
    result.changes.append(f"추가: {_label(node)}")

    after = op.get("after")
    if after is not None:
        _insert_after(graph, node.id, after, result)


def _insert_after(graph: Graph, node_id: str, after: Any, result: EditResult) -> None:
    """앞 노드의 출력과 그 뒤 노드 사이에 끼워 넣는다."""
    if isinstance(after, str):
        after = {"node": after}
    if not isinstance(after, dict):
        raise ValueError('after 는 {"node": id, "port": 출력} 모양이어야 합니다.')
    src = _existing(graph, after.get("node"))
    port = str(after.get("port") or _first_port(graph, src))
    _check_port(graph, src, port)

    old = graph.next_id(src, port)
    graph.connect(src, node_id, port)
    new_ports = graph.nodes[node_id].ports
    if old is not None and old != node_id and new_ports:
        graph.connect(node_id, old, new_ports[0])
        result.changes.append(
            f"끼워 넣음: {src}({port}) → {node_id} → {old}")
    else:
        result.changes.append(f"연결: {src}({port}) → {node_id}")


def _update_node(graph: Graph, op: Dict[str, Any], result: EditResult) -> None:
    node = graph.nodes[_existing(graph, op.get("id"))]
    touched = []
    if "params" in op:
        updates = _params(op.get("params"), node.type, result)
        node.params.update(updates)
        touched.extend(updates)
    for key in op.get("unset") or ():
        node.params.pop(str(key), None)
        touched.append(f"-{key}")
    if "name" in op:
        node.name = str(op.get("name") or "")
        touched.append("name")
    if not touched:
        raise ValueError("바꿀 것이 없습니다. params · unset · name 가운데 하나를 주세요.")
    result.changes.append(f"수정: {_label(node)} [{', '.join(touched)}]")


def _remove_node(graph: Graph, op: Dict[str, Any], result: EditResult) -> None:
    node_id = _existing(graph, op.get("id"))
    node = graph.nodes[node_id]
    if node.type in FIXED_TYPES:
        raise ValueError(f"{LABEL[node.type]} 노드는 지울 수 없습니다.")

    incoming = [e for e in graph.edges if e.dst == node_id and e.src != node_id]
    outgoing = [e for e in graph.edges if e.src == node_id and e.dst != node_id]
    label = _label(node)
    graph.remove_node(node_id)

    # 출력이 하나뿐이면 앞뒤를 이어 흐름이 끊기지 않게 한다. 갈래가 여럿이면
    # 어느 쪽으로 이을지 알 수 없으므로 끊어 두고 알린다.
    heal = op.get("heal", True) is not False
    if heal and len(outgoing) == 1 and incoming:
        target = outgoing[0].dst
        for edge in incoming:
            graph.connect(edge.src, target, edge.port)
        result.changes.append(f"삭제: {label} (앞뒤를 이음 → {target})")
    else:
        result.changes.append(f"삭제: {label}")
        if incoming:
            result.warnings.append(
                f"{node_id} 로 들어오던 연결 {len(incoming)}개가 끊겼습니다: "
                + ", ".join(f"{e.src}({e.port})" for e in incoming))


def _connect(graph: Graph, op: Dict[str, Any], result: EditResult) -> None:
    src = _existing(graph, op.get("from"))
    dst = _existing(graph, op.get("to"))
    port = str(op.get("port") or _first_port(graph, src))
    _check_port(graph, src, port)
    before = graph.next_id(src, port)
    graph.connect(src, dst, port)
    note = f" (전에는 {before})" if before and before != dst else ""
    result.changes.append(f"연결: {src}({port}) → {dst}{note}")


def _disconnect(graph: Graph, op: Dict[str, Any], result: EditResult) -> None:
    src = _existing(graph, op.get("from"))
    port = str(op.get("port") or _first_port(graph, src))
    before = [e for e in graph.edges if e.src == src and e.port == port]
    if not before:
        raise ValueError(f"{src} 의 '{port}' 출력은 이어져 있지 않습니다.")
    graph.edges = [e for e in graph.edges if not (e.src == src and e.port == port)]
    graph.reindex()
    result.changes.append(f"끊음: {src}({port}) → {before[0].dst}")


_HANDLERS = {
    "add_node": _add_node,
    "update_node": _update_node,
    "remove_node": _remove_node,
    "connect": _connect,
    "disconnect": _disconnect,
}


# ---------------------------------------------------------------- 도우미


def _existing(graph: Graph, node_id: Any) -> str:
    if not node_id or str(node_id) not in graph.nodes:
        raise ValueError(f"노드 '{node_id}' 가 없습니다.")
    return str(node_id)


def _first_port(graph: Graph, node_id: str) -> str:
    ports = graph.nodes[node_id].ports
    if not ports:
        raise ValueError(f"{node_id} 는 출력이 없는 노드입니다.")
    return ports[0]


def _check_port(graph: Graph, node_id: str, port: str) -> None:
    ports = graph.nodes[node_id].ports
    if port not in ports:
        label = ", ".join(ports) if ports else "없음"
        raise ValueError(f"{node_id} 에 '{port}' 출력이 없습니다. (가능: {label})")


def _params(raw: Any, node_type: str, result: EditResult) -> Dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("params 는 {이름: 값} 모양이어야 합니다.")
    known = set(NODE_DEFAULTS.get(node_type, {})) | set(PARAM_DOCS.get(node_type, {})) \
        | set(COMMON_DOCS)
    for key in raw:
        if key in ("type", "name"):
            raise ValueError(f"'{key}' 는 params 가 아니라 명령에 바로 적습니다.")
        if key not in known:
            result.warnings.append(
                f"{LABEL.get(node_type, node_type)} 노드는 '{key}' 설정을 쓰지 않습니다.")
    return copy.deepcopy(raw)


def _label(node) -> str:
    kind = LABEL.get(node.type, node.type)
    return f"{node.name or kind}({node.id})"


def _place_new(graph: Graph, added: List[str]) -> None:
    """새 노드에 편집기 자리를 준다. 앞 노드 바로 아래, 없으면 맨 아래."""
    for node_id in added:
        if node_id not in graph.nodes or node_id in graph.layout:
            continue
        before: Optional[Tuple[int, int]] = None
        for edge in graph.edges:
            if edge.dst == node_id and edge.src in graph.layout:
                x, y = graph.layout[edge.src][:2]
                before = (int(x), int(y) + STEP_Y)
                break
        if before is None:
            spots = [p for n, p in graph.layout.items() if n != node_id]
            if spots:
                before = (int(min(p[0] for p in spots)),
                          int(max(p[1] for p in spots)) + STEP_Y)
            else:
                before = (0, 0)
        graph.layout[node_id] = [before[0], before[1]]


def describe(graph: Graph) -> Dict[str, Any]:
    """MCP 로 내보낼 그래프 모양. 포트와 연결을 노드마다 함께 보인다."""
    outs: Dict[str, Dict[str, str]] = {}
    for edge in graph.edges:
        outs.setdefault(edge.src, {}).setdefault(edge.port, edge.dst)

    nodes = []
    for node_id, node in graph.nodes.items():
        row: Dict[str, Any] = {"id": node_id, "type": node.type,
                               "label": LABEL.get(node.type, node.type)}
        if node.name:
            row["name"] = node.name
        row["params"] = node.params
        row["ports"] = list(node.ports)
        row["next"] = outs.get(node_id, {})
        nodes.append(row)
    return {
        "entry": graph.entry,
        "enabled": graph.enabled,
        "nodes": nodes,
        "problems": graph.validate(),
        "unreachable": graph.unreachable_ids(),
    }


def node_reference() -> Dict[str, Any]:
    """노드 종류마다 출력 포트와 설정 설명."""
    return {
        node_type: {
            "label": LABEL.get(node_type, node_type),
            "ports": list(ports) if node_type != "ask" else ["(choices 의 값마다 하나)"],
            "params": PARAM_DOCS.get(node_type, {}),
            "defaults": NODE_DEFAULTS.get(node_type, {}),
        }
        for node_type, ports in NODE_PORTS.items()
    }


__all__ = ["EditError", "EditResult", "apply", "describe", "node_reference"]
