"""Build a containment tree + link graph from a parsed plan."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterator

from . import arm, catalog as C
from .plan import Plan, Resource

_GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
AZURE_PROVIDERS = {"azurerm", "azapi"}
UNKNOWN_SUB = "?"


@dataclass(eq=False)
class Node:
    key: str
    kind: str  # mg | sub | rg | res | bucket
    name: str
    rtype: str = ""  # azurerm type or lower-case ARM type
    raw_type: str = ""
    action: str = "noop"  # create update delete replace noop read external
    res: Resource | None = None
    arm: arm.ArmId | None = None
    parent: Node | None = None
    count: int = 1
    folded: int = 0
    placed: bool = False
    own: Node | None = None  # memoized own scope
    nics: list[Node] = field(default_factory=list)
    used_attrs: set[str] = field(default_factory=set)
    sub_id: str | None = None  # for sub nodes
    rg_name: str | None = None  # for rg nodes

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Node({self.key})"


@dataclass
class Edge:
    src: Node
    dst: Node
    labels: list[str] = field(default_factory=list)
    both: bool = False


@dataclass
class Options:
    show_all: bool = False
    collapse: int = 5
    max_depth: int = 0
    subscriptions: dict = field(default_factory=dict)  # id -> {"name", "management_group"}
    management_groups: dict = field(default_factory=dict)  # name -> {"display_name", "parent"}
    hide_types: set = field(default_factory=set)
    show_types: set = field(default_factory=set)


@dataclass
class Graph:
    nodes: list[Node]
    edges: list[Edge]
    warnings: list[str]


def _last(path: str) -> str:
    return path.rsplit(".", 1)[-1]


def _iter_values(values: Any, attr: str, path: str = "") -> Iterator[tuple[str, Any]]:
    """Yield (path, value) for every key named `attr` at any depth."""
    if isinstance(values, dict):
        for k, v in values.items():
            p = f"{path}.{k}" if path else k
            if k == attr:
                yield p, v
            elif isinstance(v, (dict, list)):
                yield from _iter_values(v, attr, p)
    elif isinstance(values, list):
        for v in values:
            yield from _iter_values(v, attr, path)


def _strings(v: Any) -> Iterator[str]:
    if isinstance(v, str):
        yield v
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)


def _get_path(obj: Any, dotted: str) -> list[Any]:
    """Values at a dotted path, walking through lists; key match is case-insensitive."""
    cur = [obj]
    for part in dotted.split("."):
        nxt = []
        for c in cur:
            items = c if isinstance(c, list) else [c]
            for it in items:
                if isinstance(it, dict):
                    for k, v in it.items():
                        if k.lower() == part.lower():
                            nxt.append(v)
        cur = nxt
    out = []
    for c in cur:
        out.extend(c if isinstance(c, list) else [c])
    return out


def _arm_equiv(rtype: str) -> str:
    if "/" in rtype:
        return rtype
    if rtype in C.AZURERM_TO_ARM:
        return C.AZURERM_TO_ARM[rtype]
    fam = C.family_of(rtype)
    if fam:
        for k in C.FAMILIES[fam]:
            if "/" in k:
                return k
    return rtype


class Builder:
    def __init__(self, plan: Plan, opts: Options | None = None):
        self.plan = plan
        self.opts = opts or Options()
        self.nodes: dict[str, Node] = {}
        self.res_node: dict[str, Node] = {}  # resource address -> node
        self.alias: dict[int, Node] = {}  # id(node) -> node it was merged into
        self.id_index: dict[str, Node] = {}
        self.name_index: dict[str, list[Node]] = {}
        self.edges: dict[tuple[int, int], Edge] = {}
        self.warnings: list[str] = []
        self.edge_res: list[Resource] = []
        self.mg_assoc: list[Resource] = []
        self.mg_parent_src: list[tuple[Node, Resource]] = []
        self.sub_mg: dict[str, Node] = {}  # sub id lower -> mg node
        self.placing: set[int] = set()
        self._principals: dict[str, Resource] | None = None
        self.provider_subs: dict[str | None, str] = {}

    # ------------------------------------------------------------------ helpers

    def kind_of(self, r: Resource) -> str:
        t = r.values.get("type")
        if r.provider == "azapi" and isinstance(t, str) and "/" in t:
            return t.split("@")[0].lower()
        return r.type

    def raw_type_of(self, r: Resource) -> str:
        t = r.values.get("type")
        if r.provider == "azapi" and isinstance(t, str) and "/" in t:
            return t.split("@")[0]
        return r.type

    def body(self, r: Resource) -> Any:
        b = r.values.get("body")
        if isinstance(b, str):
            try:
                return json.loads(b)
            except ValueError:
                return {}
        return b or {}

    def hidden(self, r: Resource) -> bool:
        kind = self.kind_of(r)
        if kind in C.ALWAYS_HIDDEN_TYPES or r.type in C.ALWAYS_HIDDEN_TYPES:
            return True
        if kind in self.opts.show_types or r.type in self.opts.show_types:
            return False
        if kind in self.opts.hide_types or r.type in self.opts.hide_types:
            return True
        if self.opts.show_all:
            return False
        return (
            r.provider in C.HIDDEN_PROVIDERS
            or r.type in C.HIDDEN_TYPES
            or kind in C.HIDDEN_ARM_TYPES
        )

    def resolve(self, n: Node | None) -> Node | None:
        seen = 0
        while n is not None and id(n) in self.alias and seen < 50:
            n = self.alias[id(n)]
            seen += 1
        return n

    def _register(self, n: Node) -> Node:
        self.nodes[n.key] = n
        if n.arm is not None:
            self.id_index.setdefault(n.arm.key, n)
        if n.kind == "res" and n.name:
            self.name_index.setdefault(n.name.lower(), []).append(n)
        return n

    # ------------------------------------------------------------------ scopes

    def scope_mg(self, name: str, display: str | None = None) -> Node:
        key = f"mg:{name.lower()}"
        n = self.nodes.get(key)
        if n is None:
            cfg = self.opts.management_groups.get(name) or {}
            n = self._register(Node(key, "mg", display or cfg.get("display_name") or name, placed=True,
                                    arm=arm.parse(f"/providers/Microsoft.Management/managementGroups/{name}")))
        elif display and n.name == name:
            n.name = display
        return n

    def scope_sub(self, sub: str | None) -> Node:
        sub = sub or UNKNOWN_SUB
        key = f"sub:{sub.lower()}"
        n = self.nodes.get(key)
        if n is None:
            cfg = self._sub_cfg(sub)
            name = cfg.get("name") or ("(provider default)" if sub == UNKNOWN_SUB else sub)
            n = self._register(Node(key, "sub", name, sub_id=sub, placed=True,
                                    arm=None if sub == UNKNOWN_SUB else arm.parse(f"/subscriptions/{sub}")))
        return n

    def _sub_cfg(self, sub: str) -> dict:
        for k, v in self.opts.subscriptions.items():
            if k.lower() == sub.lower():
                return v or {}
        return {}

    def scope_rg(self, sub: str | None, rg: str) -> Node:
        sub = sub or UNKNOWN_SUB
        key = f"rg:{sub.lower()}/{rg.lower()}"
        n = self.nodes.get(key)
        if n is None:
            n = Node(key, "rg", rg, rg_name=rg, placed=True,
                     arm=None if sub == UNKNOWN_SUB else arm.parse(f"/subscriptions/{sub}/resourceGroups/{rg}"))
            n.parent = self.scope_sub(sub)
            self._register(n)
        return n

    def bucket(self, key: str, label: str) -> Node:
        n = self.nodes.get(key)
        if n is None:
            n = self._register(Node(key, "bucket", label, placed=True))
        return n

    def scope_of_arm(self, a: arm.ArmId) -> Node:
        if a.kind == "mg":
            return self.scope_mg(a.mg)
        if a.kind == "sub":
            return self.scope_sub(a.sub)
        if a.kind == "rg":
            return self.scope_rg(a.sub, a.rg)
        if a.scope is not None and a.scope.kind == "resource":
            n = self.node_for_id(a.scope)
            return self.own_scope(n) if n.kind == "res" else n
        if a.rg:
            return self.scope_rg(a.sub, a.rg)
        if a.sub:
            return self.scope_sub(a.sub)
        if a.mg:
            return self.scope_mg(a.mg)
        return self.scope_sub(None)

    def provider_sub(self, r: Resource) -> str | None:
        return (
            self.plan.provider_subscription(r.provider_key)
            or self.provider_subs.get(r.provider_key)
            or self.provider_subs.get(None)
        )

    def _learn_provider_subs(self) -> None:
        """Work out which subscription each provider block points at."""
        for r in self.plan.resources:
            sub = None
            if r.type == "azurerm_client_config":
                sub = r.values.get("subscription_id")
            elif r.type == "azurerm_subscription" and r.is_data:
                cfg = self.plan._cfg.get(r.config_addr)
                if cfg and "subscription_id" not in cfg.expressions:
                    sub = r.values.get("subscription_id")
            elif r.provider == "azurerm" and not r.is_data:
                a = arm.parse(r.values.get("id"))
                if a and a.rg and r.type != "azurerm_role_assignment":
                    sub = a.sub
            if isinstance(sub, str) and sub:
                self.provider_subs.setdefault(r.provider_key, sub)
                if r.provider_key in (None, "azurerm") or (r.provider_key or "").endswith(":azurerm"):
                    self.provider_subs.setdefault(None, sub)

    # ------------------------------------------------------------------ nodes

    def node_for_resource(self, r: Resource) -> Node | None:
        n = self.res_node.get(r.address)
        if n is not None:
            return self.resolve(n)
        if self.hidden(r):
            return None
        kind = self.kind_of(r)
        if kind in C.EDGE_TYPES or kind in C.MG_SUB_ASSOC_TYPES:
            return None
        a = arm.parse(r.values.get("id"))
        if a is not None and a.key in self.id_index and a.kind == "resource":
            existing = self.resolve(self.id_index[a.key])
            if existing is not None and existing.res is None:
                existing.res = r
                existing.name = r.display_name
                self.res_node[r.address] = existing
                return existing
        n = self._make_node(r, kind)
        self.res_node[r.address] = n
        if n.kind == "res":
            self.ensure_placed(n)
        return n

    def _make_node(self, r: Resource, kind: str) -> Node:
        a = arm.parse(r.values.get("id"))
        action = "external" if r.is_data else r.action
        if kind in C.MG_TYPES or r.type == "azurerm_management_group":
            name = r.values.get("name") or (a.mg if a else None)
            display = r.values.get("display_name") or (self.body(r).get("properties") or {}).get("displayName")
            if isinstance(name, str) and name:
                n = self.scope_mg(name, display if isinstance(display, str) else None)
            else:
                n = self._register(Node(f"mg:{r.address}", "mg", display or r.display_name, placed=True))
            n.action, n.res = action, r
            self.mg_parent_src.append((n, r))
            return n
        if kind in C.RG_TYPES:
            name = r.values.get("name") or (a.rg if a else r.display_name)
            sub = a.sub if a else None
            if sub is None and r.provider == "azapi":
                for t in self.targets(r, "parent_id"):
                    if t.kind == "sub":
                        sub = t.sub_id
            n = self.scope_rg(sub or self.provider_sub(r), name)
            n.action, n.res = action, r
            return n
        if kind in C.SUB_TYPES:
            sid = r.values.get("subscription_id") or (self.body(r).get("properties") or {}).get("subscriptionId")
            if isinstance(sid, str) and sid:
                n = self.scope_sub(sid)
            else:
                label = r.values.get("subscription_name") or (self.body(r).get("properties") or {}).get("displayName") or r.display_name
                n = self._register(Node(f"sub:{r.address}", "sub", label, sub_id=None, placed=True))
            sname = r.values.get("subscription_name") or r.values.get("display_name")
            if isinstance(sname, str) and sname and not self._sub_cfg(n.sub_id or "").get("name"):
                n.name = sname
            n.action, n.res = action, r
            return n
        n = Node(f"res:{r.address}", "res", r.display_name, rtype=kind, raw_type=self.raw_type_of(r),
                 action=action, res=r, arm=a)
        return self._register(n)

    def node_for_id(self, a: arm.ArmId, create: bool = True) -> Node | None:
        if a.key in self.id_index:
            return self.resolve(self.id_index[a.key])
        if a.kind != "resource":
            return self.scope_of_arm(a)
        # a planned resource whose ID is unknown, or a sub-resource of a known one
        for i in range(len(a.chain), 0, -1):
            item = a.chain[i - 1]
            if item.raw.lower() in self.id_index:
                return self.resolve(self.id_index[item.raw.lower()])
            n = self._match_by_name(item.name, item.type, a.rg)
            if n is not None:
                return n
        if not create:
            return None
        # external resource: keep significant sub-resources (subnets), else the top-level resource
        keep = 1
        for i, item in enumerate(a.chain[1:], start=2):
            if item.type in {"microsoft.network/virtualnetworks/subnets"}:
                keep = i
            else:
                break
        target = a if keep == len(a.chain) else arm.parse(a.chain[keep - 1].raw)
        if target is None:
            return None
        if target.key in self.id_index:
            return self.resolve(self.id_index[target.key])
        parent_id = target.parent()
        parent = self.node_for_id(parent_id) if parent_id is not None else self.scope_sub(None)
        n = Node(f"ext:{target.key}", "res", target.name or "?", rtype=target.type or "", raw_type=target.type_raw or "",
                 action="external", arm=target, parent=parent, placed=True)
        n.own = parent if parent is not None and parent.kind != "res" else (self.own_scope(parent) if parent else None)
        return self._register(n)

    def _match_by_name(self, name: str, arm_type: str, rg: str | None) -> Node | None:
        cands = [self.resolve(n) for n in self.name_index.get(name.lower(), [])]
        cands = [n for n in cands if n is not None and n.kind == "res" and _arm_equiv(n.rtype) == arm_type]
        if rg:
            same = [n for n in cands if (self.own_scope(n).rg_name or "").lower() == rg.lower()]
            if same:
                cands = same
            elif len(cands) > 1:
                return None
        return cands[0] if len(cands) == 1 else None

    def principal_nodes(self, r: Resource, attr_path: str, label_hint: str | None = None) -> list[Node]:
        out: list[Node] = []
        attr = _last(attr_path)
        for ref in r.refs:
            if _last(ref.path) == attr or (r.provider == "azapi" and ref.path.startswith("body")
                                           and (ref.target_attr or "") in ("principal_id", "object_id", "identity", "output")):
                t = self.node_for_resource(ref.target)
                if t is not None:
                    out.append(t)
        if out:
            return out
        vals = _get_path(self.body(r), attr_path) if r.provider == "azapi" else [v for _, v in _iter_values(r.values, attr)]
        for v in vals:
            for s in _strings(v):
                if not _GUID_RE.match(s):
                    continue
                owner = self._principal_owner(s)
                t = self.node_for_resource(owner) if owner else None
                if t is None:
                    b = self.bucket("bucket:principals", "Entra ID principals (outside plan)")
                    ptype = r.values.get("principal_type")
                    key = f"principal:{s.lower()}"
                    t = self.nodes.get(key) or self._register(Node(
                        key, "res", f"{ptype or 'principal'} {s[:8]}", rtype="principal", raw_type="principal",
                        action="external", parent=b, placed=True, own=b))
                out.append(t)
        return out

    def _principal_owner(self, guid: str) -> Resource | None:
        if self._principals is None:
            self._principals = {}
            for r in self.plan.resources:
                for attr in ("principal_id", "object_id"):
                    for _, v in _iter_values(r.values, attr):
                        if isinstance(v, str) and _GUID_RE.match(v) and r.type not in C.EDGE_TYPES:
                            self._principals.setdefault(v.lower(), r)
        return self._principals.get(guid.lower())

    # ------------------------------------------------------------------ targets

    def targets(self, r: Resource, attr: str, hint: set[str] | None = None,
                exclude_paths: tuple[str, ...] = ()) -> list[Node]:
        """Nodes an attribute (any depth) points at, via config references or known values."""
        out: list[Node] = []

        def excluded(path: str) -> bool:
            return any(p in path.split(".") for p in exclude_paths)

        for ref in r.refs:
            if _last(ref.path) != attr or excluded(ref.path):
                continue
            if ref.target_attr in C.NON_LINK_TARGET_ATTRS:
                continue
            t = self.node_for_resource(ref.target)
            if t is not None:
                out.append(t)
        for path, v in _iter_values(r.values, attr):
            if excluded(path):
                continue
            for s in _strings(v):
                a = arm.parse(s)
                if a is not None:
                    t = self.node_for_id(a)
                    if t is not None:
                        out.append(t)
                elif attr.endswith("_name") and hint and not out:
                    t = self._match_name_hint(s, hint, r)
                    if t is not None:
                        out.append(t)
        seen, uniq = set(), []
        for t in out:
            t = self.resolve(t)
            if t is not None and id(t) not in seen:
                seen.add(id(t))
                uniq.append(t)
        return uniq

    def _match_name_hint(self, name: str, hint: set[str], r: Resource) -> Node | None:
        cands = [self.resolve(n) for n in self.name_index.get(name.lower(), [])]
        cands = [n for n in cands if n is not None and n.kind == "res" and C.hint_matches(hint, n.rtype)]
        rg = r.values.get("resource_group_name")
        if isinstance(rg, str) and len(cands) > 1:
            same = [n for n in cands if (self.own_scope(n).rg_name or "").lower() == rg.lower()]
            cands = same or cands
        return cands[0] if len(cands) == 1 else None

    def body_targets(self, r: Resource, dotted: str, family: str | None = None) -> list[Node]:
        out: list[Node] = []
        for v in _get_path(self.body(r), dotted):
            for s in _strings(v):
                a = arm.parse(s)
                if a is not None:
                    t = self.node_for_id(a)
                    if t is not None:
                        out.append(t)
        if not out:
            for ref in r.refs:
                if not ref.path.startswith("body"):
                    continue
                t = self.node_for_resource(ref.target)
                if t is None:
                    continue
                if family and C.family_of(_arm_equiv(t.rtype)) != family and C.family_of(t.rtype) != family:
                    continue
                out.append(t)
        return out

    def endpoint(self, r: Resource, attr: str, family: str | None, principal: bool) -> list[Node]:
        if principal:
            return self.principal_nodes(r, attr)
        if r.provider == "azapi" and attr.startswith("properties."):
            return self.body_targets(r, attr, family)
        hint = C.FAMILIES.get(family) if family else None
        return self.targets(r, attr, hint=hint)

    # ------------------------------------------------------------------ placement

    def own_scope(self, n: Node) -> Node:
        if n.kind != "res":
            return n
        if n.own is not None:
            return n.own
        n.own = self.scope_sub(None)  # provisional, guards recursion
        n.own = self._compute_own_scope(n)
        return n.own

    def _compute_own_scope(self, n: Node) -> Node:
        r = n.res
        if n.arm is not None:
            return self.scope_of_arm(n.arm)
        if r is None:
            return self.scope_sub(None)
        if r.provider == "azapi":
            for t in self.targets(r, "parent_id"):
                return t if t.kind != "res" else self.own_scope(t)
        for ref in r.refs:
            if _last(ref.path) == "resource_group_name":
                t = self.node_for_resource(ref.target)
                if t is not None and t.kind == "rg":
                    return t
        rg = r.values.get("resource_group_name")
        if isinstance(rg, str) and rg:
            return self.scope_rg(self.provider_sub(r), rg)
        for attr in ("management_group_id", "resource_group_id", "subscription_id", "scope", "resource_id", "target_resource_id"):
            for t in self.targets(r, attr):
                return t if t.kind != "res" else self.own_scope(t)
            v = r.values.get(attr)
            if attr == "subscription_id" and isinstance(v, str) and _GUID_RE.match(v):
                return self.scope_sub(v)
        if r.provider in AZURE_PROVIDERS:
            return self.scope_sub(self.provider_sub(r))
        return self.bucket(f"bucket:{r.provider}", r.provider)

    def ensure_placed(self, n: Node) -> None:
        if n.placed or id(n) in self.placing:
            return
        self.placing.add(id(n))
        try:
            n.parent = self._compute_parent(n)
        finally:
            self.placing.discard(id(n))
        n.placed = True

    def _compute_parent(self, n: Node) -> Node:
        r = n.res
        own = self.own_scope(n)
        if r is None:
            return own
        # 1. child of another resource
        if n.arm is not None and n.arm.kind == "resource":
            p = n.arm.parent()
            if p is not None and p.kind == "resource":
                t = self.node_for_id(p)
                if t is not None and t is not n and t.kind == "res":
                    n.used_attrs.add("parent_id")
                    return t
        if r.provider == "azapi":
            for t in self.targets(r, "parent_id"):
                n.used_attrs.add("parent_id")
                if t.kind == "res" and t is not n:
                    return t
                break
        else:
            for attr, hint in C.CHILD_ATTRS:
                if not C.is_child_attr(attr, n.rtype):
                    continue
                for t in self.targets(r, attr, hint=hint):
                    if t.kind != "res" or t is n:
                        continue
                    if not (C.hint_matches(hint, t.rtype) or C.hint_matches(hint, _arm_equiv(t.rtype))):
                        continue
                    # a real child lives in its parent's resource group
                    t_scope = self.own_scope(t)
                    if t_scope is not own and self._has_explicit_scope(n):
                        continue
                    n.own = t_scope
                    n.used_attrs.add(attr)
                    return t
        # 2. inside a subnet (only when it shares the subnet's resource group)
        for s in self.subnet_targets(n):
            if self.own_scope(s) is own:
                return s
            self.add_edge(n, s, "in subnet")
            break
        return own

    def _has_explicit_scope(self, n: Node) -> bool:
        r = n.res
        return n.arm is not None or (r is not None and isinstance(r.values.get("resource_group_name"), str))

    def subnet_targets(self, n: Node) -> list[Node]:
        r = n.res
        out: list[Node] = []
        if r is None:
            return out
        if r.provider == "azapi":
            for path, a in arm.find_ids(self.body(r)):
                keys = [k.lower() for k in path.split(".")]
                if any(k in C.AZAPI_SUBNET_EXCLUDE for k in keys):
                    continue
                if any(k in C.AZAPI_SUBNET_KEYS for k in keys[-2:]):
                    t = self.node_for_id(a)
                    if t is not None:
                        out.append(t)
            if not out and n.rtype in C.AZAPI_SUBNET_PLACED:
                out += self.body_targets(r, "__none__", family="subnet")
        else:
            for attr in C.SUBNET_ATTRS:
                for t in self.targets(r, attr, exclude_paths=C.SUBNET_EXCLUDE_PATHS):
                    out.append(t)
                    n.used_attrs.add(attr)
        for nic in n.nics:
            out += self.subnet_targets(nic)
        return [t for t in out if t.kind == "res" and C.family_of(_arm_equiv(t.rtype)) == "subnet"]

    # ------------------------------------------------------------------ edges

    def add_edge(self, a: Node | None, b: Node | None, label: str, both: bool = False) -> None:
        a, b = self.resolve(a), self.resolve(b)
        if a is None or b is None or a is b:
            return
        key = (id(a), id(b))
        rkey = (id(b), id(a))
        if rkey in self.edges and key not in self.edges:
            e = self.edges[rkey]
            e.both = True
        else:
            e = self.edges.setdefault(key, Edge(a, b))
            e.both = e.both or both
        if label and label not in e.labels:
            e.labels.append(label)

    def _link_label(self, path: str) -> str:
        attr = _last(path)
        if attr in C.LINK_LABELS:
            return C.LINK_LABELS[attr]
        s = re.sub(r"(_ids|_id|_name|Id|Ids|ResourceId)$", "", attr)
        s = C._split_camel(s).replace("_", " ").strip()
        return s or attr

    def _related(self, a: Node, b: Node) -> bool:
        """True if one node contains the other."""
        for x, y in ((a, b), (b, a)):
            p = x.parent
            while p is not None:
                if p is y:
                    return True
                p = p.parent
        return False

    def generic_edges(self, n: Node) -> None:
        r = n.res
        if r is None or r.is_data:
            return
        src = self.resolve(n)
        own_key = n.arm.key if n.arm else None
        cands: list[tuple[str, Node]] = []
        for ref in r.refs:
            attr = _last(ref.path)
            if ref.path.split(".")[0] in ("tags", "output") or attr in C.NON_LINK_ATTRS or attr in n.used_attrs:
                continue
            if attr == "resource_group_name" or ref.target_attr in C.NON_LINK_TARGET_ATTRS:
                continue
            t = self.node_for_resource(ref.target)
            if t is not None:
                cands.append((ref.path, t))
        for path, a in arm.find_ids({k: v for k, v in r.values.items() if k not in ("id", "output", "tags", "parent_id")}):
            attr = _last(path)
            if attr in n.used_attrs or attr in C.NON_LINK_ATTRS or not r.configured(path):
                continue
            if own_key and a.key.startswith(own_key):
                continue
            t = self.node_for_id(a)
            if t is not None:
                cands.append((path, t))
        for path, t in cands:
            t = self.resolve(t)
            if t is None or t.kind != "res" or t is src or self._related(src, t):
                continue
            if path == "body" or path.startswith("body.") and _last(path) in ("id", "body"):
                label = C.friendly_type(t.rtype, t.raw_type)  # azapi body: name the thing it points at
            else:
                label = self._link_label(path)
            self.add_edge(src, t, label)

    def edge_resource(self, r: Resource) -> None:
        kind = self.kind_of(r)
        spec = C.EDGE_TYPES[kind]
        srcs: list[Node] = []
        for attr in spec.src:
            srcs = self.endpoint(r, attr, spec.src_family, spec.principal_src)
            if srcs:
                break
        dsts: list[Node] = []
        for attr in spec.dst:
            dsts += self.endpoint(r, attr, spec.dst_family, False)
        label = spec.label
        if spec.label_attr and isinstance(r.values.get(spec.label_attr), str):
            label = r.values[spec.label_attr]
        prefix = {"create": "+ ", "delete": "- ", "replace": "-/+ ", "update": "~ "}.get(r.action, "")
        for s in srcs[:1]:
            for d in dsts:
                self.add_edge(s, d, prefix + label, spec.both)
        if not srcs or not dsts:
            self.warnings.append(f"could not resolve both ends of {r.address}")

    # ------------------------------------------------------------------ management groups

    def _link_management_groups(self) -> None:
        for n, r in self.mg_parent_src:
            parents = self.targets(r, "parent_management_group_id")
            if r.provider == "azapi":
                parents = self.body_targets(r, "properties.details.parent.id") or parents
            for p in parents:
                if p.kind == "mg" and p is not n and not self._mg_ancestor(p, n):
                    n.parent = p
                break
            for sid in self._sub_ids(r, "subscription_ids"):
                self.sub_mg.setdefault(sid.lower(), n)
        for r in self.mg_assoc:
            if r.provider == "azapi":
                mgs = self.targets(r, "parent_id")
                subs = [r.values.get("name")] if isinstance(r.values.get("name"), str) else []
            else:
                mgs = self.targets(r, "management_group_id")
                subs = self._sub_ids(r, "subscription_id")
                for ref in r.refs:
                    if _last(ref.path) == "subscription_id":
                        t = self.node_for_resource(ref.target)
                        if t is not None and t.kind == "sub":
                            subs.append(t.sub_id or t.key)
            for mg in mgs:
                if mg.kind == "mg":
                    for s in subs:
                        self.sub_mg[s.lower()] = mg
        for sid, cfg in self.opts.subscriptions.items():
            if (cfg or {}).get("management_group"):
                self.sub_mg[sid.lower()] = self.scope_mg(cfg["management_group"])
        for name, cfg in self.opts.management_groups.items():
            if (cfg or {}).get("parent"):
                n, p = self.scope_mg(name), self.scope_mg(cfg["parent"])
                if not self._mg_ancestor(p, n):
                    n.parent = p

    def _mg_ancestor(self, maybe_desc: Node, anc: Node) -> bool:
        p = maybe_desc
        while p is not None:
            if p is anc:
                return True
            p = p.parent
        return False

    def _sub_ids(self, r: Resource, attr: str) -> list[str]:
        out = []
        for _, v in _iter_values(r.values, attr):
            for s in _strings(v):
                a = arm.parse(s)
                if a is not None and a.sub:
                    out.append(a.sub)
                elif _GUID_RE.match(s):
                    out.append(s)
        return out

    # ------------------------------------------------------------------ build

    def build(self) -> Graph:
        self._learn_provider_subs()
        managed = [r for r in self.plan.resources if not r.is_data]
        normal: list[Node] = []
        # pass 1: nodes for managed resources (unplaced)
        for r in managed:
            if self.hidden(r):
                continue
            kind = self.kind_of(r)
            if kind in C.EDGE_TYPES:
                self.edge_res.append(r)
                continue
            if kind in C.MG_SUB_ASSOC_TYPES:
                self.mg_assoc.append(r)
                continue
            n = self._make_node(r, kind)
            self.res_node[r.address] = n
            if n.kind == "res":
                normal.append(n)
        # fold NICs into the VM that uses them
        for n in normal:
            if n.rtype not in C.VM_FAMILY:
                continue
            if n.res.provider == "azapi":
                nics = self.body_targets(n.res, "properties.networkProfile.networkInterfaces.id", "nic")
            else:
                nics = self.targets(n.res, "network_interface_ids")
            for nic in nics:
                if nic.kind == "res" and nic.res is not None and not nic.res.is_data and C.family_of(nic.rtype) == "nic" \
                        and id(nic) not in self.alias:
                    self.alias[id(nic)] = n
                    n.nics.append(nic)
                    n.used_attrs.add("network_interface_ids")
        # pass 2: placement
        for n in normal:
            if id(n) not in self.alias:
                self.ensure_placed(n)
        for n in normal:
            for nic in n.nics:
                nic.placed = True
                nic.parent = n.parent
        # links
        for r in self.edge_res:
            self.edge_resource(r)
        for n in list(self.nodes.values()):
            if n.kind == "res" and n.res is not None:
                self.generic_edges(n)
        for n in normal:
            for nic in n.nics:
                self.generic_edges(nic)
        self._link_management_groups()
        self._place_subscriptions()
        self._break_cycles()
        nodes = [n for n in self.nodes.values() if id(n) not in self.alias]
        if self.opts.collapse and self.opts.collapse > 1:
            nodes = self._collapse(nodes)
        if self.opts.max_depth and self.opts.max_depth > 0:
            nodes = self._limit_depth(nodes)
        nodes = self._prune(nodes)
        edges = self._final_edges(nodes)
        unresolved = sorted({u for r in self.plan.resources for u in r.unresolved})
        if unresolved:
            self.warnings.append(
                "references through locals cannot be followed from plan JSON (matched by known values instead): "
                + ", ".join(unresolved[:10]) + (" …" if len(unresolved) > 10 else "")
            )
        return Graph(nodes, edges, self.warnings)

    def _place_subscriptions(self) -> None:
        subs = [n for n in self.nodes.values() if n.kind == "sub"]
        have_mgs = any(n.kind == "mg" for n in self.nodes.values())
        for s in subs:
            mg = self.sub_mg.get((s.sub_id or "").lower())
            if mg is not None:
                s.parent = mg
            elif have_mgs:
                s.parent = self.bucket("bucket:mg-unknown", "Management group (not in plan)")

    def _break_cycles(self) -> None:
        for n in list(self.nodes.values()):
            seen = {id(n)}
            p = n.parent
            while p is not None:
                if id(p) in seen:
                    n.parent = self.own_scope(n) if n.kind == "res" else None
                    break
                seen.add(id(p))
                p = p.parent

    def _children(self, nodes: list[Node]) -> dict[int, list[Node]]:
        ch: dict[int, list[Node]] = {}
        for n in nodes:
            ch.setdefault(id(self.resolve(n.parent)) if n.parent else 0, []).append(n)
        return ch

    def _collapse(self, nodes: list[Node]) -> list[Node]:
        ch = self._children(nodes)
        has_kids = {k for k, v in ch.items() if v}
        out = list(nodes)
        for pid, kids in ch.items():
            groups: dict[tuple[str, str], list[Node]] = {}
            for k in kids:
                if k.kind == "res" and id(k) not in has_kids:
                    groups.setdefault((k.rtype, k.action), []).append(k)
            for (rtype, action), members in groups.items():
                if len(members) < self.opts.collapse:
                    continue
                first = members[0]
                c = Node(f"col:{first.key}", "res", f"{len(members)}× {C.friendly_type(rtype, first.raw_type)}",
                         rtype=rtype, raw_type=first.raw_type, action=action, parent=first.parent,
                         count=len(members), placed=True)
                for m in members:
                    self.alias[id(m)] = c
                    out.remove(m)
                out.append(c)
        return out

    def _limit_depth(self, nodes: list[Node]) -> list[Node]:
        def depth(n: Node) -> int:
            d, p = 1, n.parent
            while p is not None:
                d, p = d + 1, p.parent
            return d

        out = []
        for n in nodes:
            d = depth(n)
            if d <= self.opts.max_depth:
                out.append(n)
                continue
            anc = n
            while depth(anc) > self.opts.max_depth:
                anc = anc.parent
            self.alias[id(n)] = anc
            anc.folded += n.count if n.kind == "res" else 0
        return out

    def _prune(self, nodes: list[Node]) -> list[Node]:
        """Drop empty scope boxes that have nothing to show (e.g. an RG only referenced by name)."""
        keep = set()
        endpoint = set()
        for e in self.edges.values():
            endpoint.add(id(self.resolve(e.src)))
            endpoint.add(id(self.resolve(e.dst)))
        for n in nodes:
            if n.kind == "res" or n.res is not None or id(n) in endpoint or n.folded:
                p = n
                while p is not None:
                    keep.add(id(p))
                    p = p.parent
        return [n for n in nodes if id(n) in keep]

    def _final_edges(self, nodes: list[Node]) -> list[Edge]:
        alive = {id(n) for n in nodes}
        merged: dict[tuple[int, int], Edge] = {}
        for e in self.edges.values():
            a, b = self.resolve(e.src), self.resolve(e.dst)
            if a is None or b is None or a is b or id(a) not in alive or id(b) not in alive:
                continue
            if self._related(a, b) and not (a.kind != "res" or b.kind != "res"):
                continue
            key, rkey = (id(a), id(b)), (id(b), id(a))
            if rkey in merged:
                m = merged[rkey]
                m.both = True
            else:
                m = merged.setdefault(key, Edge(a, b))
                m.both = m.both or e.both
            for lbl in e.labels:
                if lbl not in m.labels:
                    m.labels.append(lbl)
        return list(merged.values())


def build_graph(plan: Plan, opts: Options | None = None) -> Graph:
    return Builder(plan, opts).build()
