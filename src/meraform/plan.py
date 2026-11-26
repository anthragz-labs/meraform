"""Loading `terraform show -json` plan output and resolving configuration references."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

_INDEX_RE = re.compile(r"\[[^\]]*\]")
_REF_TOKEN_RE = re.compile(r'([^.\[\]]+)|\[("(?:[^"\\]|\\.)*"|[^\]]*)\]')

ACTION_MAP = {
    ("no-op",): "noop",
    ("create",): "create",
    ("read",): "read",
    ("update",): "update",
    ("delete",): "delete",
    ("forget",): "delete",
    ("delete", "create"): "replace",
    ("create", "delete"): "replace",
}


@dataclass
class Ref:
    """One resolved reference: `attr` of this resource points at `attr` of `target`."""

    path: str  # attribute path in the source, e.g. "ip_configuration.subnet_id"
    target: Resource
    target_attr: str | None  # e.g. "id", "name", "identity" (None = whole object)


@dataclass
class Resource:
    address: str
    mode: str  # managed | data
    type: str
    name: str
    index: Any
    module: str  # module instance address, "" for root
    config_addr: str
    provider: str  # short provider name: azurerm, azapi, azuread, ...
    provider_key: str | None
    action: str
    values: dict
    refs: list[Ref] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)  # e.g. "local.x" references we can't follow
    config_paths: set[str] | None = None  # attribute paths set in configuration (None = unknown)

    def configured(self, path: str) -> bool:
        """Was this attribute set in configuration (as opposed to computed by the provider)?"""
        if self.mode == "data" or self.config_paths is None:
            return True
        return any(path == c or path.startswith(c + ".") for c in self.config_paths)

    @property
    def is_data(self) -> bool:
        return self.mode == "data"

    @property
    def display_name(self) -> str:
        n = self.values.get("name")
        if isinstance(n, str) and n:
            return n
        if self.index is not None:
            return f"{self.name}[{self.index}]"
        return self.name

    def __hash__(self) -> int:
        return hash(self.address)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Resource) and other.address == self.address


@dataclass
class _ConfigResource:
    module_path: tuple[str, ...]
    provider_key: str | None
    expressions: dict


class PlanError(Exception):
    pass


def load_plan_file(path: str, terraform_bin: str = "terraform", chdir: str | None = None) -> dict:
    """Load plan JSON, or convert a binary plan file with `terraform show -json`."""
    raw = Path(path).read_bytes() if path != "-" else None
    if raw is None:
        import sys

        raw = sys.stdin.buffer.read()
    head = raw.lstrip()[:1]
    if head == b"{":
        return json.loads(raw)
    if path == "-":
        raise PlanError("stdin must be plan JSON (terraform show -json tfplan)")
    tf = shutil.which(terraform_bin)
    if not tf:
        raise PlanError(f"{path} is not JSON and '{terraform_bin}' was not found to convert it")
    plan_path = str(Path(path).resolve())
    proc = subprocess.run(
        [tf, "show", "-json", "-no-color", plan_path], capture_output=True, text=True, cwd=chdir or None
    )
    if proc.returncode != 0:
        raise PlanError(f"terraform show -json failed:\n{proc.stderr.strip()}")
    return json.loads(proc.stdout)


def _short_provider(provider_name: str | None, rtype: str) -> str:
    if provider_name:
        return provider_name.rstrip("/").split("/")[-1]
    return rtype.split("_", 1)[0]


def _module_path_of(module_address: str) -> tuple[str, ...]:
    """'module.a["x"].module.b' -> ('a', 'b')"""
    if not module_address:
        return ()
    cleaned = _INDEX_RE.sub("", module_address)
    parts = cleaned.split(".")
    return tuple(parts[i + 1] for i in range(0, len(parts) - 1, 2) if parts[i] == "module")


def _config_addr(module_path: tuple[str, ...], mode: str, rtype: str, name: str) -> str:
    prefix = "".join(f"module.{p}." for p in module_path)
    return f"{prefix}{'data.' if mode == 'data' else ''}{rtype}.{name}"


def _tokens(ref: str) -> list[tuple[str, bool]]:
    """Split a reference into (token, is_index) pairs."""
    out = []
    for m in _REF_TOKEN_RE.finditer(ref):
        if m.group(1) is not None:
            out.append((m.group(1), False))
        else:
            idx = m.group(2)
            if idx.startswith('"') and idx.endswith('"'):
                idx = json.loads(idx)
            out.append((idx, True))
    return out


def _walk_expressions(expr: Any, path: str = "") -> Iterator[tuple[str, list[str]]]:
    """Yield (attribute path, references) for every expression in a config block."""
    if isinstance(expr, dict):
        if "references" in expr and isinstance(expr["references"], list):
            yield path, expr["references"]
            return
        if "constant_value" in expr:
            return
        for k, v in expr.items():
            yield from _walk_expressions(v, f"{path}.{k}" if path else k)
    elif isinstance(expr, list):
        for v in expr:
            yield from _walk_expressions(v, path)


def _all_paths(expr: Any, path: str = "") -> Iterator[str]:
    if isinstance(expr, dict):
        if "references" in expr or "constant_value" in expr:
            yield path
            return
        for k, v in expr.items():
            yield from _all_paths(v, f"{path}.{k}" if path else k)
    elif isinstance(expr, list):
        for v in expr:
            yield from _all_paths(v, path)


def _most_specific(refs: list[str]) -> list[str]:
    """Terraform lists 'a.b["k"].id', 'a.b["k"]' and 'a.b'; keep only the most specific ones."""
    out = []
    for r in refs:
        if any(o != r and (o.startswith(r + ".") or o.startswith(r + "[")) for o in refs):
            continue
        out.append(r)
    return out


def _modules_related(a: str, b: str) -> bool:
    if a == b or not a or not b:
        return True
    return a.startswith(b + ".") or b.startswith(a + ".")


class Plan:
    """A parsed plan: resources (managed + data) with resolved cross-references."""

    def __init__(self, data: dict):
        self.data = data
        self.variables = {k: v.get("value") for k, v in (data.get("variables") or {}).items()}
        self.provider_config: dict = (data.get("configuration") or {}).get("provider_config") or {}
        self._cfg: dict[str, _ConfigResource] = {}
        self._calls: dict[tuple[str, ...], dict] = {}
        self._walk_config((data.get("configuration") or {}).get("root_module") or {}, ())
        self.resources: list[Resource] = []
        self.by_address: dict[str, Resource] = {}
        self._by_config: dict[str, list[Resource]] = {}
        self._load_resources()
        for r in self.resources:
            self._resolve_refs(r)

    # -- configuration -------------------------------------------------------------

    def _walk_config(self, mod: dict, path: tuple[str, ...]) -> None:
        for r in mod.get("resources") or []:
            addr = _config_addr(path, r.get("mode", "managed"), r["type"], r["name"])
            self._cfg[addr] = _ConfigResource(path, r.get("provider_config_key"), r.get("expressions") or {})
        for name, call in (mod.get("module_calls") or {}).items():
            self._calls[path + (name,)] = call
            self._walk_config(call.get("module") or {}, path + (name,))

    # -- resources -----------------------------------------------------------------

    def _add(self, r: Resource) -> None:
        if r.address in self.by_address:
            return
        self.resources.append(r)
        self.by_address[r.address] = r
        self._by_config.setdefault(r.config_addr, []).append(r)

    def _make(self, rc: dict, action: str, values: dict | None) -> Resource:
        module = rc.get("module_address") or ""
        mpath = _module_path_of(module)
        mode = rc.get("mode", "managed")
        caddr = _config_addr(mpath, mode, rc["type"], rc["name"])
        cfg = self._cfg.get(caddr)
        return Resource(
            address=rc["address"],
            mode=mode,
            type=rc["type"],
            name=rc["name"],
            index=rc.get("index"),
            module=module,
            config_addr=caddr,
            provider=_short_provider(rc.get("provider_name"), rc["type"]),
            provider_key=cfg.provider_key if cfg else None,
            action=action,
            values=values or {},
        )

    def _load_resources(self) -> None:
        for rc in self.data.get("resource_changes") or []:
            ch = rc.get("change") or {}
            actions = tuple(ch.get("actions") or ["no-op"])
            action = ACTION_MAP.get(actions, "update")
            values = ch.get("after") if ch.get("after") is not None else ch.get("before")
            if rc.get("mode") == "data":
                action = "read"
            self._add(self._make(rc, action, values if isinstance(values, dict) else {}))

        def walk_state(mod: dict, default_action: str) -> None:
            for r in mod.get("resources") or []:
                rc = dict(r)
                rc.setdefault("module_address", mod.get("address", ""))
                self._add(self._make(rc, "read" if r.get("mode") == "data" else default_action, r.get("values")))
            for child in mod.get("child_modules") or []:
                walk_state(child, default_action)

        # data sources read during planning live only in prior_state
        prior = ((self.data.get("prior_state") or {}).get("values") or {}).get("root_module") or {}
        walk_state(prior, "noop")
        planned = ((self.data.get("planned_values") or {}).get("root_module")) or {}
        walk_state(planned, "noop")

    # -- references ----------------------------------------------------------------

    def _resolve_ref(self, path: tuple[str, ...], ref: str, depth: int = 0) -> list[tuple[str, Any, str | None]]:
        """Resolve a reference string in module `path` to (config_addr, index, attr) triples."""
        if depth > 12:
            return []
        toks = _tokens(ref)
        if not toks or toks[0][1]:
            return []
        head = toks[0][0]
        names = [t for t, is_idx in toks if not is_idx]
        if head == "var":
            if not path or len(names) < 2:
                return []
            call = self._calls.get(path) or {}
            expr = (call.get("expressions") or {}).get(names[1])
            out = []
            for _, refs in _walk_expressions(expr or {}):
                for r2 in refs:
                    out += self._resolve_ref(path[:-1], r2, depth + 1)
            return out
        if head == "module":
            if len(names) < 3:
                return []
            child = path + (names[1],)
            call = self._calls.get(child) or {}
            outputs = (call.get("module") or {}).get("outputs") or {}
            expr = (outputs.get(names[2]) or {}).get("expression")
            # module.x.out["key"]: the key usually selects a for_each instance behind the output
            key_hint = None
            seen_out = False
            for tok, is_idx in toks[1:]:
                if not is_idx and tok == names[2]:
                    seen_out = True
                elif seen_out and is_idx:
                    key_hint = tok
                    break
            out = []
            for _, refs in _walk_expressions(expr or {}):
                for r2 in _most_specific(refs):
                    for caddr, index, attr in self._resolve_ref(child, r2, depth + 1):
                        out.append((caddr, index if index is not None else key_hint, attr))
            return out
        if head in ("local", "each", "count", "path", "terraform", "self"):
            return []
        mode = "managed"
        if head == "data":
            mode = "data"
            toks = toks[1:]
        # TYPE NAME [index] [attr]
        if len(toks) < 2 or toks[0][1] or toks[1][1]:
            return []
        rtype, rname = toks[0][0], toks[1][0]
        rest = toks[2:]
        index = None
        if rest and rest[0][1]:
            index = rest[0][0]
            rest = rest[1:]
        attr = rest[0][0] if rest and not rest[0][1] else None
        return [(_config_addr(path, mode, rtype, rname), index, attr)]

    def _resolve_refs(self, r: Resource) -> None:
        cfg = self._cfg.get(r.config_addr)
        if not cfg:
            return
        r.config_paths = set(_all_paths(cfg.expressions))
        seen: dict[tuple[str, str, str | None], Ref] = {}
        for attr_path, refs in _walk_expressions(cfg.expressions):
            for ref in _most_specific(refs):
                if ref.startswith("local."):
                    r.unresolved.append(ref)
                for caddr, index, tattr in self._resolve_ref(cfg.module_path, ref):
                    for t in self._instances(r, caddr, index):
                        if t is r:
                            continue
                        key = (attr_path, t.address, tattr)
                        if key in seen:
                            continue
                        # drop bare "x.y" refs when "x.y.attr" exists for the same path
                        if tattr is None and any(k[0] == attr_path and k[1] == t.address for k in seen):
                            continue
                        if tattr is not None:
                            seen.pop((attr_path, t.address, None), None)
                        seen[key] = Ref(attr_path, t, tattr)
        r.refs = list(seen.values())

    def _instances(self, src: Resource, caddr: str, index: Any) -> list[Resource]:
        cands = self._by_config.get(caddr) or []
        if index is not None:
            cands = [c for c in cands if str(c.index) == str(index)] or cands
        if len(cands) > 1:
            related = [c for c in cands if _modules_related(c.module, src.module)]
            if related:
                cands = related
        if len(cands) > 1 and src.index is not None:
            same_key = [c for c in cands if str(c.index) == str(src.index)]
            if same_key:
                cands = same_key
        return cands

    # -- providers -----------------------------------------------------------------

    def provider_subscription(self, key: str | None) -> str | None:
        """subscription_id configured on a provider block, if statically known."""
        pc = self._provider_cfg(key)
        if not pc:
            return None
        expr = (pc.get("expressions") or {}).get("subscription_id")
        if not isinstance(expr, dict):
            return None
        if isinstance(expr.get("constant_value"), str):
            return expr["constant_value"]
        for ref in expr.get("references") or []:
            if ref.startswith("var.") and not pc.get("module_address"):
                v = self.variables.get(ref.split(".", 2)[1])
                if isinstance(v, str) and v:
                    return v
        return None

    def _provider_cfg(self, key: str | None) -> dict | None:
        if not key:
            return None
        if key in self.provider_config:
            return self.provider_config[key]
        tail = key.split(":")[-1]
        return self.provider_config.get(tail)

    def provider_alias_label(self, key: str | None) -> str | None:
        pc = self._provider_cfg(key)
        if pc and pc.get("alias"):
            return f"{pc.get('name', '')}.{pc['alias']}"
        return None
