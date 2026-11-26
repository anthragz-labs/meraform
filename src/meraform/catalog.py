"""What the generator knows about azurerm / azapi resource types.

All matching is on lower-case strings. azapi types are the ARM type without the
API version (e.g. "microsoft.network/virtualnetworks"). Every table here can be
extended without touching the graph logic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------------------------
# Resources that are never drawn (utility providers, noise, rules that clutter).
# ---------------------------------------------------------------------------------
HIDDEN_PROVIDERS = {"random", "time", "null", "tls", "local", "external", "http", "archive", "cloudinit", "terraform", "template"}
HIDDEN_TYPES = {
    "terraform_data",
    "azapi_update_resource",
    "azapi_resource_action",
    "azapi_client_config",
    "azurerm_client_config",
    "azurerm_management_lock",
    "azurerm_network_security_rule",
    "azurerm_route",
    "azurerm_resource_provider_registration",
    "azurerm_role_definition",
    "azurerm_key_vault_secret",
}
# never drawn, even with --show-all
ALWAYS_HIDDEN_TYPES = {"azurerm_client_config", "azapi_client_config", "azuread_client_config", "azurerm_subscriptions"}
HIDDEN_ARM_TYPES = {
    "microsoft.authorization/locks",
    "microsoft.network/networksecuritygroups/securityrules",
    "microsoft.network/routetables/routes",
    "microsoft.authorization/roledefinitions",
    "microsoft.resources/deployments",
}

# ---------------------------------------------------------------------------------
# Scope-defining resources.
# ---------------------------------------------------------------------------------
MG_TYPES = {"azurerm_management_group", "microsoft.management/managementgroups"}
RG_TYPES = {"azurerm_resource_group", "microsoft.resources/resourcegroups"}
SUB_TYPES = {"azurerm_subscription", "microsoft.subscription/aliases"}
MG_SUB_ASSOC_TYPES = {
    "azurerm_management_group_subscription_association",
    "microsoft.management/managementgroups/subscriptions",
}

# ---------------------------------------------------------------------------------
# Resource families used to match targets (e.g. "the vnet of a peering").
# ---------------------------------------------------------------------------------
FAMILIES: dict[str, set[str]] = {
    "vnet": {"azurerm_virtual_network", "microsoft.network/virtualnetworks"},
    "subnet": {"azurerm_subnet", "microsoft.network/virtualnetworks/subnets"},
    "nic": {"azurerm_network_interface", "microsoft.network/networkinterfaces"},
    "vm": {
        "azurerm_linux_virtual_machine",
        "azurerm_windows_virtual_machine",
        "azurerm_virtual_machine",
        "microsoft.compute/virtualmachines",
    },
    "workspace": {"azurerm_log_analytics_workspace", "microsoft.operationalinsights/workspaces"},
    "storage": {"azurerm_storage_account", "microsoft.storage/storageaccounts"},
    "dnszone": {"azurerm_private_dns_zone", "microsoft.network/privatednszones"},
    "vhub": {"azurerm_virtual_hub", "microsoft.network/virtualhubs"},
}


def family_of(kind: str) -> str | None:
    for fam, kinds in FAMILIES.items():
        if kind in kinds:
            return fam
    return None


# ---------------------------------------------------------------------------------
# Child-of relationships (azurerm). attribute -> families/types it may point at.
# The first attribute that resolves wins. azapi always uses parent_id.
# ---------------------------------------------------------------------------------
CHILD_ATTRS: list[tuple[str, set[str] | None]] = [
    ("virtual_network_name", {"azurerm_virtual_network"}),
    ("network_security_group_name", {"azurerm_network_security_group"}),
    ("route_table_name", {"azurerm_route_table"}),
    ("key_vault_id", {"azurerm_key_vault"}),
    ("storage_account_id", {"azurerm_storage_account"}),
    ("storage_account_name", {"azurerm_storage_account"}),
    ("storage_container_id", {"azurerm_storage_container"}),
    ("server_id", None),
    ("server_name", None),
    ("sql_server_id", None),
    ("account_id", None),
    ("account_name", None),
    ("cosmosdb_account_id", None),
    ("kubernetes_cluster_id", {"azurerm_kubernetes_cluster"}),
    ("namespace_id", None),
    ("namespace_name", None),
    ("eventhub_id", {"azurerm_eventhub"}),
    ("eventhub_name", {"azurerm_eventhub"}),
    ("topic_id", None),
    ("queue_id", None),
    ("api_management_id", {"azurerm_api_management"}),
    ("api_management_name", {"azurerm_api_management"}),
    ("api_name", {"azurerm_api_management_api"}),
    ("private_dns_zone_name", {"azurerm_private_dns_zone"}),
    ("zone_name", {"azurerm_dns_zone", "azurerm_private_dns_zone"}),
    ("dns_zone_id", None),
    ("loadbalancer_id", {"azurerm_lb"}),
    ("load_balancer_id", {"azurerm_lb"}),
    ("firewall_policy_id", {"azurerm_firewall_policy"}),
    ("cdn_frontdoor_profile_id", {"azurerm_cdn_frontdoor_profile"}),
    ("cdn_frontdoor_endpoint_id", {"azurerm_cdn_frontdoor_endpoint"}),
    ("cdn_frontdoor_origin_group_id", {"azurerm_cdn_frontdoor_origin_group"}),
    ("profile_name", None),
    ("container_registry_id", {"azurerm_container_registry"}),
    ("container_registry_name", {"azurerm_container_registry"}),
    ("container_app_environment_id", {"azurerm_container_app_environment"}),
    ("data_factory_id", {"azurerm_data_factory"}),
    ("synapse_workspace_id", {"azurerm_synapse_workspace"}),
    ("automation_account_name", {"azurerm_automation_account"}),
    ("recovery_vault_name", {"azurerm_recovery_services_vault"}),
    ("recovery_vault_id", {"azurerm_recovery_services_vault"}),
    ("vault_id", None),
    ("iothub_id", {"azurerm_iothub"}),
    ("iothub_name", {"azurerm_iothub"}),
    ("cognitive_account_id", {"azurerm_cognitive_account"}),
    ("machine_learning_workspace_id", {"azurerm_machine_learning_workspace"}),
    ("virtual_hub_id", {"azurerm_virtual_hub"}),
    ("virtual_wan_id", {"azurerm_virtual_wan"}),
    ("user_assigned_identity_id", None),
    ("parent_id", None),
    ("cluster_id", None),
    ("workspace_id", {"azurerm_synapse_workspace", "azurerm_databricks_workspace"}),
    ("log_analytics_workspace_id", {"azurerm_log_analytics_workspace"}),  # see CHILD_ONLY_FOR
    ("spring_cloud_service_id", None),
    ("search_service_id", None),
    ("application_gateway_id", None),
    ("network_manager_id", {"azurerm_network_manager"}),
    ("network_manager_network_group_id", None),
    ("virtual_network_gateway_id", None),
    ("express_route_circuit_name", None),
    ("express_route_circuit_id", None),
    ("express_route_port_id", None),
    ("dns_forwarding_ruleset_id", None),
    ("private_dns_resolver_id", None),
    ("app_service_environment_id", None),
    ("service_plan_id", None),
]
_CHILD_ATTR_NAMES = {a for a, _ in CHILD_ATTRS}

# ARM equivalents so hints also match azapi / external targets.
AZURERM_TO_ARM = {
    "azurerm_virtual_network": "microsoft.network/virtualnetworks",
    "azurerm_network_security_group": "microsoft.network/networksecuritygroups",
    "azurerm_route_table": "microsoft.network/routetables",
    "azurerm_key_vault": "microsoft.keyvault/vaults",
    "azurerm_storage_account": "microsoft.storage/storageaccounts",
    "azurerm_kubernetes_cluster": "microsoft.containerservice/managedclusters",
    "azurerm_private_dns_zone": "microsoft.network/privatednszones",
    "azurerm_dns_zone": "microsoft.network/dnszones",
    "azurerm_lb": "microsoft.network/loadbalancers",
    "azurerm_firewall_policy": "microsoft.network/firewallpolicies",
    "azurerm_container_registry": "microsoft.containerregistry/registries",
    "azurerm_container_app_environment": "microsoft.app/managedenvironments",
    "azurerm_virtual_hub": "microsoft.network/virtualhubs",
    "azurerm_virtual_wan": "microsoft.network/virtualwans",
    "azurerm_recovery_services_vault": "microsoft.recoveryservices/vaults",
    "azurerm_api_management": "microsoft.apimanagement/service",
    "azurerm_eventhub": "microsoft.eventhub/namespaces/eventhubs",
    "azurerm_log_analytics_workspace": "microsoft.operationalinsights/workspaces",
    "azurerm_cognitive_account": "microsoft.cognitiveservices/accounts",
    "azurerm_data_factory": "microsoft.datafactory/factories",
    "azurerm_synapse_workspace": "microsoft.synapse/workspaces",
    "azurerm_databricks_workspace": "microsoft.databricks/workspaces",
    "azurerm_network_manager": "microsoft.network/networkmanagers",
    "azurerm_iothub": "microsoft.devices/iothubs",
    "azurerm_machine_learning_workspace": "microsoft.machinelearningservices/workspaces",
    "azurerm_cdn_frontdoor_profile": "microsoft.cdn/profiles",
    "azurerm_subnet": "microsoft.network/virtualnetworks/subnets",
    "azurerm_network_interface": "microsoft.network/networkinterfaces",
    "azurerm_public_ip": "microsoft.network/publicipaddresses",
    "azurerm_user_assigned_identity": "microsoft.managedidentity/userassignedidentities",
    "azurerm_private_endpoint": "microsoft.network/privateendpoints",
    "azurerm_linux_virtual_machine": "microsoft.compute/virtualmachines",
    "azurerm_mssql_server": "microsoft.sql/servers",
    "azurerm_mssql_database": "microsoft.sql/servers/databases",
    "azurerm_nat_gateway": "microsoft.network/natgateways",
    "azurerm_application_gateway": "microsoft.network/applicationgateways",
    "azurerm_firewall": "microsoft.network/azurefirewalls",
    "azurerm_bastion_host": "microsoft.network/bastionhosts",
    "azurerm_kubernetes_cluster_node_pool": "microsoft.containerservice/managedclusters/agentpools",
    "azurerm_private_dns_resolver": "microsoft.network/dnsresolvers",
    "azurerm_virtual_network_gateway": "microsoft.network/virtualnetworkgateways",
    "azurerm_express_route_circuit": "microsoft.network/expressroutecircuits",
    "azurerm_application_insights": "microsoft.insights/components",
}
ARM_TO_AZURERM = {v: k for k, v in reversed(list(AZURERM_TO_ARM.items()))}


def hint_matches(hint: set[str] | None, kind: str) -> bool:
    if not hint:
        return True
    return kind in hint or any(AZURERM_TO_ARM.get(h) == kind for h in hint)


# Attributes that only mean "child of" for specific source types (otherwise they are plain links).
CHILD_ONLY_FOR: dict[str, set[str]] = {
    "service_plan_id": set(),  # web apps *use* a plan, they are not inside it
    "storage_account_id": {"azurerm_storage_*"},
    "storage_account_name": {"azurerm_storage_*"},
    "key_vault_id": {"azurerm_key_vault_*"},
    "container_registry_id": {"azurerm_container_registry_*"},
    "container_registry_name": {"azurerm_container_registry_*"},
    "app_service_environment_id": {"azurerm_service_plan"},
    "user_assigned_identity_id": {"azurerm_federated_identity_credential"},
    "log_analytics_workspace_id": {"azurerm_log_analytics_solution", "azurerm_log_analytics_saved_search",
                                   "azurerm_log_analytics_data_export_rule", "azurerm_sentinel_alert_rule_scheduled",
                                   "azurerm_log_analytics_workspace_table"},
    "workspace_id": None,  # any target type, child when the target matches the hint
    "application_gateway_id": {"azurerm_web_application_firewall_policy"},
    "virtual_network_gateway_id": {"azurerm_virtual_network_gateway_nat_rule"},
}

# ---------------------------------------------------------------------------------
# Placement inside a subnet.
# ---------------------------------------------------------------------------------
SUBNET_ATTRS = {
    "subnet_id",
    "subnet_ids",
    "vnet_subnet_id",
    "pod_subnet_id",
    "virtual_network_subnet_id",
    "delegated_subnet_id",
    "infrastructure_subnet_id",
    "integration_subnet_id",
    "private_endpoint_subnet_id",
}
# paths below these block names are allow-lists, not placement
SUBNET_EXCLUDE_PATHS = ("network_rules", "network_acls", "virtual_network_subnet_ids", "network_rule_set", "ip_rules", "virtual_network_rule", "network_rule")
AZAPI_SUBNET_KEYS = {
    "subnet",
    "subnetid",
    "subnetresourceid",
    "vnetsubnetid",
    "podsubnetid",
    "virtualnetworksubnetid",
    "delegatedsubnetresourceid",
    "infrastructuresubnetid",
}
AZAPI_SUBNET_EXCLUDE = ("networkacls", "virtualnetworkrules", "networkrulesets", "iprules")
# azapi types for which a subnet *reference* in the body (unknown value) means placement
AZAPI_SUBNET_PLACED = {
    "microsoft.network/networkinterfaces",
    "microsoft.network/privateendpoints",
    "microsoft.network/bastionhosts",
    "microsoft.network/azurefirewalls",
    "microsoft.network/applicationgateways",
    "microsoft.network/virtualnetworkgateways",
    "microsoft.network/privatednsresolvers/inboundendpoints",
    "microsoft.network/privatednsresolvers/outboundendpoints",
    "microsoft.containerservice/managedclusters",
    "microsoft.containerservice/managedclusters/agentpools",
    "microsoft.dbforpostgresql/flexibleservers",
    "microsoft.dbformysql/flexibleservers",
    "microsoft.containerinstance/containergroups",
    "microsoft.app/managedenvironments",
    "microsoft.sql/managedinstances",
    "microsoft.compute/virtualmachinescalesets",
    "microsoft.web/sites",
}

# ---------------------------------------------------------------------------------
# Association resources drawn as an edge instead of a box.
# ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class EdgeSpec:
    src: tuple[str, ...]  # attributes (azurerm) / "parent_id" / body key paths (azapi)
    dst: tuple[str, ...]
    label: str
    both: bool = False
    label_attr: str | None = None  # attribute holding a better label (e.g. role name)
    src_family: str | None = None  # used to pick among body references for azapi
    dst_family: str | None = None
    principal_src: bool = False  # src is a principal ID (role assignment etc.)


EDGE_TYPES: dict[str, EdgeSpec] = {
    "azurerm_virtual_network_peering": EdgeSpec(("virtual_network_name", "virtual_network_id"), ("remote_virtual_network_id",), "peering", both=True, src_family="vnet", dst_family="vnet"),
    "azurerm_subnet_network_security_group_association": EdgeSpec(("subnet_id",), ("network_security_group_id",), "nsg"),
    "azurerm_subnet_route_table_association": EdgeSpec(("subnet_id",), ("route_table_id",), "route table"),
    "azurerm_subnet_nat_gateway_association": EdgeSpec(("subnet_id",), ("nat_gateway_id",), "nat"),
    "azurerm_nat_gateway_public_ip_association": EdgeSpec(("nat_gateway_id",), ("public_ip_address_id",), "public ip"),
    "azurerm_nat_gateway_public_ip_prefix_association": EdgeSpec(("nat_gateway_id",), ("public_ip_prefix_id",), "public ip prefix"),
    "azurerm_network_interface_security_group_association": EdgeSpec(("network_interface_id",), ("network_security_group_id",), "nsg"),
    "azurerm_network_interface_application_security_group_association": EdgeSpec(("network_interface_id",), ("application_security_group_id",), "asg"),
    "azurerm_network_interface_backend_address_pool_association": EdgeSpec(("network_interface_id",), ("backend_address_pool_id",), "lb pool"),
    "azurerm_network_interface_application_gateway_backend_address_pool_association": EdgeSpec(("network_interface_id",), ("backend_address_pool_id",), "appgw pool"),
    "azurerm_network_interface_nat_rule_association": EdgeSpec(("network_interface_id",), ("nat_rule_id",), "nat rule"),
    "azurerm_private_dns_zone_virtual_network_link": EdgeSpec(("private_dns_zone_name",), ("virtual_network_id",), "dns link", src_family="dnszone"),
    "azurerm_private_dns_resolver_virtual_network_link": EdgeSpec(("dns_forwarding_ruleset_id",), ("virtual_network_id",), "dns ruleset link"),
    "azurerm_role_assignment": EdgeSpec(("principal_id",), ("scope",), "role", label_attr="role_definition_name", principal_src=True),
    "azurerm_key_vault_access_policy": EdgeSpec(("object_id",), ("key_vault_id",), "access policy", principal_src=True),
    "azurerm_monitor_diagnostic_setting": EdgeSpec(("target_resource_id",), ("log_analytics_workspace_id", "storage_account_id", "eventhub_authorization_rule_id"), "diagnostics"),
    "azurerm_app_service_virtual_network_swift_connection": EdgeSpec(("app_service_id",), ("subnet_id",), "vnet integration"),
    "azurerm_virtual_hub_connection": EdgeSpec(("virtual_hub_id",), ("remote_virtual_network_id",), "hub connection", both=True),
    "azurerm_network_manager_static_member": EdgeSpec(("network_group_id",), ("target_virtual_network_id",), "member"),
    "azurerm_private_endpoint_application_security_group_association": EdgeSpec(("private_endpoint_id",), ("application_security_group_id",), "asg"),
    "azurerm_virtual_desktop_workspace_application_group_association": EdgeSpec(("workspace_id",), ("application_group_id",), "app group"),
    "azurerm_api_management_product_api": EdgeSpec(("product_id",), ("api_name",), "product"),
    "azurerm_cosmosdb_sql_role_assignment": EdgeSpec(("principal_id",), ("account_name", "scope"), "cosmos role", principal_src=True),
    "azurerm_management_group_policy_assignment": EdgeSpec((), (), "policy"),  # node, not edge (placeholder removed below)
    # azapi (ARM types)
    "microsoft.network/virtualnetworks/virtualnetworkpeerings": EdgeSpec(("parent_id",), ("properties.remoteVirtualNetwork.id",), "peering", both=True, dst_family="vnet"),
    "microsoft.authorization/roleassignments": EdgeSpec(("properties.principalId",), ("parent_id",), "role", principal_src=True),
    "microsoft.insights/diagnosticsettings": EdgeSpec(("parent_id",), ("properties.workspaceId", "properties.storageAccountId", "properties.eventHubAuthorizationRuleId"), "diagnostics", dst_family="workspace"),
    "microsoft.network/privatednszones/virtualnetworklinks": EdgeSpec(("parent_id",), ("properties.virtualNetwork.id",), "dns link", dst_family="vnet"),
    "microsoft.network/virtualhubs/hubvirtualnetworkconnections": EdgeSpec(("parent_id",), ("properties.remoteVirtualNetwork.id",), "hub connection", both=True, dst_family="vnet"),
    "microsoft.keyvault/vaults/accesspolicies": EdgeSpec(("properties.accessPolicies.objectId",), ("parent_id",), "access policy", principal_src=True),
}
del EDGE_TYPES["azurerm_management_group_policy_assignment"]

# Attributes of a "principal" (managed identity, app with identity, Entra object).
PRINCIPAL_ATTRS = ("principal_id", "object_id", "identity.principal_id", "identity.principalId", "properties.principalId")

# Labels for generic link attributes.
LINK_LABELS = {
    "private_connection_resource_id": "private link",
    "network_interface_ids": "nic",
    "public_ip_address_id": "public ip",
    "service_plan_id": "plan",
    "identity_ids": "identity",
    "user_assigned_identity_id": "identity",
    "key_vault_key_id": "cmk",
    "key_vault_secret_id": "secret",
    "log_analytics_workspace_id": "logs",
    "workspace_id": "logs",
    "private_dns_zone_ids": "dns zone",
    "private_dns_zone_id": "dns zone",
    "firewall_policy_id": "policy",
    "remote_virtual_network_id": "remote vnet",
    "backend_address_pool_id": "lb pool",
    "backend_address_pool_ids": "lb pool",
    "storage_account_id": "storage",
    "container_registry_id": "acr",
    "application_insights_id": "app insights",
    "source_image_id": "image",
    "disk_encryption_set_id": "des",
}

# Attributes never turned into generic links.
NON_LINK_ATTRS = {"id", "name", "location", "resource_group_name", "tags", "display_name", "description", "type",
                  "schema_validation_enabled", "response_export_values", "timeouts", "lifecycle", "depends_on", "count",
                  "for_each", "sku", "sku_name", "zones"}
NON_LINK_TARGET_ATTRS = {"location", "tags", "resource_group_name", "sku", "sku_name", "zones"}

VM_FAMILY = FAMILIES["vm"]

# ---------------------------------------------------------------------------------
# Icons (built-in mermaid icons only, so the output renders on GitHub).
# ---------------------------------------------------------------------------------
_ICON_RULES: list[tuple[str, str]] = [
    (r"route_?table|routetables", "internet"),
    (r"sql|cosmos|postgres|mysql|mariadb|redis|database|kusto|_db_|dbfor|documentdb|cache|storage_table", "database"),
    (r"storage|disk|snapshot|image|backup|recovery|blob|share|datalake|data_lake|netapp|container_registry|containerregistry|vault", "disk"),
    (r"public_ip|publicip|front_?door|cdn|dns|application_gateway|applicationgateway|firewall|bastion|traffic_manager|"
     r"trafficmanager|api_management|apimanagement|nat_gateway|natgateway|express_route|expressroute|vpn|virtual_network_gateway|"
     r"virtualnetworkgateway|virtual_wan|virtualwan|virtual_hub|virtualhub|private_endpoint|privateendpoint|peering|vnet|"
     r"virtual_network|virtualnetwork|subnet|frontdoor|waf", "internet"),
]


def icon_for(kind: str) -> str:
    for pattern, icon in _ICON_RULES:
        if re.search(pattern, kind):
            return icon
    return "server"


SCOPE_ICONS = {"mg": "cloud", "sub": "cloud", "rg": "cloud", "bucket": "cloud"}

# ---------------------------------------------------------------------------------
# Friendly type names for labels.
# ---------------------------------------------------------------------------------
FRIENDLY = {
    "azurerm_virtual_network": "vnet",
    "azurerm_subnet": "subnet",
    "azurerm_network_security_group": "nsg",
    "azurerm_network_interface": "nic",
    "azurerm_public_ip": "public ip",
    "azurerm_linux_virtual_machine": "linux vm",
    "azurerm_windows_virtual_machine": "windows vm",
    "azurerm_virtual_machine": "vm",
    "azurerm_kubernetes_cluster": "aks",
    "azurerm_kubernetes_cluster_node_pool": "aks node pool",
    "azurerm_private_endpoint": "private endpoint",
    "azurerm_lb": "load balancer",
    "azurerm_user_assigned_identity": "managed identity",
    "azurerm_mssql_server": "sql server",
    "azurerm_mssql_database": "sql database",
    "azurerm_log_analytics_workspace": "log analytics",
    "azurerm_container_registry": "acr",
    "azurerm_application_insights": "app insights",
}


def _split_camel(s: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", s).lower()


def friendly_type(kind: str, raw_type: str | None = None) -> str:
    if kind in FRIENDLY:
        return FRIENDLY[kind]
    if kind.startswith("azurerm_"):
        return kind[len("azurerm_"):].replace("_", " ")
    if "/" in kind and kind in ARM_TO_AZURERM:
        return friendly_type(ARM_TO_AZURERM[kind])
    if "/" in kind:
        last = (raw_type or kind).split("@")[0].split("/")[-1]
        words = _split_camel(last)
        if words.endswith("ies"):
            words = words[:-3] + "y"
        elif words.endswith("ses") or words.endswith("xes"):
            words = words[:-2]
        elif words.endswith("s") and not words.endswith("ss"):
            words = words[:-1]
        return words
    return kind.replace("_", " ")


def is_child_attr(attr: str, src_kind: str) -> bool:
    if attr not in _CHILD_ATTR_NAMES:
        return False
    only = CHILD_ONLY_FOR.get(attr, ...)
    if only is ... or only is None:
        return True
    return any(src_kind == o or (o.endswith("*") and src_kind.startswith(o[:-1])) for o in only)
