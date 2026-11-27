# KVM Test Install Report — Generation `20261127T060113Z`

**Result: PASS** — zero-touch HA cluster formed with no guest SSH fixes.  
**Date (UTC):** 2026-11-27  
**Platform:** Ubuntu KVM / libvirt (`k8snet`)  
**Ignition set:** `installer/output/20261127T060113Z`  
**Installer serve host:** `http://192.168.222.142:8787`

---

## 1. Executive summary

| Item | Outcome |
|------|---------|
| Overall | **PASS** |
| Nodes Ready | **3 / 3** control-plane |
| Manual guest intervention | **None** |
| Artifact source used | Host mirror `http://192.168.222.142:8787/artifacts` |
| API VIP `192.168.200.5:6443/readyz` | **ok** |
| Join-info published | **200** at `2026-11-27T06:17:44Z` |
| System pods | **21 Running / 0 not Ready** |
| Kubernetes | **v1.31.4** |
| Runtime | **cri-o://1.32.0** |
| CNI | **Calico** · pod CIDR `192.168.0.0/16` |

This run validates the same Ignition generation intended for VMware, exercised end-to-end on KVM first.

---

## 2. Cluster blueprint under test

| Hostname | Role | IP | MAC | Ignition |
|----------|------|-----|-----|----------|
| `control01.kubeops.com` | control-plane (primary) | `192.168.200.10` | `52:54:00:c1:00:01` | `.../ign/control01.kubeops.com.ign` |
| `control02.kubeops.com` | control-plane | `192.168.200.11` | `52:54:00:c1:00:02` | `.../ign/control02.kubeops.com.ign` |
| `control03.kubeops.com` | control-plane | `192.168.200.12` | `52:54:00:c1:00:03` | `.../ign/control03.kubeops.com.ign` |

| Setting | Value |
|---------|--------|
| Control-plane endpoint | `192.168.200.5:6443` (HAProxy on host) |
| CNI | calico |
| Pod CIDR | `192.168.0.0/16` |
| Auto-bootstrap | true |
| Join-info URL | `http://192.168.222.142:8787/api/cluster/join-info` |
| Artifact base | `http://192.168.222.142:8787/artifacts` |
| FCOS | `45.20261030.3.1` live ISO |
| VM resources | 2 vCPU · 4 GB RAM · 30 GB virtio disk each |

---

## 3. Steps performed (exact sequence)

### Step 1 — Host prep (06:12:07Z → 06:12:13Z)

1. Ensured libvirt network `k8snet` active (`192.168.200.1/24` NAT).  
2. Added VIP secondary address `192.168.200.5/24` on `virbr-k8s`.  
3. Restarted **HAProxy** TCP frontend `192.168.200.5:6443` → backends `.10/.11/.12:6443`.  
4. Started rootfs HTTP: `http://192.168.200.1:8000/rootfs.img`.  
5. Allowed guest → installer TCP **8787** (INPUT + DNAT hairpin for `192.168.222.142:8787` → host listener).  
6. Cleared prior join-info; started installer serving  
   `/root/kubeops-engine/installer/output/20261127T060113Z`.  
7. Verified Ignition URLs **HTTP 200** for all three nodes; artifacts ready.

### Step 2 — Create VMs (06:12:30Z)

For each of `control01`, `control02`, `control03`:

1. `qemu-img create` 30G qcow2.  
2. `virt-install` from FCOS live ISO with:

```text
console=ttyS0,115200n8
ignition.platform.id=metal
coreos.live.rootfs_url=http://192.168.200.1:8000/rootfs.img
coreos.inst.install_dev=/dev/vda
coreos.inst.ignition_url=http://192.168.222.142:8787/ign/<hostname>.ign
```

3. DHCP MAC reservations mapped IPs `.10/.11/.12`.

### Step 3 — ISO install → disk boot (06:12:30Z → 06:15:14Z)

| VM | Disk boot started (UTC) |
|----|-------------------------|
| control01 | 06:15:02Z (~2.5 min after virt-install) |
| control02 | 06:15:03Z |
| control03 | 06:15:14Z |

Domains shut off after `coreos-installer`, then `virsh start` from disk.

### Step 4 — First SSH (06:15:31Z → 06:15:46Z)

| Node | SSH ready | Hostname observed |
|------|-----------|-------------------|
| control01 | 06:15:31Z | `control01.kubeops.com` |
| control02 | 06:15:32Z | `control02.kubeops.com` |
| control03 | 06:15:46Z | `control03.kubeops.com` |

Guest reachability to installer verified:

```text
guest->ign 200
guest->art 200
```

### Step 5 — Zero-touch prepare (automatic)

All three nodes reached `/var/lib/k8s-node-prepared` by **06:17:28Z**.

Evidence from primary prepare log (artifact mirror, try 1):

```text
download ... <- http://192.168.222.142:8787/artifacts/v1.31.4/kubeadm
download ... <- http://192.168.222.142:8787/artifacts/v1.31.4/kubelet
download ... <- http://192.168.222.142:8787/artifacts/v1.31.4/kubectl
prepare-k8s-node (cri-o) complete
```

No SCP of binaries. No manual CRI-O watchdog edits.

### Step 6 — Zero-touch bootstrap (automatic)

| Event | UTC |
|-------|-----|
| Primary bootstrap start | 06:16:46Z |
| Image pull + `kubeadm init` + Calico apply | ~06:16:46Z–06:17:43Z |
| Join-info published | **06:17:44Z** (API 200, VIP 200) |
| Primary marker `bootstrapped` | by 06:18:03Z |
| Secondary joins complete (3/3 bootstrapped) | **06:20:24Z** |
| `kubectl` 3 Ready | **06:20:46Z** |
| All 21 pods Running | **06:21:59Z** |

Primary bootstrap log excerpt:

```text
primary init advertise=192.168.200.10 endpoint=192.168.200.5:6443
...
{"ok":true}published join-info to http://192.168.222.142:8787/api/cluster/join-info
bootstrap complete
```

---

## 4. Timeline (wall clock)

| Phase | Start (UTC) | End (UTC) | Duration |
|-------|-------------|-----------|----------|
| Host prep | 06:12:07 | 06:12:13 | ~6 s |
| virt-install launch | 06:12:30 | 06:12:43 | ~13 s |
| ISO install → disk boot | 06:12:30 | 06:15:14 | ~2.5–3 min |
| SSH ready (all) | 06:15:14 | 06:15:46 | ~30 s after boots |
| Prepare all 3 | 06:15:46 | 06:17:28 | ~1.5–2 min |
| Primary init + join-info | 06:16:46 | 06:17:44 | ~1 min |
| Secondary joins | 06:17:44 | 06:20:24 | ~2.5 min |
| Nodes Ready | — | 06:20:46 | — |
| Pods all Running | — | 06:21:59 | — |
| **Total (prep → pods green)** | **06:12:07** | **06:21:59** | **~10 minutes** |

---

## 5. Final verification

### Nodes

```text
NAME                    STATUS   ROLES           VERSION   INTERNAL-IP      OS-IMAGE                        CONTAINER-RUNTIME
control01.kubeops.com   Ready    control-plane   v1.31.4   192.168.200.10   Fedora CoreOS 45.20261030.3.1   cri-o://1.32.0
control02.kubeops.com   Ready    control-plane   v1.31.4   192.168.200.11   Fedora CoreOS 45.20261030.3.1   cri-o://1.32.0
control03.kubeops.com   Ready    control-plane   v1.31.4   192.168.200.12   Fedora CoreOS 45.20261030.3.1   cri-o://1.32.0
```

### Markers

| Node | prepared | bootstrapped |
|------|----------|--------------|
| control01 | yes | yes |
| control02 | yes | yes |
| control03 | yes | yes |

### VIP

```text
curl -sk https://192.168.200.5:6443/readyz  →  ok
```

### Pods (21 Running)

| Workload | Count / status |
|----------|----------------|
| etcd | 3 Running |
| kube-apiserver | 3 Running |
| kube-controller-manager | 3 Running |
| kube-scheduler | 3 Running |
| kube-proxy | 3 Running |
| coredns | 2 Running |
| calico-node | 3 Running |
| calico-kube-controllers | 1 Running |

### Admin kubeconfig

Saved to:

```text
/root/kubeops-engine/kube/config
```

```bash
export KUBECONFIG=/root/kubeops-engine/kube/config
kubectl get nodes -o wide
kubectl get pods -A
```

### SSH

```bash
ssh -i /root/kubeops-engine/ssh/id_ed25519 core@192.168.200.10
```

---

## 6. Manual interventions

| Action | Required? |
|--------|-----------|
| Guest SSH to fix CRI-O / kube binaries | **No** |
| Manual `kubeadm init` / `join` | **No** |
| Manual Calico apply | **No** |
| Host VIP + HAProxy + installer + rootfs HTTP | **Yes** (expected lab ops) |
| virt-install + start after ISO power-off | **Yes** (expected hypervisor ops) |

**Guest zero-touch: confirmed.**

---

## 7. Issues noted (non-blocking)

| Note | Detail |
|------|--------|
| DHCP hostname vs Ignition hostname | Leases still show DHCP names `cp1`/`cp2`/`cp3`; OS hostname correctly `control0x.kubeops.com` from Ignition |
| Secondary join lag | ~2.5 min after join-info before both secondaries marked bootstrapped (normal image pull / etcd join) |
| DNAT hairpin | Host iptables DNAT used so guests on `192.168.200.0/24` can reach installer IP `192.168.222.142:8787` |

---

## 8. Implications for VMware install

This KVM test used the **same Ignition URLs and cluster parameters** as the VMware runbook. Carry-over checklist:

1. Keep installer on `192.168.222.142:8787` for the whole window.  
2. Provide VIP/LB on `192.168.200.5:6443` before secondary joins.  
3. Ensure guests can HTTP to `192.168.222.142:8787` (routing/firewall).  
4. On VMware, confirm disk device (`/dev/sda` vs `/dev/vda`) in kernel args.  
5. Detach ISO after install; boot from disk.  
6. Expect ~10 minutes from first boot to full green in a similar lab.

Full VMware step guide: `docs/VMWARE-INSTALL-REPORT-20261127T060113Z.md`

---

## 9. Artifacts & logs from this test

| Path | Purpose |
|------|---------|
| `installer/output/20261127T060113Z/` | Ignition generation under test |
| `docs/KVM-TEST-INSTALL-REPORT-20261127T060113Z.md` | This report |
| `docs/VMWARE-INSTALL-REPORT-20261127T060113Z.md` | VMware procedure |
| `/tmp/kvm-test-20261127T060113Z.log` | Host-side run log |
| `/tmp/kubeops-installer.log` | Installer API log |
| Guest `/var/log/kubeops-prepare.log` | Per-node prepare |
| Guest `/var/log/kubeops-bootstrap.log` | Per-node bootstrap |
| `kube/config` | Admin kubeconfig |

---

## 10. Verdict

**Generation `20261127T060113Z` is validated on KVM.**

- 3× FCOS control-planes Ready with CRI-O + kubeadm HA + Calico  
- Binaries pulled from host artifact mirror  
- Join-info API mediated secondary joins  
- No manual work inside the guests  

Safe to proceed with the same Ignition set on VMware using the VMware install report.

---

*Report generated after live KVM test install on 2026-11-27.*
