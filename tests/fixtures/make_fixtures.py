"""Generate synthetic plan JSON fixtures in `terraform show -json` format.

These mirror the structure Terraform emits (resource_changes, prior_state for data
sources, configuration with module_calls / outputs / references). Regenerate with:

    python tests/fixtures/make_fixtures.py
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).parent
SPOKE = "11111111-1111-1111-1111-111111111111"
HUB = "22222222-2222-2222-2222-222222222222"
AZAPI_SUB = "33333333-3333-3333-3333-333333333333"
EXT_PRINCIPAL = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

ACTIONS = {
    "create": ["create"],
    "update": ["update"],
    "delete": ["delete"],
    "replace": ["delete", "create"],
    "noop": ["no-op"],
    "read": ["read"],
}


def ref(*refs: str) -> dict:
    """Expand 'a.b.attr' into the full list Terraform emits ('a.b.attr', 'a.b')."""
    out: list[str] = []
    for r in refs:
        out.append(r)
        parts = r.split(".")
        if parts[0] in ("var", "local"):
            continue
        if parts[0] == "module":
            base = ".".join(parts[:2])
        elif parts[0] == "data":
            base = ".".join(parts[:3])
        else:
            base = ".".join(parts[:2])
        if base != r:
            out.append(base)
        if "[" in base:
            out.append(base.split("[")[0])
    return {"references": out}


def const(v) -> dict:
    return {"constant_value": v}


class PlanBuilder:
    def __init__(self) -> None:
        self.changes: list[dict] = []
        self.prior: dict = {"resources": [], "child_modules": []}
        self.root: dict = {"resources": [], "module_calls": {}}
        self.provider_config: dict = {}
        self.variables: dict = {}
        self._cfg_seen: set[str] = set()

    def provider(self, key: str, expressions: dict | None = None, alias: str | None = None) -> None:
        name = key.split(".")[0]
        pc = {"name": name, "full_name": f"registry.terraform.io/{'azure' if name == 'azapi' else 'hashicorp'}/{name}"}
        if alias:
            pc["alias"] = alias
        if expressions:
            pc["expressions"] = expressions
        self.provider_config[key] = pc

    def module(self, path: tuple[str, ...], call_expressions: dict | None = None, outputs: dict | None = None) -> None:
        mod = self.root
        for p in path:
            mod = mod.setdefault("module_calls", {}).setdefault(
                p, {"source": f"./modules/{p}", "expressions": {}, "module": {"resources": [], "module_calls": {}, "outputs": {}}}
            )
            if p == path[-1]:
                mod["expressions"].update(call_expressions or {})
                mod["module"]["outputs"].update({k: {"expression": v} for k, v in (outputs or {}).items()})
            mod = mod["module"]

    def _mod_cfg(self, path: tuple[str, ...]) -> dict:
        mod = self.root
        for p in path:
            mod = mod["module_calls"][p]["module"]
        return mod

    def res(self, rtype: str, name: str, values: dict, action: str = "create", expressions: dict | None = None,
            provider_key: str | None = None, module: tuple[tuple[str, str | None], ...] = (), index=None,
            mode: str = "managed") -> None:
        provider = rtype.split("_")[0]
        provider_key = provider_key or provider
        mod_addr = ".".join(f"module.{m}" + (f'["{k}"]' if k else "") for m, k in module)
        idx = "" if index is None else (f'["{index}"]' if isinstance(index, str) else f"[{index}]")
        local = f"{'data.' if mode == 'data' else ''}{rtype}.{name}"
        address = f"{mod_addr + '.' if mod_addr else ''}{local}{idx}"
        full_provider = f"registry.terraform.io/{'azure' if provider == 'azapi' else 'hashicorp'}/{provider}"
        path = tuple(m for m, _ in module)
        cfg_key = f"{'.'.join(path)}|{local}"
        if cfg_key not in self._cfg_seen:
            self._cfg_seen.add(cfg_key)
            self._mod_cfg(path)["resources"].append({
                "address": local, "mode": mode, "type": rtype, "name": name,
                "provider_config_key": provider_key, "expressions": expressions or {}, "schema_version": 0,
            })
        entry = {"address": address, "mode": mode, "type": rtype, "name": name, "provider_name": full_provider}
        if mod_addr:
            entry["module_address"] = mod_addr
        if index is not None:
            entry["index"] = index
        if mode == "data":
            self.prior["resources"].append({**entry, "values": values, "schema_version": 0})
            return
        before = None if action == "create" else values
        after = None if action == "delete" else values
        self.changes.append({**entry, "change": {"actions": ACTIONS[action], "before": before, "after": after,
                                                 "after_unknown": {}}})

    def build(self) -> dict:
        return {
            "format_version": "1.2",
            "terraform_version": "1.9.8",
            "variables": self.variables,
            "planned_values": {"root_module": {}},
            "resource_changes": self.changes,
            "prior_state": {"format_version": "1.0", "values": {"root_module": self.prior}},
            "configuration": {"provider_config": self.provider_config, "root_module": self.root},
        }


def rg_id(sub: str, rg: str) -> str:
    return f"/subscriptions/{sub}/resourceGroups/{rg}"


def hub_spoke() -> dict:
    b = PlanBuilder()
    b.variables = {"spoke_subscription_id": {"value": SPOKE}}
    b.provider("azurerm", {"subscription_id": ref("var.spoke_subscription_id")})
    b.provider("azurerm.hub", {"subscription_id": const(HUB)}, alias="hub")

    b.res("azurerm_client_config", "current", {"subscription_id": SPOKE, "tenant_id": "t"}, mode="data")

    # management groups
    b.res("azurerm_management_group", "landingzones", {"name": "landingzones", "display_name": "Landing Zones",
          "parent_management_group_id": "/providers/Microsoft.Management/managementGroups/platform-root"},
          expressions={"name": const("landingzones"), "display_name": const("Landing Zones"),
                       "parent_management_group_id": const("/providers/Microsoft.Management/managementGroups/platform-root")})
    b.res("azurerm_management_group", "connectivity", {"name": "connectivity", "display_name": "Connectivity",
          "parent_management_group_id": None, "subscription_ids": [HUB]},
          expressions={"name": const("connectivity"), "parent_management_group_id": ref("azurerm_management_group.landingzones.id"),
                       "subscription_ids": const([HUB])})
    b.res("azurerm_management_group_subscription_association", "spoke",
          {"management_group_id": None, "subscription_id": f"/subscriptions/{SPOKE}"},
          expressions={"management_group_id": ref("azurerm_management_group.landingzones.id"),
                       "subscription_id": ref("data.azurerm_client_config.current.subscription_id")})

    # existing hub resources (other subscription)
    hub_vnet = f"{rg_id(HUB, 'rg-hub-net')}/providers/Microsoft.Network/virtualNetworks/vnet-hub"
    b.res("azurerm_virtual_network", "hub", {"id": hub_vnet, "name": "vnet-hub", "resource_group_name": "rg-hub-net"},
          mode="data", provider_key="azurerm.hub", expressions={"name": const("vnet-hub")})
    dns = f"{rg_id(HUB, 'rg-hub-dns')}/providers/Microsoft.Network/privateDnsZones/privatelink.blob.core.windows.net"
    b.res("azurerm_private_dns_zone", "blob", {"id": dns, "name": "privatelink.blob.core.windows.net",
          "resource_group_name": "rg-hub-dns"}, mode="data", provider_key="azurerm.hub")

    b.res("random_string", "suffix", {"length": 6})

    # resource groups
    b.res("azurerm_resource_group", "net", {"name": "rg-spoke-net", "location": "westeurope"},
          expressions={"name": const("rg-spoke-net")})
    b.res("azurerm_resource_group", "app", {"name": "rg-spoke-app", "location": "westeurope"},
          expressions={"name": const("rg-spoke-app")})

    # network module
    net = (("network", None),)
    b.module(("network",),
             call_expressions={"resource_group_name": ref("azurerm_resource_group.net.name")},
             outputs={"vnet_id": ref("azurerm_virtual_network.this.id"),
                      "vnet_name": ref("azurerm_virtual_network.this.name"),
                      "subnet_ids": ref("azurerm_subnet.this")})
    b.res("azurerm_virtual_network", "this", {"name": "vnet-spoke", "resource_group_name": "rg-spoke-net",
          "address_space": ["10.1.0.0/16"]}, module=net,
          expressions={"name": const("vnet-spoke"), "resource_group_name": ref("var.resource_group_name")})
    b.res("azurerm_network_security_group", "this", {"name": "nsg-spoke", "resource_group_name": "rg-spoke-net"},
          module=net, expressions={"resource_group_name": ref("var.resource_group_name")})
    for key in ("app", "pe"):
        b.res("azurerm_subnet", "this", {"name": f"snet-{key}", "resource_group_name": "rg-spoke-net",
              "virtual_network_name": "vnet-spoke"}, module=net, index=key,
              expressions={"name": ref("each.key"), "resource_group_name": ref("var.resource_group_name"),
                           "virtual_network_name": ref("azurerm_virtual_network.this.name")})
        b.res("azurerm_subnet_network_security_group_association", "this", {"subnet_id": None,
              "network_security_group_id": None}, module=net, index=key,
              expressions={"subnet_id": ref('azurerm_subnet.this[each.key].id'),
                           "network_security_group_id": ref("azurerm_network_security_group.this.id")})

    # peering both ways
    b.res("azurerm_virtual_network_peering", "spoke_to_hub", {"name": "spoke-to-hub", "resource_group_name": "rg-spoke-net",
          "virtual_network_name": "vnet-spoke", "remote_virtual_network_id": hub_vnet},
          expressions={"virtual_network_name": ref("module.network.vnet_name"),
                       "remote_virtual_network_id": ref("data.azurerm_virtual_network.hub.id")})
    b.res("azurerm_virtual_network_peering", "hub_to_spoke", {"name": "hub-to-spoke", "resource_group_name": "rg-hub-net",
          "virtual_network_name": "vnet-hub", "remote_virtual_network_id": None}, provider_key="azurerm.hub",
          expressions={"virtual_network_name": ref("data.azurerm_virtual_network.hub.name"),
                       "remote_virtual_network_id": ref("module.network.vnet_id")})

    # compute
    b.res("azurerm_user_assigned_identity", "app", {"name": "id-app", "resource_group_name": "rg-spoke-app"},
          expressions={"resource_group_name": ref("azurerm_resource_group.app.name")})
    b.res("azurerm_network_interface", "vm", {"name": "nic-vm-app", "resource_group_name": "rg-spoke-net",
          "ip_configuration": [{"name": "ipconfig", "subnet_id": None}]},
          expressions={"resource_group_name": ref("azurerm_resource_group.net.name"),
                       "ip_configuration": [{"subnet_id": ref('module.network.subnet_ids["app"]', "module.network.subnet_ids")}]})
    b.res("azurerm_linux_virtual_machine", "app", {"name": "vm-app01", "resource_group_name": "rg-spoke-net",
          "network_interface_ids": [None], "identity": [{"type": "UserAssigned", "identity_ids": [None]}]},
          action="replace",
          expressions={"resource_group_name": ref("azurerm_resource_group.net.name"),
                       "network_interface_ids": ref("azurerm_network_interface.vm.id"),
                       "identity": [{"identity_ids": ref("azurerm_user_assigned_identity.app.id")}]})
    b.res("azurerm_public_ip", "legacy", {"id": f"{rg_id(SPOKE, 'rg-spoke-net')}/providers/Microsoft.Network/publicIPAddresses/pip-legacy",
          "name": "pip-legacy", "resource_group_name": "rg-spoke-net"}, action="delete",
          expressions={"resource_group_name": const("rg-spoke-net")})

    # data
    b.res("azurerm_storage_account", "app", {"name": "stspokeapp", "resource_group_name": "rg-spoke-app"},
          expressions={"resource_group_name": ref("azurerm_resource_group.app.name"), "name": ref("random_string.suffix.result")})
    b.res("azurerm_storage_container", "data", {"name": "data", "storage_account_id": None},
          expressions={"storage_account_id": ref("azurerm_storage_account.app.id")})
    b.res("azurerm_private_endpoint", "blob", {"name": "pe-stspokeapp-blob", "resource_group_name": "rg-spoke-app",
          "subnet_id": None, "private_service_connection": [{"private_connection_resource_id": None}],
          "private_dns_zone_group": [{"private_dns_zone_ids": [dns]}]},
          expressions={"resource_group_name": ref("azurerm_resource_group.app.name"),
                       "subnet_id": ref('module.network.subnet_ids["pe"]', "module.network.subnet_ids"),
                       "private_service_connection": [{"private_connection_resource_id": ref("azurerm_storage_account.app.id")}],
                       "private_dns_zone_group": [{"private_dns_zone_ids": ref("data.azurerm_private_dns_zone.blob.id")}]})
    b.res("azurerm_key_vault", "app", {"name": "kv-spoke-app", "resource_group_name": "rg-spoke-app"},
          action="update", expressions={"resource_group_name": ref("azurerm_resource_group.app.name")})
    for i in range(6):
        b.res("azurerm_key_vault_key", "cmk", {"name": f"cmk-{i}", "key_vault_id": None}, index=i,
              expressions={"key_vault_id": ref("azurerm_key_vault.app.id")})
    b.res("azurerm_key_vault_secret", "pwd", {"name": "vm-password"}, expressions={"key_vault_id": ref("azurerm_key_vault.app.id")})

    # rbac + monitoring
    b.res("azurerm_role_assignment", "vm_blob", {"role_definition_name": "Storage Blob Data Reader", "scope": None,
          "principal_id": None}, expressions={"scope": ref("azurerm_storage_account.app.id"),
                                              "principal_id": ref("azurerm_user_assigned_identity.app.principal_id")})
    b.res("azurerm_role_assignment", "ops_reader", {"role_definition_name": "Reader", "scope": f"/subscriptions/{SPOKE}",
          "principal_id": EXT_PRINCIPAL, "principal_type": "Group"}, action="noop",
          expressions={"scope": const(f"/subscriptions/{SPOKE}"), "principal_id": const(EXT_PRINCIPAL)})
    b.res("azurerm_log_analytics_workspace", "law", {"name": "law-spoke", "resource_group_name": "rg-spoke-app"},
          expressions={"resource_group_name": ref("azurerm_resource_group.app.name")})
    b.res("azurerm_monitor_diagnostic_setting", "st", {"name": "diag", "target_resource_id": None, "log_analytics_workspace_id": None},
          expressions={"target_resource_id": ref("azurerm_storage_account.app.id"),
                       "log_analytics_workspace_id": ref("azurerm_log_analytics_workspace.law.id")})
    b.res("azurerm_management_lock", "rg", {"name": "nodelete"}, expressions={"scope": ref("azurerm_resource_group.net.id")})
    return b.build()


def azapi() -> dict:
    b = PlanBuilder()
    b.provider("azapi")
    lz = "/providers/Microsoft.Management/managementGroups/landingzones"
    rg = rg_id(AZAPI_SUB, "rg-corp-app")
    hub_vnet = f"{rg_id(HUB, 'rg-hub-net')}/providers/Microsoft.Network/virtualNetworks/vnet-hub"
    law = f"{rg_id(HUB, 'rg-mgmt')}/providers/Microsoft.OperationalInsights/workspaces/law-central"

    def az(name, arm_type, values, action="create", expressions=None):
        v = {"type": arm_type, **values}
        e = {"type": const(arm_type), **(expressions or {})}
        b.res("azapi_resource", name, v, action=action, expressions=e)

    az("mg_corp", "Microsoft.Management/managementGroups@2023-04-01",
       {"name": "corp", "parent_id": "/", "body": {"properties": {"displayName": "Corp", "details": {"parent": {"id": lz}}}}},
       expressions={"body": const({"properties": {"displayName": "Corp", "details": {"parent": {"id": lz}}}})})
    az("mg_sub", "Microsoft.Management/managementGroups/subscriptions@2023-04-01",
       {"name": AZAPI_SUB, "parent_id": None, "body": {}}, expressions={"parent_id": ref("azapi_resource.mg_corp.id")})
    az("rg", "Microsoft.Resources/resourceGroups@2024-03-01",
       {"name": "rg-corp-app", "parent_id": f"/subscriptions/{AZAPI_SUB}", "location": "westeurope"}, action="noop",
       expressions={"parent_id": const(f"/subscriptions/{AZAPI_SUB}")})
    # rg is no-op, so its id is known
    b.changes[-1]["change"]["after"]["id"] = rg
    b.changes[-1]["change"]["before"]["id"] = rg

    az("vnet", "Microsoft.Network/virtualNetworks@2024-01-01",
       {"name": "vnet-corp", "parent_id": rg, "body": {"properties": {"addressSpace": {"addressPrefixes": ["10.2.0.0/16"]}}}},
       expressions={"parent_id": ref("azapi_resource.rg.id")})
    az("nsg", "Microsoft.Network/networkSecurityGroups@2024-01-01", {"name": "nsg-corp", "parent_id": rg, "body": {}},
       expressions={"parent_id": ref("azapi_resource.rg.id")})
    az("snet", "Microsoft.Network/virtualNetworks/subnets@2024-01-01",
       {"name": "snet-pe", "parent_id": None, "body": {"properties": {"networkSecurityGroup": {"id": None}}}},
       expressions={"parent_id": ref("azapi_resource.vnet.id"), "body": ref("azapi_resource.nsg.id")})
    az("peer", "Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2024-01-01",
       {"name": "corp-to-hub", "parent_id": None, "body": {"properties": {"remoteVirtualNetwork": {"id": hub_vnet}}}},
       expressions={"parent_id": ref("azapi_resource.vnet.id"),
                    "body": const({"properties": {"remoteVirtualNetwork": {"id": hub_vnet}}})})
    az("kv", "Microsoft.KeyVault/vaults@2023-07-01", {"name": "kv-corp", "parent_id": rg, "body": {}},
       expressions={"parent_id": ref("azapi_resource.rg.id")})
    az("pe", "Microsoft.Network/privateEndpoints@2024-01-01",
       {"name": "pe-kv-corp", "parent_id": rg, "body": {"properties": {"subnet": {"id": None},
        "privateLinkServiceConnections": [{"properties": {"privateLinkServiceId": None}}]}}},
       expressions={"parent_id": ref("azapi_resource.rg.id"), "body": ref("azapi_resource.snet.id", "azapi_resource.kv.id")})
    az("id", "Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31", {"name": "id-corp", "parent_id": rg, "body": {}},
       expressions={"parent_id": ref("azapi_resource.rg.id")})
    az("ra", "Microsoft.Authorization/roleAssignments@2022-04-01",
       {"name": "ra-kv", "parent_id": None, "body": {"properties": {"principalId": None}}},
       expressions={"parent_id": ref("azapi_resource.kv.id"), "body": ref("azapi_resource.id.output")})
    az("diag", "Microsoft.Insights/diagnosticSettings@2021-05-01-preview",
       {"name": "diag-kv", "parent_id": None, "body": {"properties": {"workspaceId": law}}},
       expressions={"parent_id": ref("azapi_resource.kv.id"), "body": const({"properties": {"workspaceId": law}})})
    az("lock", "Microsoft.Authorization/locks@2020-05-01", {"name": "lock", "parent_id": rg, "body": {}},
       expressions={"parent_id": ref("azapi_resource.rg.id")})
    b.res("azapi_update_resource", "patch", {"type": "Microsoft.KeyVault/vaults@2023-07-01"},
          expressions={"resource_id": ref("azapi_resource.kv.id")})
    return b.build()


if __name__ == "__main__":
    for name, fn in (("hub_spoke", hub_spoke), ("azapi", azapi)):
        (HERE / f"{name}.plan.json").write_text(json.dumps(fn(), indent=1) + "\n")
        print(f"wrote {name}.plan.json")
