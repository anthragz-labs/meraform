### Example

```mermaid
flowchart TB
    subgraph mg_platform["MG platform"]
        subgraph mg_landing_zones["[+] MG Landing Zones"]
            subgraph mg_connectivity["[+] MG Connectivity"]
                subgraph sub_22222222_2222_2222_2222_222222222222["Subscription 22222222…"]
                    subgraph rg_rg_hub_dns["RG rg-hub-dns"]
                        res_privatelink_blob_core_windows_net["[ext] privatelink.blob.core.windows.net (private dns zone)"]
                    end
                    subgraph rg_rg_hub_net["RG rg-hub-net"]
                        res_vnet_hub["[ext] vnet-hub (vnet)"]
                    end
                end
            end
            subgraph sub_spoke_prod["Subscription spoke-prod"]
                subgraph rg_rg_spoke_app["[+] RG rg-spoke-app"]
                    res_id_app["[+] id-app (managed identity)"]
                    subgraph res_kv_spoke_app["[~] kv-spoke-app (key vault)"]
                        res_6_key_vault_key["[+] 6× key vault key"]
                        res_vm_password["[+] vm-password (key vault secret)"]
                    end
                    res_law_spoke["[+] law-spoke (log analytics)"]
                    res_pe_stspokeapp_blob["[+] pe-stspokeapp-blob (private endpoint)"]
                    subgraph res_stspokeapp["[+] stspokeapp (storage account)"]
                        res_data["[+] data (storage container)"]
                    end
                end
                subgraph rg_rg_spoke_net["[+] RG rg-spoke-net"]
                    res_nsg_spoke["[+] nsg-spoke (nsg)"]
                    res_pip_legacy["[-] pip-legacy (public ip)"]
                    subgraph res_vnet_spoke["[+] vnet-spoke (vnet)"]
                        subgraph res_snet_app["[+] snet-app (subnet)"]
                            res_vm_app01["[-/+] vm-app01 (linux vm)"]
                        end
                        res_snet_pe["[+] snet-pe (subnet)"]
                    end
                end
            end
        end
    end
    subgraph bucket_entra_id_principals_outside_plan["Entra ID principals (outside plan)"]
        res_group_aaaaaaaa["[ext] Group aaaaaaaa"]
    end

    res_group_aaaaaaaa -.->|"Reader"| sub_spoke_prod
    res_id_app -->|"+ Storage Blob Data Reader"| res_stspokeapp
    res_pe_stspokeapp_blob -->|"in subnet"| res_snet_pe
    res_pe_stspokeapp_blob -->|"private link"| res_stspokeapp
    res_pe_stspokeapp_blob -.->|"dns zone"| res_privatelink_blob_core_windows_net
    res_snet_app -->|"+ nsg"| res_nsg_spoke
    res_snet_pe -->|"+ nsg"| res_nsg_spoke
    res_vm_app01 -->|"identity"| res_id_app
    res_vnet_spoke <-.->|"+ peering"| res_vnet_hub

    classDef create fill:#e6f4ea,stroke:#1e8e3e,color:#0d3d1b
    classDef update fill:#fef7e0,stroke:#e37400,color:#4a2c00
    classDef delete fill:#fce8e6,stroke:#d93025,color:#5c0f0a
    classDef replace fill:#f3e8fd,stroke:#8430ce,color:#35134f
    classDef external fill:#f1f3f4,stroke:#80868b,color:#3c4043,stroke-dasharray:5 3
    classDef noop fill:#ffffff,stroke:#5f6368,color:#202124
    class res_privatelink_blob_core_windows_net,res_vnet_hub,res_group_aaaaaaaa external
    class res_id_app,res_6_key_vault_key,res_vm_password,res_law_spoke,res_pe_stspokeapp_blob,res_data,res_nsg_spoke,res_snet_pe create
    class res_pip_legacy delete
    class res_vm_app01 replace
    style rg_rg_hub_dns fill:#f7faff,stroke:#5f6368,stroke-width:1px,color:#202124
    style rg_rg_hub_net fill:#f7faff,stroke:#5f6368,stroke-width:1px,color:#202124
    style sub_22222222_2222_2222_2222_222222222222 fill:#eef3fd,stroke:#5f6368,stroke-width:1px,color:#202124
    style mg_connectivity fill:#e6f4ea,stroke:#1e8e3e,stroke-width:1px,color:#0d3d1b
    style res_kv_spoke_app fill:#fef7e0,stroke:#e37400,stroke-width:2px,color:#4a2c00
    style res_stspokeapp fill:#e6f4ea,stroke:#1e8e3e,stroke-width:2px,color:#0d3d1b
    style rg_rg_spoke_app fill:#e6f4ea,stroke:#1e8e3e,stroke-width:1px,color:#0d3d1b
    style res_snet_app fill:#e6f4ea,stroke:#1e8e3e,stroke-width:2px,color:#0d3d1b
    style res_vnet_spoke fill:#e6f4ea,stroke:#1e8e3e,stroke-width:2px,color:#0d3d1b
    style rg_rg_spoke_net fill:#e6f4ea,stroke:#1e8e3e,stroke-width:1px,color:#0d3d1b
    style sub_spoke_prod fill:#eef3fd,stroke:#5f6368,stroke-width:1px,color:#202124
    style mg_landing_zones fill:#e6f4ea,stroke:#1e8e3e,stroke-width:1px,color:#0d3d1b
    style mg_platform fill:#f8f9fa,stroke:#5f6368,stroke-width:1px,color:#202124
    style bucket_entra_id_principals_outside_plan fill:#f8f9fa,stroke:#5f6368,stroke-width:1px,color:#202124,stroke-dasharray:5 3
```

`[+]` create · `[~]` update · `[-]` delete · `[-/+]` replace · `[ext]` exists outside this plan

Green = create · amber = update · red = delete · purple = replace · dashed grey = exists outside this plan (dotted links point at it)
