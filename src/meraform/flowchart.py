"""Render a Graph as a Mermaid flowchart: nested subgraphs for boundaries, colored by plan action.

The flowchart layout (dagre) handles nesting and many edges far better than architecture-beta:
clusters never overlap and edges route around boxes. It has no cloud icons, so the resource
type is shown as a second line and plan actions as colors (the [+]/[~]/... markers stay too).
"""

from __future__ import annotations

import re

from .graph import Edge, Graph, Node
from .mermaid import COMPAT_EDGE_PREFIX, KIND_ORDER, RenderOptions, _Ids, _label

# fill, stroke, text color, dashed
ACTION_STYLE = {
    "create": ("#e6f4ea", "#1e8e3e", "#0d3d1b", False),
    "update": ("#fef7e0", "#e37400", "#4a2c00", False),
    "delete": ("#fce8e6", "#d93025", "#5c0f0a", False),
    "replace": ("#f3e8fd", "#8430ce", "#35134f", False),
    "external": ("#f1f3f4", "#80868b", "#3c4043", True),
    "noop": ("#ffffff", "#5f6368", "#202124", False),
}
SCOPE_FILL = {"mg": "#f8f9fa", "bucket": "#f8f9fa", "sub": "#eef3fd", "rg": "#f7faff", "res": "#ffffff"}


def _text(s: str) -> str:
    """Escape a label for a quoted mermaid string."""
    s = re.sub(r"[\r\n\t]+", " ", str(s)).strip() or "?"
    return s.replace("&", "#amp;").replace('"', "#quot;").replace("<", "#lt;").replace(">", "#gt;")


def render_flowchart(graph: Graph, o: RenderOptions | None = None) -> str:
    o = o or RenderOptions()
    ids = _Ids()
    alive = {id(n) for n in graph.nodes}

    def parent(n: Node) -> Node | None:
        return n.parent if n.parent is not None and id(n.parent) in alive else None

    children: dict[int, list[Node]] = {}
    for n in graph.nodes:
        p = parent(n)
        children.setdefault(id(p) if p else 0, []).append(n)

    def sort_key(n: Node) -> tuple:
        return (KIND_ORDER.get(n.kind, 9), n.name.lower(), n.key)

    def is_ancestor(a: Node, b: Node) -> bool:
        p = parent(b)
        while p is not None:
            if p is a:
                return True
            p = parent(p)
        return False

    # a group that is linked to one of its own descendants can't be an edge end in dagre:
    # give it a stand-in node inside instead
    needs_self: set[int] = set()
    for e in graph.edges:
        for me, other in ((e.src, e.dst), (e.dst, e.src)):
            if children.get(id(me)) and is_ancestor(me, other):
                needs_self.add(id(me))

    lines = [f"flowchart {'LR' if o.direction == 'LR' else 'TB'}"]
    styles: list[str] = []
    classes: dict[str, list[str]] = {}

    def label(n: Node) -> str:
        text = _label(n, o)
        if o.compat:
            text = re.sub(r"[^A-Za-z0-9_ .()+-]+", " ", text)
        return _text(text)

    def emit(n: Node, depth: int) -> None:
        nid = ids(n)
        ind = "    " * depth
        kids = sorted(children.get(id(n), []), key=sort_key)
        action = n.action if n.action in ACTION_STYLE else "noop"
        fill, stroke, color, dashed = ACTION_STYLE[action]
        if kids:
            lines.append(f'{ind}subgraph {nid}["{label(n)}"]')
            if id(n) in needs_self:
                lines.append(f'{ind}    {nid}_self(["{label(n)}"])')
                classes.setdefault(action, []).append(f"{nid}_self")
            for k in kids:
                emit(k, depth + 1)
            lines.append(f"{ind}end")
            sfill = SCOPE_FILL.get(n.kind, "#ffffff") if action in ("noop", "external") else fill
            dash = ",stroke-dasharray:5 3" if dashed or n.kind == "bucket" else ""
            width = "2px" if n.kind == "res" else "1px"
            styles.append(f"style {nid} fill:{sfill},stroke:{stroke},stroke-width:{width},color:{color}{dash}")
        else:
            lines.append(f'{ind}{nid}["{label(n)}"]')
            classes.setdefault(action, []).append(nid)

    for n in sorted(children.get(0, []), key=sort_key):
        emit(n, 1)
    if not graph.nodes:
        lines.append('    empty["No Azure resources in this plan"]')

    def end(n: Node) -> str:
        return ids(n) + ("_self" if id(n) in needs_self else "")

    edge_lines = []
    for e in graph.edges:
        a, b = end(e.src), end(e.dst)
        if a == b:
            continue
        arrow = "<-->" if e.both else "-->"
        if e.dst.action == "external" or e.src.action == "external":
            arrow = "<-.->" if e.both else "-.->"
        text = _edge_label(e, o)
        edge_lines.append(f'    {a} {arrow}|"{text}"| {b}' if text else f"    {a} {arrow} {b}")
    if edge_lines:
        lines.append("")
        lines.extend(sorted(edge_lines))

    lines.append("")
    for action, (fill, stroke, color, dashed) in ACTION_STYLE.items():
        dash = ",stroke-dasharray:5 3" if dashed else ""
        lines.append(f"    classDef {action} fill:{fill},stroke:{stroke},color:{color}{dash}")
    for action, nids in classes.items():
        lines.append(f"    class {','.join(nids)} {action}")
    lines.extend("    " + s for s in styles)
    return "\n".join(lines) + "\n"


def _edge_label(e: Edge, o: RenderOptions) -> str:
    if not (o.edge_labels and e.labels):
        return ""
    out = []
    for x in e.labels:
        m = re.match(r"^(\+|-|~|-/\+) ", x)
        if m and not o.actions:
            x = x[m.end():]
        elif m and o.compat:
            x = COMPAT_EDGE_PREFIX[m.group(0)] + x[m.end():]
        out.append(x)
    return _text(", ".join(dict.fromkeys(out)))
