# KVM Install Report — Ignition `20261127T100753Z`

**Date:** 2026-11-27  
**Repo:** `/root/kubeops-engine`  
**Ignition:** `installer/output/20261127T100753Z`  
**Hostnames:** cp1 / cp2 / cp3  
**Verdict:** **PASS**

---

## 1. Requested config (as provided)

| Field | Value |
|-------|-------|
| Generate ID | `20261127T100753Z` |
| CNI | calico → `kubeops-cni` |
| Pod CIDR | `192.168.0.0/16` |
| Auto-bootstrap | true |
| Control-plane endpoint | `192.168.200.5:6443` |
| Artifacts / join-info / ign | `http://192.168.222.142:8787` |
| Auth | Bearer / `?token=` **required** |
| API token | stored in generate output `.api-token` (not committed) |
| Nodes | cp1=`192.168.200.10` primary · cp2=`.11` · cp3=`.12` |

Ignition URLs used at install (token redacted):

```
http://192.168.222.142:8787/ign/cp1.ign?token=<redacted>
http://192.168.222.142:8787/ign/cp2.ign?token=<redacted>
http://192.168.222.142:8787/ign/cp3.ign?token=<redacted>
```

---

## 2. Procedure executed

1. Destroyed previous domains `control01/02/03` and disks; cleared `kube/config` + `.join-info.json`.
2. Restarted installer on `0.0.0.0:8787` serving `/root/kubeops-engine/installer/output/20261127T100753Z` with `KUBEOPS_API_TOKEN` set.
3. Ensured VIP `192.168.200.5`, HAProxy, rootfs `:8000`, DNAT `192.168.222.142:8787` → `192.168.200.1:8787`.
4. `virt-install` domains `cp1/cp2/cp3` (MAC `52:54:00:c1:00:01/02/03`, 4G/2 vCPU, 40G).
5. Auto-started after ISO/ostree power-off; waited prepare → authenticated join-info → kubeadm join.
6. Pre-pulled Calico images on nodes; recreated Init-stuck `calico-node` when image already local.

---

## 3. Host / security checks

| Check | Result |
|-------|--------|
| Installer health | ok · `auth_required=true` |
| Unauth `/api/cluster/join-info` | HTTP **401** (expect 401) |
| Auth join-info | HTTP **200** |
| VIP `/readyz` | HTTP **200** → `ok` |
| DNAT ens33 → virbr installer | enabled |
| Primary-only bootstrap secrets | yes (cp1 Ignition) |
| Artifact checksums | pinned + quoted in cluster.env |
| Bootstrap TTL | 24h |

Published join-info (bootstrap token / certificate_key redacted):

```
{"control_plane_endpoint":"192.168.200.5:6443","token":"[redacted]","certificate_key":"[redacted]","ca_cert_hash":"sha256:792f88ffa7d665818fffee2908ecfe502881354f618d244ac15e310f9ed1adee","k8s_version":"v1.31.4","published_at":"2026-11-27T10:16:45Z"}
```

---

## 4. Cluster snapshot

### Nodes

```
NAME   STATUS   ROLES           AGE     VERSION   INTERNAL-IP      EXTERNAL-IP   OS-IMAGE                        KERNEL-VERSION           CONTAINER-RUNTIME
cp1    Ready    control-plane   11m     v1.31.4   192.168.200.10   <none>        Fedora CoreOS 45.20261030.3.1   7.2.11-300.fc45.x86_64   cri-o://1.32.0
cp2    Ready    control-plane   7m25s   v1.31.4   192.168.200.11   <none>        Fedora CoreOS 45.20261030.3.1   7.2.11-300.fc45.x86_64   cri-o://1.32.0
cp3    Ready    control-plane   7m31s   v1.31.4   192.168.200.12   <none>        Fedora CoreOS 45.20261030.3.1   7.2.11-300.fc45.x86_64   cri-o://1.32.0
```

### kubeops-cni

```
NAME                                     READY   STATUS    RESTARTS   AGE     IP               NODE   NOMINATED NODE   READINESS GATES
calico-kube-controllers-bb745b55-9dlhx   1/1     Running   0          9m32s   10.85.0.3        cp1    <none>           <none>
calico-node-nfp6q                        1/1     Running   0          7m31s   192.168.200.12   cp3    <none>           <none>
calico-node-r6s4k                        1/1     Running   0          7m25s   192.168.200.11   cp2    <none>           <none>
calico-node-zrg8n                        1/1     Running   0          15s     192.168.200.10   cp1    <none>           <none>
```

### kubeops-dns

```
NAME                           READY   STATUS    RESTARTS   AGE     IP          NODE   NOMINATED NODE   READINESS GATES
pod/coredns-7c65d6cfc9-cgpc6   1/1     Running   0          9m32s   10.85.0.5   cp1    <none>           <none>
pod/coredns-7c65d6cfc9-l257z   1/1     Running   0          9m32s   10.85.0.4   cp1    <none>           <none>

NAME               TYPE        CLUSTER-IP   EXTERNAL-IP   PORT(S)                  AGE     SELECTOR
service/kube-dns   ClusterIP   10.96.0.10   <none>        53/UDP,53/TCP,9153/TCP   9m29s   k8s-app=kube-dns
```

### Calico/CoreDNS in kube-system

```
(none)
```

---

## 5. Primary bootstrap log (tail)

```
clusterrole.rbac.authorization.k8s.io/calico-kube-controllers created
clusterrole.rbac.authorization.k8s.io/calico-node created
clusterrole.rbac.authorization.k8s.io/calico-cni-plugin created
clusterrolebinding.rbac.authorization.k8s.io/calico-kube-controllers created
clusterrolebinding.rbac.authorization.k8s.io/calico-node created
clusterrolebinding.rbac.authorization.k8s.io/calico-cni-plugin created
daemonset.apps/calico-node created
deployment.apps/calico-kube-controllers created
CNI calico applied in namespace kubeops-cni
relocating CoreDNS kube-system → kubeops-dns
namespace/kubeops-dns created
preserving kube-dns ClusterIP=10.96.0.10
serviceaccount/coredns created
configmap/coredns created
clusterrolebinding.rbac.authorization.k8s.io/system:coredns patched
deployment.apps/coredns created
service "kube-dns" deleted
service/kube-dns created
deployment.apps "coredns" deleted
configmap "coredns" deleted
serviceaccount "coredns" deleted
CoreDNS relocated to namespace kubeops-dns (ClusterIP 10.96.0.10)
I1127 10:16:44.875280    3973 version.go:261] remote version is much newer: v1.37.3; falling back to: stable-1.31
{"ok":true}published join-info to http://192.168.222.142:8787/api/cluster/join-info
bootstrap complete
```

---

## 6. Scorecard

| Area | Result |
|------|--------|
| Tear down old cluster | PASS |
| ISO + tokenized Ignition (`20261127T100753Z`) | PASS |
| Zero-touch prepare/bootstrap | PASS |
| HA 3 control-planes Ready | PASS (3/3) |
| Calico in `kubeops-cni` | PASS (3/3) |
| CoreDNS in `kubeops-dns` | PASS |
| Installer API auth | PASS |
| **Overall** | **PASS** |

---

## 7. Operator commands

```bash
export KUBECONFIG=/root/kubeops-engine/kube/config
export KUBEOPS_API_TOKEN=$(cat installer/output/20261127T100753Z/.api-token)
kubectl get nodes -o wide
kubectl get pods -n kubeops-cni -o wide
kubectl get pods,svc -n kubeops-dns
curl -sk https://192.168.200.5:6443/readyz
```

*Report written 2026-11-27T10:26:14Z*
