import json
import re
from pathlib import Path

import pytest

from meraform import arm
from meraform.cli import main
from meraform.flowchart import render_flowchart
from meraform.graph import Options, build_graph
from meraform.mermaid import RenderOptions, render, render_markdown
from meraform.plan import Plan

FIX = Path(__file__).parent / "fixtures"


def load(name: str) -> Plan:
    return Plan(json.loads((FIX / f"{name}.plan.json").read_text()))


def graph(name: str, **opts):
    return build_graph(load(name), Options(**opts))


def node(g, name: str):
    found = [n for n in g.nodes if n.name == name]
    assert found, f"no node named {name!r}: {[n.name for n in g.nodes]}"
    return found[0]


def ancestry(n) -> list[str]:
    out = []
    p = n.parent
    while p is not None:
        out.append(f"{p.kind}:{p.name}")
        p = p.parent
    return out


def edge(g, a: str, b: str):
    for e in g.edges:
        names = {e.src.name, e.dst.name}
        if names == {a, b}:
            return e
    return None


# -- ARM IDs ---------------------------------------------------------------------------


def test_arm_subnet():
    a = arm.parse("/subscriptions/S/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/v/subnets/s")
    assert (a.sub, a.rg, a.kind, a.type, a.name) == ("S", "rg", "resource", "microsoft.network/virtualnetworks/subnets", "s")
    assert a.parent().name == "v"
    assert a.parent().parent().kind == "rg"


def test_arm_extension_and_scopes():
    a = arm.parse("/subscriptions/S/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/sa"
                  "/providers/Microsoft.Insights/diagnosticSettings/d")
    assert a.scope.name == "sa" and a.parent().name == "sa"
    assert arm.parse("/providers/Microsoft.Management/managementGroups/mg").kind == "mg"
    assert arm.parse("/subscriptions/S").kind == "sub"
    assert arm.parse("/providers/Microsoft.Authorization/policyDefinitions/x") is None
    assert arm.parse("not an id") is None


# -- reference resolution ---------------------------------------------------------------


def test_module_output_key_selects_for_each_instance():
    plan = load("hub_spoke")
    pe = plan.by_address["azurerm_private_endpoint.blob"]
    subnets = [r.target.address for r in pe.refs if r.path == "subnet_id"]
    assert subnets == ['module.network.azurerm_subnet.this["pe"]']


def test_var_resolves_through_module_call():
    plan = load("hub_spoke")
    vnet = plan.by_address["module.network.azurerm_virtual_network.this"]
    assert [r.target.address for r in vnet.refs if r.path == "resource_group_name"] == ["azurerm_resource_group.net"]


def test_for_each_key_matching():
    plan = load("hub_spoke")
    assoc = plan.by_address['module.network.azurerm_subnet_network_security_group_association.this["app"]']
    assert [r.target.address for r in assoc.refs if r.path == "subnet_id"] == ['module.network.azurerm_subnet.this["app"]']


def test_provider_subscription_from_variable_and_constant():
    plan = load("hub_spoke")
    assert plan.provider_subscription("azurerm") == "11111111-1111-1111-1111-111111111111"
    assert plan.provider_subscription("azurerm.hub") == "22222222-2222-2222-2222-222222222222"


# -- azurerm containment & links --------------------------------------------------------


def test_azurerm_hierarchy():
    g = graph("hub_spoke")
    vm = node(g, "vm-app01")
    assert ancestry(vm)[:4] == ["res:snet-app", "res:vnet-spoke", "rg:rg-spoke-net", "sub:11111111-1111-1111-1111-111111111111"]
    assert ancestry(vm)[4:] == ["mg:Landing Zones", "mg:platform-root"]
    assert node(g, "data").parent.name == "stspokeapp"  # storage container inside its account
    assert node(g, "vnet-hub").parent.name == "rg-hub-net"
    assert ancestry(node(g, "vnet-hub"))[1:3] == ["sub:22222222-2222-2222-2222-222222222222", "mg:Connectivity"]


def test_nic_folded_into_vm():
    g = graph("hub_spoke")
    assert not [n for n in g.nodes if n.name == "nic-vm-app"]


def test_cross_rg_subnet_is_an_edge_not_containment():
    g = graph("hub_spoke")
    pe = node(g, "pe-stspokeapp-blob")
    assert pe.parent.name == "rg-spoke-app"
    e = edge(g, "pe-stspokeapp-blob", "snet-pe")
    assert e and "in subnet" in e.labels


def test_association_resources_become_edges():
    g = graph("hub_spoke")
    peering = edge(g, "vnet-spoke", "vnet-hub")
    assert peering and peering.both and "+ peering" in peering.labels
    assert "+ nsg" in edge(g, "snet-app", "nsg-spoke").labels
    assert "+ Storage Blob Data Reader" in edge(g, "id-app", "stspokeapp").labels
    assert "+ diagnostics" in edge(g, "stspokeapp", "law-spoke").labels
    assert "private link" in edge(g, "pe-stspokeapp-blob", "stspokeapp").labels
    assert not [n for n in g.nodes if "peering" in n.rtype or "association" in n.rtype]


def test_role_on_subscription_from_external_principal():
    g = graph("hub_spoke")
    e = [e for e in g.edges if e.dst.kind == "sub"]
    assert len(e) == 1 and e[0].labels == ["Reader"] and e[0].src.action == "external"


def test_hidden_and_collapsed():
    g = graph("hub_spoke")
    names = {n.name for n in g.nodes}
    assert "vm-password" not in names and "nodelete" not in names  # secret + lock hidden
    assert not [n for n in g.nodes if n.rtype.startswith("random_")]
    keys = node(g, "6× key vault key")
    assert keys.parent.name == "kv-spoke-app"
    g2 = graph("hub_spoke", collapse=0)
    assert len([n for n in g2.nodes if n.rtype == "azurerm_key_vault_key"]) == 6
    g3 = graph("hub_spoke", show_all=True)
    assert "vm-password" in {n.name for n in g3.nodes}


def test_actions():
    g = graph("hub_spoke")
    assert node(g, "vm-app01").action == "replace"
    assert node(g, "pip-legacy").action == "delete"
    assert node(g, "kv-spoke-app").action == "update"
    assert node(g, "vnet-hub").action == "external"


def test_max_depth_folds_into_ancestor():
    g = graph("hub_spoke", max_depth=4)
    rg = node(g, "rg-spoke-app")
    assert rg.folded > 0
    assert not [n for n in g.nodes if n.name == "vm-app01"]


def test_config_names_subscriptions_and_places_them():
    g = graph("hub_spoke", subscriptions={"22222222-2222-2222-2222-222222222222": {"name": "Hub"}})
    assert node(g, "Hub").kind == "sub"


# -- azapi -----------------------------------------------------------------------------


def test_azapi_hierarchy_and_edges():
    g = graph("azapi")
    pe = node(g, "pe-kv-corp")
    assert ancestry(pe)[:4] == ["res:snet-pe", "res:vnet-corp", "rg:rg-corp-app", "sub:33333333-3333-3333-3333-333333333333"]
    assert ancestry(pe)[4:] == ["mg:Corp", "mg:landingzones"]
    assert edge(g, "vnet-corp", "vnet-hub").both
    assert "+ role" in edge(g, "id-corp", "kv-corp").labels
    assert "+ diagnostics" in edge(g, "kv-corp", "law-central").labels
    assert edge(g, "snet-pe", "nsg-corp")
    names = {n.name for n in g.nodes}
    assert "lock" not in names and "corp-to-hub" not in names and "ra-kv" not in names


# -- rendering -------------------------------------------------------------------------

_DECL = re.compile(r"^\s*(group|service) (\w+)\(([\w:-]+)\)(\[.*\])( in (\w+))?$")
_EDGE = re.compile(r"^\s*(\w+)(\{group\})?:([LRTB]) <?-(\[[^\]]*\])?-> ([LRTB]):(\w+)(\{group\})?$")


def check_syntax(text: str, compat: bool = False) -> None:
    lines = text.strip().splitlines()
    assert lines[0] == "architecture-beta"
    declared, groups = set(), set()
    for line in lines[1:]:
        if not line.strip():
            continue
        m = _DECL.match(line)
        if m:
            assert m.group(2) not in declared, f"duplicate id {m.group(2)}"
            declared.add(m.group(2))
            if m.group(1) == "group":
                groups.add(m.group(2))
            if m.group(6):
                assert m.group(6) in groups, f"parent {m.group(6)} not a group"
            if compat:
                assert re.fullmatch(r"\[[\w ]+\]", m.group(4)), line
            continue
        m = _EDGE.match(line)
        assert m, f"unparseable line: {line!r}"
        assert m.group(1) in declared and m.group(6) in declared
        assert m.group(1) not in groups and m.group(6) not in groups, "edges must join services"
        if compat and m.group(4):
            assert re.fullmatch(r"\[[\w ]+\]", m.group(4)), line


@pytest.mark.parametrize("name", ["hub_spoke", "azapi"])
@pytest.mark.parametrize("compat", [False, True])
@pytest.mark.parametrize("group_edges", [False, True])
def test_render_syntax(name, compat, group_edges):
    check_syntax(render(graph(name), RenderOptions(compat=compat, group_edges=group_edges)), compat)


@pytest.mark.parametrize("name", ["hub_spoke", "azapi"])
def test_render_matches_snapshot(name):
    got = render(graph(name))
    snap = FIX / f"{name}.mmd"
    if not snap.exists():  # pragma: no cover - first run writes the snapshot
        snap.write_text(got)
    assert got == snap.read_text()


def test_render_options():
    g = graph("hub_spoke")
    plain = render(g, RenderOptions(actions=False, edge_labels=False, types=False))
    assert "[+]" not in plain and "-[" not in plain and "(vnet)" not in plain
    assert ":R -[\"identity\"]-> L:" in render(g, RenderOptions(direction="LR"))
    md = render_markdown(g, RenderOptions(format="architecture"), title="Plan")
    assert md.startswith("### Plan\n\n```mermaid\narchitecture-beta") and "`[+]` create" in md
    md = render_markdown(g, RenderOptions(), title="Plan")
    assert md.startswith("### Plan\n\n```mermaid\nflowchart TB") and "Green = create" in md


_FC_NODE = re.compile(r'^\s*(\w+)(\(\[|\[)"[^"]*"(\]\)|\])$')
_FC_SUB = re.compile(r'^\s*subgraph (\w+)\["[^"]*"\]$')
_FC_EDGE = re.compile(r'^\s*(\w+) (<?-->|<?-\.->)(\|"[^"]*"\|)? (\w+)$')


def check_flowchart(text: str) -> None:
    lines = text.strip().splitlines()
    assert lines[0] in ("flowchart TB", "flowchart LR")
    declared, depth = set(), 0
    for line in lines[1:]:
        s = line.strip()
        if not s or s.startswith(("classDef ", "class ", "style ")):
            continue
        if s == "end":
            depth -= 1
            assert depth >= 0
            continue
        m = _FC_SUB.match(line) or _FC_NODE.match(line)
        if m:
            assert m.group(1) not in declared, f"duplicate id {m.group(1)}"
            declared.add(m.group(1))
            depth += line.lstrip().startswith("subgraph ")
            continue
        m = _FC_EDGE.match(line)
        assert m, f"unparseable line: {line!r}"
        assert m.group(1) in declared and m.group(4) in declared
    assert depth == 0


@pytest.mark.parametrize("name", ["hub_spoke", "azapi"])
def test_flowchart_syntax_and_snapshot(name):
    got = render_flowchart(graph(name))
    check_flowchart(got)
    check_flowchart(render_flowchart(graph(name), RenderOptions(direction="LR", compat=True)))
    snap = FIX / f"{name}.flowchart.mmd"
    if not snap.exists():  # pragma: no cover - first run writes the snapshot
        snap.write_text(got)
    assert got == snap.read_text()


def test_flowchart_marks_actions():
    text = render_flowchart(graph("hub_spoke"))
    assert re.search(r"class [\w,]*res_vm_app01[\w,]* replace", text)
    assert re.search(r"class [\w,]*res_vnet_hub[\w,]* external", text)
    assert "-.->" in text or "<-.->" in text  # links to things outside the plan are dotted


def test_empty_plan_renders_placeholder():
    text = render(build_graph(Plan({"format_version": "1.2"})))
    check_syntax(text)
    assert "No Azure resources" in text


def test_cli(tmp_path, capsys):
    out = tmp_path / "d.md"
    assert main([str(FIX / "azapi.plan.json"), "--markdown", "-o", str(out), "-q"]) == 0
    assert out.read_text().startswith("```mermaid\nflowchart")
    assert main([str(FIX / "azapi.plan.json"), "--format", "architecture", "-o", str(out), "-q"]) == 0
    assert out.read_text().startswith("architecture-beta")
    assert main([str(tmp_path / "missing.json")]) == 2
