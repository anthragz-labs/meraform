# meraform

Terraform plan in, [Mermaid architecture diagram](https://mermaid.js.org/syntax/architecture.html) out.
Built for **azurerm** and **azapi** (mixed freely), standard library only.

```bash
terraform plan -out tfplan
terraform show -json tfplan > plan.json
meraform plan.json > diagram.mmd               # raw mermaid
meraform plan.json --markdown --title "Infra changes" -o diagram.md   # ```mermaid fence + legend
meraform tfplan                                 # binary plan: runs `terraform show -json` for you
```

Two output formats:

* **`flowchart`** (default): Mermaid flowchart with nested subgraphs. Boundaries never overlap and links are routed between boxes. Plan actions are colors (and `[+]`/`[~]`/… markers). External resources are dashed grey and links to them dotted. Parses on every Mermaid 11.x and 12.x tested, so it's the safe choice for GitHub. See `examples/hub_spoke.md`.
* **`architecture`** (`--format architecture`): Mermaid `architecture-beta` with icons. Its layout engine handles deep nesting poorly: groups can overlap and lines cross boxes. See `examples/hub_spoke.architecture.md`.

Install: `pip install .` (Python ≥ 3.10, no dependencies). Run without installing: `PYTHONPATH=src python -m meraform plan.json`.

## What ends up in the diagram

**Boundaries (nested groups)**

```
Management group → (child management groups) → Subscription → Resource group → VNet → Subnet → resource
                                                                             → parent resource → child resource
```

| Relationship | How it is found |
|---|---|
| Subscription in management group | `azurerm_management_group.subscription_ids`, `azurerm_management_group_subscription_association`, azapi `Microsoft.Management/managementGroups/subscriptions`, data `azurerm_management_group`, or the config file |
| MG in MG | `parent_management_group_id` / azapi `body.properties.details.parent.id` |
| Resource in subscription | the resource's ID if known, else the `subscription_id` of its **provider block** (constant or root variable), else `data.azurerm_client_config` / existing resources of that provider |
| Resource in resource group | `resource_group_name` (reference or literal), azapi `parent_id`, or the ID |
| Child in parent resource | azapi `parent_id`; azurerm attributes like `virtual_network_name`, `key_vault_id`, `server_id`, `kubernetes_cluster_id`, `storage_account_id` (storage child types only), … (see `catalog.CHILD_ATTRS`). Only when both live in the same RG. |
| Resource in subnet | `subnet_id`, `vnet_subnet_id`, `virtual_network_subnet_id`, `delegated_subnet_id`, … (azurerm) / `subnet.id`, `subnetId`, … in azapi `body`. Allow-lists such as `network_rules.virtual_network_subnet_ids` don't count. **A resource in another RG than its subnet stays in its own RG** and gets an `in subnet` link instead, because Mermaid groups can't overlap. |
| VM ↔ NIC | NICs used by a single VM are merged into the VM, which is then placed in the NIC's subnet. |

**Links (edges)**

* Association resources become links, not boxes: VNet peering (both directions merged into one `<-->`), NSG/route table/NAT gateway ↔ subnet, NIC ↔ NSG/ASG/LB pool, private DNS zone ↔ VNet, role assignments (labelled with the role name, from principal to scope), Key Vault access policies, diagnostic settings, VNet integration, vHub connections. The same for azapi (`virtualNetworkPeerings`, `roleAssignments`, `diagnosticSettings`, `virtualNetworkLinks`, …).
* Any other attribute *you set in config* that points at another resource (reference or ARM ID string) becomes a labelled link: `private link`, `identity`, `logs`, `plan`, … Values the provider computes after apply are ignored.
* Things outside the plan (data sources, hard-coded IDs to another subscription, external principals) are drawn as `[ext]` boxes inside the right subscription/RG, derived from the ID.

**Plan actions** prefix every label: `[+]` create · `[~]` update · `[-]` delete · `[-/+]` replace · `[ext]` exists outside this plan. Links created/deleted by this plan get `+ ` / `- ` in their label.

**Noise control**

* Hidden by default (`--show-all` shows them): `random_*`, `time_*`, `null_*`, `tls_*`, `local_*`, `terraform_data`, `azapi_update_resource`, `azapi_resource_action`, management locks, NSG rules, routes, Key Vault secrets, role definitions, provider registrations.
* `--collapse N` (default 5): N+ sibling leaves of the same type and action become one box (`[+] 6× key vault key`). `0` disables.
* `--max-depth N`: everything deeper than N levels is folded into its ancestor (`[+] RG rg-app +12 inside`). For example, `--max-depth 4` on MG/sub/RG gives an RG-level overview.

## Options

```
--format flowchart|architecture   output type (default flowchart)
--markdown / --title      wrap in a ```mermaid fence with a legend
--config FILE             JSON config, see below
--show-all / --hide TYPE  noise control (TYPE is an azurerm type or a lower-case ARM type)
--collapse N              merge N+ identical siblings (default 5, 0 = off)
--max-depth N             fold deeper levels into their ancestor
--no-actions              drop [+]/[~]/[-] markers
--no-edge-labels          drop edge labels
--no-types                drop "(vnet)" type hints after names
--direction TB|LR         layout direction (TB default)
--compat                  labels restricted to [A-Za-z0-9_ ], markers as words (NEW/CHG/DEL/REPL/EXT)
architecture only:
--edge-style straight|bent
--group-edges             attach edges to group borders instead of drawing a "self" icon in the group
--icon-map FILE           JSON: {"azurerm_key_vault": "azure:key-vaults", "scope:rg": "...", "default": "..."}
```

Config file (`examples/meraform.json`):

```json
{
  "subscriptions": {
    "11111111-1111-1111-1111-111111111111": { "name": "spoke-prod", "management_group": "landingzones" }
  },
  "management_groups": { "landingzones": { "display_name": "Landing Zones", "parent": "platform" } },
  "hide_types": ["azurerm_monitor_diagnostic_setting"],
  "show_types": ["azurerm_key_vault_secret"],
  "icons": { "azurerm_kubernetes_cluster": "logos:kubernetes" }
}
```

## Mermaid versions and GitHub

| Output | Parses on | Notes |
|---|---|---|
| `flowchart` (default) | mermaid **≥ 11.0** (tested 11.0.2, 11.4.1, 11.9, 11.12, 12.3) | `--compat` not needed |
| `architecture` | mermaid **≥ 11.13** (tested 11.13, 11.14, 11.17, 12.0, 12.3) | quoted labels with any characters |
| `architecture --compat` | mermaid **≥ 11.4** (tested 11.4.1, 11.6.0 and all newer versions above) | the older grammar only allows `[\w ]+` titles |

GitHub doesn't document which Mermaid version it runs. To check yours, put a code block containing just `info` in a `mermaid` fence in a PR comment preview: it prints the version. With `--format architecture` and a version below 11.13, add `--compat`. Icons other than the five built-in ones (`cloud`, `database`, `disk`, `internet`, `server`) need a registered icon pack, which GitHub doesn't have. That's why the defaults stick to the built-ins.

## Limits worth knowing

* **Locals are invisible.** `terraform show -json` doesn't include `locals`, so a reference like `subnet_id = local.subnet_ids["app"]` can't be followed. The tool falls back to known values (IDs and names) and prints a warning listing the locals it couldn't resolve.
* **Unknown IDs.** For resources that don't exist yet, the subscription comes from the provider block. If that is set from something other than a constant or root variable, and there is no `data.azurerm_client_config`, the box reads `Subscription (provider default)`. Name it with `--config` if needed.
* **Layout is Mermaid's.** The flowchart layout is solid but gets wide for big plans (GitHub lets you zoom and pan). Two links from the same box can have their labels drawn close together. The architecture diagram uses an automatic layout engine with no manual positioning. It handles a few nesting levels well. Deep MG → sub → RG → VNet → subnet → resource trees with many cross-boundary links can overlap or stretch. The defaults are the combination that measured best (uniform top-to-bottom edges, a "self" icon per linked group). For big plans, `--max-depth`, `--collapse 3` or `--hide` help more than anything else.
* Only references expressed in configuration are followed; `depends_on` is ignored on purpose.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/pytest                       # unit + snapshot tests (tests/fixtures/*.mmd)
python tests/fixtures/make_fixtures.py # regenerate the synthetic plan fixtures

# real render check in headless Chromium (parse errors, size, overlapping groups)
cd tools/render-check && npm install && npx playwright install chromium
node render.js ../../tests/fixtures/hub_spoke.mmd out.png
MERMAID_JS=/path/to/older/mermaid.min.js node render.js diagram.mmd   # test another mermaid version
```

All type knowledge lives in `src/meraform/catalog.py` (hidden types, child attributes, association resources, subnet attributes, icons, labels), so adding a resource type usually means editing one table.
