# demo-ha deploy report — 2026-11-28

**Run:** `20261128-demo-ha` (Flannel, k8s v1.31.4, platform toggle **on**)  
**Status at snapshot:** **in progress** (2/3 nodes Ready; platform installing; control02 still preparing)

## Done on host

| Step | Result |
|------|--------|
| HAProxy VIP `192.168.200.5:6443` | → **.100 / .101 / .102** |
| DHCP (`k8snet`) | control01→`.100`, control02→`.101`, control03→`.102` |
| Boot customized ISOs | 3× VMs running; SSH OK after CD eject / disk boot |
| API VIP `/readyz` | **ok** |
| Join-info | published (HTTP 200) |

## Monitor Host (primary % includes platform)

| Node | Phase | % | Detail |
|------|-------|---|---------|
| control01 | `platform` | 90 | Node Ready — installing kubeops-platform |
| control02 | `preparing` | 25 | rpm-ostree install cri-o (reboot upcoming) |
| control03 | `platform` | 90 | Node Ready — installing kubeops-platform |

## kubectl (from control01)

| Node | Status | IP |
|------|--------|-----|
| control01.kubeops.com | **Ready** | 192.168.200.100 |
| control03.kubeops.com | **Ready** | 192.168.200.102 |
| control02.kubeops.com | **not joined yet** | 192.168.200.101 (prepare/reboot) |

Pods (approx): **14 Running**, **7 ImageInspectError** (platform image pull/import still settling).  
`kubeops-platform.service`: **activating** (no install marker yet).

## Expected next

1. control02 finishes rpm-ostree reboot → joins via VIP  
2. Platform finishes console/operator rollout → Monitor **ready 100%** on primary  
3. Console: `https://192.168.200.100:30443/` (kubeadmin via OIDC secret)
