"""Azure Resource Manager ID parsing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator


@dataclass(frozen=True)
class ChainItem:
    type: str  # full ARM type, lower-case, e.g. "microsoft.network/virtualnetworks/subnets"
    name: str
    raw: str  # ID string up to and including this item
    type_raw: str = ""  # type as written, e.g. "Microsoft.Network/virtualNetworks/subnets"


@dataclass(frozen=True)
class ArmId:
    raw: str
    mg: str | None = None
    sub: str | None = None
    rg: str | None = None
    chain: tuple[ChainItem, ...] = ()
    scope: ArmId | None = None  # set for extension resources (…/providers/X/y/z on top of a resource)

    @property
    def key(self) -> str:
        return normalize(self.raw)

    @property
    def kind(self) -> str:
        if self.chain:
            return "resource"
        if self.rg:
            return "rg"
        if self.sub:
            return "sub"
        return "mg"

    @property
    def type(self) -> str | None:
        return self.chain[-1].type if self.chain else None

    @property
    def type_raw(self) -> str | None:
        return self.chain[-1].type_raw if self.chain else None

    @property
    def name(self) -> str | None:
        if self.chain:
            return self.chain[-1].name
        return self.rg or self.sub or self.mg

    def parent(self) -> ArmId | None:
        if len(self.chain) > 1:
            return parse(self.chain[-2].raw)
        if self.chain:
            if self.scope is not None:
                return self.scope
            if self.rg:
                return parse(f"/subscriptions/{self.sub}/resourceGroups/{self.rg}")
            if self.sub:
                return parse(f"/subscriptions/{self.sub}")
            if self.mg:
                return parse(f"/providers/Microsoft.Management/managementGroups/{self.mg}")
            return None
        if self.rg:
            return parse(f"/subscriptions/{self.sub}")
        return None

    def ancestors(self) -> Iterator[ArmId]:
        p = self.parent()
        while p is not None:
            yield p
            p = p.parent()


def normalize(s: str) -> str:
    return s.strip().rstrip("/").lower()


def parse(value: Any) -> ArmId | None:
    """Parse an ARM resource / scope ID. Returns None for anything that isn't one."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s.startswith("/") or len(s) > 2048 or " " in s:
        return None
    segs = s.strip("/").split("/")
    if len(segs) < 2 or any(seg == "" for seg in segs):
        return None
    mg = sub = rg = None
    i = 0
    low0 = segs[0].lower()
    if low0 == "subscriptions":
        sub = segs[1]
        i = 2
        if i < len(segs) and segs[i].lower() == "resourcegroups":
            if i + 1 >= len(segs):
                return None
            rg = segs[i + 1]
            i += 2
    elif (
        low0 == "providers"
        and len(segs) >= 4
        and segs[1].lower() == "microsoft.management"
        and segs[2].lower() == "managementgroups"
    ):
        mg = segs[3]
        i = 4
    else:
        return None

    chain: list[ChainItem] = []
    scope: ArmId | None = None
    while i < len(segs):
        if segs[i].lower() != "providers" or i + 3 >= len(segs):
            # malformed tail, e.g. a trailing collection name: ignore it
            break
        if chain:
            # extension resource: everything before this is its scope
            scope = parse("/" + "/".join(segs[:i]))
            chain = []
        typ = f"{segs[i + 1]}/{segs[i + 2]}"
        i += 4
        chain.append(ChainItem(typ.lower(), segs[i - 1], "/" + "/".join(segs[:i]), typ))
        while i + 1 < len(segs) and segs[i].lower() != "providers":
            typ = f"{typ}/{segs[i]}"
            i += 2
            chain.append(ChainItem(typ.lower(), segs[i - 1], "/" + "/".join(segs[:i]), typ))
        if i < len(segs) and segs[i].lower() != "providers":
            break

    if scope is not None:
        mg, sub, rg = scope.mg, scope.sub, scope.rg
    return ArmId(raw=s, mg=mg, sub=sub, rg=rg, chain=tuple(chain), scope=scope)


def find_ids(value: Any, path: str = "") -> Iterator[tuple[str, ArmId]]:
    """Yield (attribute path, ArmId) for every ARM ID string nested in a value."""
    if isinstance(value, str):
        a = parse(value)
        if a is not None:
            yield path, a
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from find_ids(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list):
        for v in value:
            yield from find_ids(v, path)
