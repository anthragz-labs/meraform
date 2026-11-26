"""Render a Graph as a Mermaid architecture diagram."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import catalog as C
from .graph import Edge, Graph, Node

ACTION_PREFIX = {
    "create": "[+] ",
    "delete": "[-] ",
    "update": "[~] ",
    "replace": "[-/+] ",
    "external": "[ext] ",
}
SCOPE_LABEL = {"mg": "MG", "sub": "Subscription", "rg": "RG"}
KIND_ORDER = {"mg": 0, "bucket": 1, "sub": 2, "rg": 3, "res": 4}

COMPAT_PREFIX = {"create": "NEW ", "delete": "DEL ", "update": "CHG ", "replace": "REPL ", "external": "EXT "}
COMPAT_EDGE_PREFIX = {"+ ": "NEW ", "- ": "DEL ", "~ ": "CHG ", "-/+ ": "REPL "}
COMPAT_LEGEND = "`NEW` create · `CHG` update · `DEL` delete · `REPL` replace · `EXT` exists outside this plan"
FLOWCHART_LEGEND = ("Green = create · amber = update · red = delete · purple = replace · "
                    "dashed grey = exists outside this plan (dotted links point at it)")
LEGEND = "`[+]` create · `[~]` update · `[-]` delete · `[-/+]` replace · `[ext]` exists outside this plan"


@dataclass
class RenderOptions:
    actions: bool = True
    edge_labels: bool = True
    types: bool = True
    icon_map: dict = field(default_factory=dict)  # type / "scope:<kind>" / "default" -> icon
    direction: str = "TB"  # TB: edges leave the bottom of the source; LR: the right side
    edge_style: str = "straight"  # straight: aligned ends; bent: 90° edges (no alignment constraint)
    compat: bool = False  # labels limited to [A-Za-z0-9_ ] for mermaid < 11.9 (e.g. older GitHub renderers)
    group_edges: bool = False  # attach edges to a group's border ({group}) instead of a "self" icon
    format: str = "flowchart"  # flowchart (nested subgraphs, best layout) | architecture (architecture-beta)


def _clean(text: str) -> str:
    text = re.sub(r"[\r\n\t]+", " ", str(text)).replace('"', "'").replace("\\", "/")
    return text.strip() or "?"


def _title(text: str, o: RenderOptions) -> str:
    """A bracketed title: quoted (modern mermaid) or reduced to the old [\\w ]+ grammar."""
    if o.compat:
        text = re.sub(r"[^A-Za-z0-9_ ]+", " ", text.replace("×", "x"))
        return "[" + (re.sub(r" {2,}", " ", text).strip() or "x") + "]"
    return f'["{_clean(text)}"]'


class _Ids:
    def __init__(self) -> None:
        self.used: set[str] = set()
        self.by_node: dict[int, str] = {}

    def __call__(self, n: Node) -> str:
        if id(n) in self.by_node:
            return self.by_node[id(n)]
        base = re.sub(r"[^A-Za-z0-9_]+", "_", f"{n.kind}_{n.name}").strip("_").lower()[:40] or "n"
        cand, i = base, 2
        while cand in self.used:
            cand, i = f"{base}_{i}", i + 1
        self.used.add(cand)
        self.by_node[id(n)] = cand
        return cand


def _label(n: Node, o: RenderOptions) -> str:
    prefix = (COMPAT_PREFIX if o.compat else ACTION_PREFIX).get(n.action, "") if o.actions else ""
    if n.kind in SCOPE_LABEL:
        name = n.name
        if n.kind == "sub" and re.fullmatch(r"[0-9a-fA-F-]{36}", name):
            name = f"{name[:8]}…"  # name it via --config to get a friendly label
        text = f"{SCOPE_LABEL[n.kind]} {name}"
    elif n.kind == "res" and o.types and n.count == 1 and n.rtype not in ("principal",):
        text = f"{n.name} ({C.friendly_type(n.rtype, n.raw_type)})"
    else:
        text = n.name
    if n.folded:
        text += f" +{n.folded} inside"
    return prefix + text


def _icon(n: Node, o: RenderOptions) -> str:
    m = o.icon_map
    if n.kind != "res":
        return m.get(f"scope:{n.kind}") or m.get("scope") or C.SCOPE_ICONS.get(n.kind, "cloud")
    return m.get(n.rtype) or m.get(n.raw_type) or (m.get("default") if m else None) or C.icon_for(n.rtype.lower())


def render(graph: Graph, o: RenderOptions | None = None) -> str:
    o = o or RenderOptions()
    ids = _Ids()
    alive = {id(n) for n in graph.nodes}
    children: dict[int, list[Node]] = {}
    for n in graph.nodes:
        p = n.parent if n.parent is not None and id(n.parent) in alive else None
        children.setdefault(id(p) if p else 0, []).append(n)
    endpoints = {id(e.src) for e in graph.edges} | {id(e.dst) for e in graph.edges}

    def sort_key(n: Node) -> tuple:
        return (KIND_ORDER.get(n.kind, 9), n.name.lower(), n.key)

    lines = ["architecture-beta"]
    nid_of: dict[int, str] = {}
    group_ids: set[int] = set()
    direct_service: dict[int, str] = {}  # group -> a service placed directly in it
    needs_self: set[int] = set()

    def descendants_contain(g: Node, x: Node) -> bool:
        p = x
        while p is not None:
            if p is g:
                return True
            p = p.parent if p.parent is not None and id(p.parent) in alive else None
        return False

    # pass 1: ids, which nodes are groups, and which groups need a stand-in service
    def walk(n: Node) -> None:
        nid_of[id(n)] = ids(n)
        kids = children.get(id(n), [])
        if kids:
            group_ids.add(id(n))
            for k in kids:
                if not children.get(id(k)):
                    direct_service.setdefault(id(n), None)  # type: ignore[arg-type]
            for k in kids:
                walk(k)

    for n in sorted(children.get(0, []), key=sort_key):
        walk(n)
    for n in graph.nodes:
        kids = children.get(id(n), [])
        leaves = sorted([k for k in kids if not children.get(id(k))], key=sort_key)
        if leaves:
            direct_service[id(n)] = nid_of[id(leaves[0])]
    edge_ends: list[tuple[Edge, str, str]] = []
    for e in graph.edges:
        ends = []
        for me, other in ((e.src, e.dst), (e.dst, e.src)):
            if id(me) not in group_ids:
                ends.append(nid_of[id(me)])
            elif o.group_edges and direct_service.get(id(me)) and not descendants_contain(me, other):
                ends.append(direct_service[id(me)] + "{group}")
            else:
                needs_self.add(id(me))
                ends.append(nid_of[id(me)] + "_self")
        edge_ends.append((e, ends[0], ends[1]))

    def emit(n: Node, parent_id: str | None, depth: int) -> None:
        nid = nid_of[id(n)]
        indent = "    " * depth
        in_part = f" in {parent_id}" if parent_id else ""
        kids = sorted(children.get(id(n), []), key=sort_key)
        if kids:
            lines.append(f'{indent}group {nid}({_icon(n, o)}){_title(_label(n, o), o)}{in_part}')
            if id(n) in needs_self:
                lines.append(f'{indent}    service {nid}_self({_icon(n, o)}){_title(_label(n, o), o)} in {nid}')
            for k in kids:
                emit(k, nid, depth + 1)
        else:
            lines.append(f'{indent}service {nid}({_icon(n, o)}){_title(_label(n, o), o)}{in_part}')

    for n in sorted(children.get(0, []), key=sort_key):
        emit(n, None, 1)
    if not graph.nodes:
        lines.append(f"    service empty(cloud){_title('No Azure resources in this plan', o)}")

    if edge_ends:
        lines.append("")
    for e, a, b in sorted(edge_ends, key=lambda t: (t[1], t[2])):
        if a.split("{")[0] == b.split("{")[0]:
            continue
        lines.append("    " + _edge(a, b, e, o))
    return "\n".join(lines) + "\n"


def _edge(a: str, b: str, e: Edge, o: RenderOptions) -> str:
    # Every edge uses the same orientation: mermaid's layout turns sides into placement
    # constraints, and mixing orientations makes it pull nested groups over each other.
    sa, sb = ("R", "L") if o.direction == "LR" else ("B", "T")
    if o.edge_style == "bent":
        sb = "T" if o.direction == "LR" else "L"
    left = "<" if e.both else ""
    label = ""
    if o.edge_labels and e.labels:
        labels = []
        for x in e.labels:
            m = re.match(r"^(\+|-|~|-/\+) ", x)
            if m and not o.actions:
                x = x[m.end():]
            elif m and o.compat:
                x = COMPAT_EDGE_PREFIX[m.group(0)] + x[m.end():]
            labels.append(x)
        text = ", ".join(dict.fromkeys(labels))
        label = _title(text, o)
    if label:
        return f"{a}:{sa} {left}-{label}-> {sb}:{b}"
    return f"{a}:{sa} {left}--> {sb}:{b}"


def render_markdown(graph: Graph, o: RenderOptions | None = None, title: str | None = None) -> str:
    o = o or RenderOptions()
    out = []
    if title:
        out.append(f"### {title}\n")
    out.append("```mermaid")
    if o.format == "flowchart":
        from .flowchart import render_flowchart

        out.append(render_flowchart(graph, o).rstrip("\n"))
    else:
        out.append(render(graph, o).rstrip("\n"))
    out.append("```")
    if o.actions:
        out.append("")
        out.append(COMPAT_LEGEND if o.compat else LEGEND)
        if o.format == "flowchart":
            out.append("")
            out.append(FLOWCHART_LEGEND)
    return "\n".join(out) + "\n"
