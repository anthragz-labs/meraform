### Example (architecture-beta)

```mermaid
architecture-beta
    group mg_platform(cloud)["MG platform"]
        group mg_landing_zones(cloud)["[+] MG Landing Zones"] in mg_platform
            group mg_connectivity(cloud)["[+] MG Connectivity"] in mg_landing_zones
                group sub_22222222_2222_2222_2222_222222222222(cloud)["Subscription 22222222…"] in mg_connectivity
                    group rg_rg_hub_dns(cloud)["RG rg-hub-dns"] in sub_22222222_2222_2222_2222_222222222222
                        service res_privatelink_blob_core_windows_net(internet)["[ext] privatelink.blob.core.windows.net (private dns zone)"] in rg_rg_hub_dns
                    group rg_rg_hub_net(cloud)["RG rg-hub-net"] in sub_22222222_2222_2222_2222_222222222222
                        service res_vnet_hub(internet)["[ext] vnet-hub (vnet)"] in rg_rg_hub_net
            group sub_spoke_prod(cloud)["Subscription spoke-prod"] in mg_landing_zones
                service sub_spoke_prod_self(cloud)["Subscription spoke-prod"] in sub_spoke_prod
                group rg_rg_spoke_app(cloud)["[+] RG rg-spoke-app"] in sub_spoke_prod
                    service res_id_app(server)["[+] id-app (managed identity)"] in rg_rg_spoke_app
                    group res_kv_spoke_app(disk)["[~] kv-spoke-app (key vault)"] in rg_rg_spoke_app
                        service res_6_key_vault_key(disk)["[+] 6× key vault key"] in res_kv_spoke_app
                        service res_vm_password(disk)["[+] vm-password (key vault secret)"] in res_kv_spoke_app
                    service res_law_spoke(server)["[+] law-spoke (log analytics)"] in rg_rg_spoke_app
                    service res_pe_stspokeapp_blob(internet)["[+] pe-stspokeapp-blob (private endpoint)"] in rg_rg_spoke_app
                    group res_stspokeapp(disk)["[+] stspokeapp (storage account)"] in rg_rg_spoke_app
                        service res_stspokeapp_self(disk)["[+] stspokeapp (storage account)"] in res_stspokeapp
                        service res_data(disk)["[+] data (storage container)"] in res_stspokeapp
                group rg_rg_spoke_net(cloud)["[+] RG rg-spoke-net"] in sub_spoke_prod
                    service res_nsg_spoke(server)["[+] nsg-spoke (nsg)"] in rg_rg_spoke_net
                    service res_pip_legacy(internet)["[-] pip-legacy (public ip)"] in rg_rg_spoke_net
                    group res_vnet_spoke(internet)["[+] vnet-spoke (vnet)"] in rg_rg_spoke_net
                        service res_vnet_spoke_self(internet)["[+] vnet-spoke (vnet)"] in res_vnet_spoke
                        group res_snet_app(internet)["[+] snet-app (subnet)"] in res_vnet_spoke
                            service res_snet_app_self(internet)["[+] snet-app (subnet)"] in res_snet_app
                            service res_vm_app01(server)["[-/+] vm-app01 (linux vm)"] in res_snet_app
                        service res_snet_pe(internet)["[+] snet-pe (subnet)"] in res_vnet_spoke
    group bucket_entra_id_principals_outside_plan(cloud)["Entra ID principals (outside plan)"]
        service res_group_aaaaaaaa(server)["[ext] Group aaaaaaaa"] in bucket_entra_id_principals_outside_plan

    res_group_aaaaaaaa:B -["Reader"]-> T:sub_spoke_prod_self
    res_id_app:B -["+ Storage Blob Data Reader"]-> T:res_stspokeapp_self
    res_pe_stspokeapp_blob:B -["dns zone"]-> T:res_privatelink_blob_core_windows_net
    res_pe_stspokeapp_blob:B -["in subnet"]-> T:res_snet_pe
    res_pe_stspokeapp_blob:B -["private link"]-> T:res_stspokeapp_self
    res_snet_app_self:B -["+ nsg"]-> T:res_nsg_spoke
    res_snet_pe:B -["+ nsg"]-> T:res_nsg_spoke
    res_vm_app01:B -["identity"]-> T:res_id_app
    res_vnet_spoke_self:B <-["+ peering"]-> T:res_vnet_hub
```

`[+]` create · `[~]` update · `[-]` delete · `[-/+]` replace · `[ext]` exists outside this plan
