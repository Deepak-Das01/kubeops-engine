# KubeOps Engine — VMware Installation Report

**Ignition run ID:** `20261127T060113Z`  
**Generated at:** 2026-11-27T06:01:13Z  
**Target platform:** VMware (Workstation / ESXi / vSphere)  
**Install mode:** Zero-touch after Ignition (auto CRI-O → kubeadm → Calico → HA joins)  
**Report purpose:** Exact checklist to build a new 3-node HA control-plane cluster on VMware using this generation.

---

## 0. Cluster blueprint (this generation)

| Item | Value |
|------|--------|
| Kubernetes | **v1.31.4** |
| Runtime | **CRI-O** |
| CNI | **Calico** |
| Pod CIDR | **192.168.0.0/16** |
| Auto-bootstrap | **Yes** |
| Control-plane endpoint (VIP/LB) | **192.168.200.5:6443** |
| Installer / serve host | **192.168.222.142:8787** |
| Join-info API | `http://192.168.222.142:8787/api/cluster/join-info` |
| Artifact mirror | `http://192.168.222.142:8787/artifacts` |

| Node hostname | Role | Static IP | Ignition URL |
|---------------|------|-----------|--------------|
| `control01.kubeops.com` | control-plane (**primary / init**) | `192.168.200.10` | `http://192.168.222.142:8787/ign/control01.kubeops.com.ign` |
| `control02.kubeops.com` | control-plane (join) | `192.168.200.11` | `http://192.168.222.142:8787/ign/control02.kubeops.com.ign` |
| `control03.kubeops.com` | control-plane (join) | `192.168.200.12` | `http://192.168.222.142:8787/ign/control03.kubeops.com.ign` |

**Generated files (on installer host):**

```text
/root/kubeops-engine/installer/output/20261127T060113Z/
  cluster.json
  control01.kubeops.com.bu / .ign
  control02.kubeops.com.bu / .ign
  control03.kubeops.com.bu / .ign
  install-hints.txt
  manifest.json
  VMWARE-INSTALL-REPORT.md   ← this file
```

---

## 1. Prerequisites (do these first)

### 1.1 Installer host must stay up the whole time

On **192.168.222.142** (this machine):

1. Keep KubeOps Engine listening on **:8787** for the entire install + bootstrap window.
2. Confirm before creating any VM:

```bash
curl -s http://192.168.222.142:8787/api/health | jq
curl -sI http://192.168.222.142:8787/ign/control01.kubeops.com.ign | head -1
curl -sI http://192.168.222.142:8787/artifacts/v1.31.4/kubeadm | head -1
# join-info must be 404 until primary finishes:
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.222.142:8787/api/cluster/join-info
```

Expected: health `ok:true`, Ignition **200**, artifacts **200**, join-info **404**.

3. If the app is down, start it serving this generation:

```bash
cd /root/kubeops-engine/installer
source .venv/bin/activate
python -c "
from kubeops_installer.app import create_app, JOIN_INFO_PATH
from kubeops_installer.mirror import ensure_artifacts
import uvicorn
from pathlib import Path
JOIN_INFO_PATH.unlink(missing_ok=True)
ensure_artifacts('v1.31.4')
app = create_app(serve_dir=Path('output/20261127T060113Z'))
uvicorn.run(app, host='0.0.0.0', port=8787)
"
```

4. Prefetch artifacts if health shows missing:

```bash
kubeops-ignition artifacts --k8s-version v1.31.4
```

### 1.2 Network plan (critical for VMware)

Guests use **192.168.200.0/24** IPs but pull Ignition/artifacts from **192.168.222.142**.

You must ensure:

| Requirement | Why |
|-------------|-----|
| VMs get (or are set to) `192.168.200.10/11/12` | Matches Ignition advertise addresses |
| VMs can **HTTP** to `192.168.222.142:8787` | ISO Ignition + post-boot artifact downloads + join-info |
| Something answers **`192.168.200.5:6443`** as API VIP | Multi-CP kubeadm endpoint |
| DNS optional | Hostnames are set via Ignition; FQDN does not require DNS to install |

**Typical VMware layouts that work:**

- **A (recommended lab):** VMware port group / VMnet on `192.168.200.0/24`; gateway or static route so guests reach `192.168.222.142` (host also has a NIC or route into that network).
- **B:** Bridged/NAT where host `192.168.222.142` can NAT/route to guest `192.168.200.x` (and reverse for VIP if VIP lives on host).

If guests cannot reach `192.168.222.142:8787`, ISO Ignition and zero-touch bootstrap will fail.

### 1.3 API VIP / HAProxy (required before secondary joins)

On a host that owns or announces **192.168.200.5** (often the same installer host if it is on that L2/L3):

1. Add VIP (example on Linux bridge/NIC in `192.168.200.0/24`):

```bash
# Example only — use the interface that faces 192.168.200.0/24
sudo ip addr add 192.168.200.5/24 dev <iface> || true
```

2. Configure HAProxy (or equivalent) to listen on `192.168.200.5:6443` and backend:

| Server | Backend |
|--------|---------|
| control01 | `192.168.200.10:6443` |
| control02 | `192.168.200.11:6443` |
| control03 | `192.168.200.12:6443` |

Example HAProxy backend snippet:

```text
frontend k8s-api
  bind 192.168.200.5:6443
  mode tcp
  default_backend k8s-cps

backend k8s-cps
  mode tcp
  balance roundrobin
  option tcp-check
  server control01 192.168.200.10:6443 check fall 3 rise 2
  server control02 192.168.200.11:6443 check fall 3 rise 2
  server control03 192.168.200.12:6443 check fall 3 rise 2
```

3. Start HAProxy and leave it running for the life of the cluster.

4. Verify VIP is up (will fail until primary API exists — that is OK early; must work for joins):

```bash
curl -sk https://192.168.200.5:6443/readyz || true
```

### 1.4 SSH key you will use later

Ignition embeds the SSH public key(s) you entered in the GUI. From this lab host the key is typically:

```text
/root/kubeops-engine/ssh/id_ed25519
```

After install:

```bash
ssh -i /root/kubeops-engine/ssh/id_ed25519 core@192.168.200.10
```

---

## 2. Download Fedora CoreOS live media

On a machine that can upload ISOs to VMware datastore / Workstation library:

1. Open: https://fedoraproject.org/coreos/download/?stream=stable  
2. Download **Bare Metal / live ISO** (x86_64), e.g. `fedora-coreos-*-live.x86_64.iso`.  
3. Optional but recommended: also note the matching **live rootfs** URL from the same stream (needed if your boot path uses `coreos.live.rootfs_url`).  
4. Copy the ISO into VMware content library / local ISO store.

---

## 3. Create three VMware VMs

Create **three identical** VMs. Change only name, MAC (optional), and later the Ignition URL.

### 3.1 Recommended hardware per VM

| Setting | Value |
|---------|--------|
| Guest OS type | Linux → Other Linux 5.x / Fedora 64-bit (or similar) |
| vCPU | **4** (minimum 2) |
| RAM | **8 GB** recommended (minimum **4 GB**) |
| Disk | **40 GB** thin (minimum **20 GB**) |
| SCSI / disk controller | LSI Logic / PVSCSI / VirtIO as available — **note the resulting disk name** |
| NIC | **1×** connected to the `192.168.200.0/24` port group / VMnet |
| NIC type | VMXNET3 (ESXi) or e1000e / vmxnet (Workstation) |
| Firmware | BIOS is fine; UEFI also OK |
| CD/DVD | Attach the **FCOS live ISO**, connect at power-on |
| Console | Enable serial or VGA console (you need to edit kernel args once) |

### 3.2 VM names (suggestion)

| VM name in VMware | Hostname after Ignition | IP |
|-------------------|-------------------------|-----|
| `control01` | `control01.kubeops.com` | `192.168.200.10` |
| `control02` | `control02.kubeops.com` | `192.168.200.11` |
| `control03` | `control03.kubeops.com` | `192.168.200.12` |

### 3.3 Guest IP assignment

Ignition sets hostname and advertise IP in cluster env, but **the OS still needs that IP on the NIC**.

Pick one:

**Option A — DHCP reservations (preferred):**  
On your DHCP server for `192.168.200.0/24`, reserve:

| MAC of VM | IP |
|-----------|-----|
| control01 NIC MAC | `192.168.200.10` |
| control02 NIC MAC | `192.168.200.11` |
| control03 NIC MAC | `192.168.200.12` |

**Option B — Static IP via extra Ignition / NM:**  
Not included in this generation — use DHCP reservation or configure NetworkManager after first boot before bootstrap (breaks pure zero-touch). Prefer Option A.

### 3.4 Disk device name (Ignition install target)

Generated hints use `/dev/vda` (KVM virtio). On VMware the first disk is often:

| Controller | Typical device |
|------------|----------------|
| VirtIO / virtio-scsi | `/dev/vda` |
| PVSCSI / LSI | `/dev/sda` |

**You must use the correct `coreos.inst.install_dev=...` for your VM disk.**  
If unsure: boot live ISO once, drop to shell, run `lsblk`, note the empty disk (e.g. `sda` / `vda`), then reboot with the matching install args.

---

## 4. Boot each VM and run coreos-installer (Ignition)

Do **control01 first**, then control02/control03 (order of ISO install is flexible; bootstrap order is automatic).

### 4.1 Power on with live ISO

1. Power on VM with FCOS live ISO attached.  
2. At the GRUB / boot menu, press **`e`** to edit the default live boot entry (or use Tab on some menus).  
3. Find the kernel command line (`linux` / `linuxefi` line).  
4. Append the install arguments below (single line).  
5. Boot with **Ctrl+X** or **F10**.

### 4.2 Kernel arguments — control01

Replace `/dev/vda` with `/dev/sda` if that is your disk.

```text
ignition.platform.id=metal coreos.inst.install_dev=/dev/vda coreos.inst.ignition_url=http://192.168.222.142:8787/ign/control01.kubeops.com.ign
```

Full conceptual line (keep existing `console=` / `root=` / rootfs args from the ISO menu, then append):

```text
...existing ISO args... ignition.platform.id=metal coreos.inst.install_dev=/dev/vda coreos.inst.ignition_url=http://192.168.222.142:8787/ign/control01.kubeops.com.ign
```

If your stream requires an explicit rootfs URL (common when using pxeboot-style boots):

```text
coreos.live.rootfs_url=<URL-to-matching-live-rootfs.img>
```

### 4.3 Kernel arguments — control02

```text
ignition.platform.id=metal coreos.inst.install_dev=/dev/vda coreos.inst.ignition_url=http://192.168.222.142:8787/ign/control02.kubeops.com.ign
```

### 4.4 Kernel arguments — control03

```text
ignition.platform.id=metal coreos.inst.install_dev=/dev/vda coreos.inst.ignition_url=http://192.168.222.142:8787/ign/control03.kubeops.com.ign
```

### 4.5 What you should see during ISO install

1. Live environment boots.  
2. `coreos-installer` downloads Ignition from `192.168.222.142:8787`.  
3. Disk is partitioned/written.  
4. VM powers off or reboots when install completes.  
5. **Disconnect / unmount the live ISO** so the next boot is from disk.  
6. Power on from disk (first real boot).

If Ignition download fails: fix routing/firewall to `:8787`, re-check URL spelling, confirm installer still running.

---

## 5. First boot — automatic zero-touch sequence

After disk boot, **do nothing on the guests** if networking and VIP are correct. Each node runs:

| Order | Unit / action | Marker when done |
|-------|----------------|------------------|
| 1 | `prepare-k8s-node.service` — rpm-ostree CRI-O, download kubeadm/kubelet/kubectl + CNI plugins from artifact mirror | `/var/lib/k8s-node-prepared` |
| 2 | `kubeops-bootstrap.service` | `/var/lib/k8s-bootstrapped` |
| 2a | **control01** — `kubeadm init` + Calico + `PUT` join-info | join-info API returns 200 |
| 2b | **control02/03** — poll join-info → `kubeadm join --control-plane` | Ready in `kubectl get nodes` |

### 5.1 Watch from installer host

```bash
# Wait until primary publishes join credentials
watch -n5 'curl -s -o /dev/null -w "join-info %{http_code}\n" http://192.168.222.142:8787/api/cluster/join-info'

# After join-info is 200, inspect payload (token present)
curl -s http://192.168.222.142:8787/api/cluster/join-info | jq
```

### 5.2 SSH checks on each node

```bash
SSH="ssh -i /root/kubeops-engine/ssh/id_ed25519 -o StrictHostKeyChecking=no core@"

# Connectivity
$SSH 192.168.200.10 hostname
$SSH 192.168.200.11 hostname
$SSH 192.168.200.12 hostname

# Prepare / bootstrap progress
$SSH 192.168.200.10 'hostname; test -f /var/lib/k8s-node-prepared && echo PREPARED; test -f /var/lib/k8s-bootstrapped && echo BOOTSTRAPPED; sudo systemctl is-active crio'
$SSH 192.168.200.10 'sudo tail -n 40 /var/log/kubeops-prepare.log'
$SSH 192.168.200.10 'sudo tail -n 80 /var/log/kubeops-bootstrap.log'

# Same on .11 and .12 if joins are slow
$SSH 192.168.200.11 'sudo tail -n 80 /var/log/kubeops-bootstrap.log'
$SSH 192.168.200.12 'sudo tail -n 80 /var/log/kubeops-bootstrap.log'
```

### 5.3 Copy kubeconfig to your admin machine

```bash
scp -i /root/kubeops-engine/ssh/id_ed25519 \
  core@192.168.200.10:/etc/kubernetes/admin.conf \
  /root/kubeops-engine/kube/config

# If scp as core cannot read the file:
ssh -i /root/kubeops-engine/ssh/id_ed25519 core@192.168.200.10 \
  'sudo cat /etc/kubernetes/admin.conf' > /root/kubeops-engine/kube/config
chmod 600 /root/kubeops-engine/kube/config

export KUBECONFIG=/root/kubeops-engine/kube/config
# Ensure server points at VIP:
grep server: /root/kubeops-engine/kube/config
```

---

## 6. Verification checklist (success criteria)

Run after all three markers exist:

```bash
export KUBECONFIG=/root/kubeops-engine/kube/config

kubectl get nodes -o wide
# Expect 3 rows: control01/02/03.kubeops.com  Ready  control-plane  v1.31.4  cri-o://...

kubectl get pods -A
# Expect Calico + control-plane pods Running

curl -sk https://192.168.200.5:6443/readyz
# Expect: ok

kubectl get --raw=/readyz?verbose
```

| Check | Pass condition |
|-------|----------------|
| Nodes | 3 × Ready control-plane |
| Runtime | `cri-o://…` on all |
| VIP | `https://192.168.200.5:6443/readyz` → `ok` |
| Join-info | `GET .../api/cluster/join-info` → 200 |
| Markers | `prepared` + `bootstrapped` on all three |
| Pods | system + Calico Running (brief ContainerCreating OK early) |

---

## 7. Step-by-step master checklist (print / tick)

### Phase A — Host

- [ ] Installer running on `192.168.222.142:8787` serving `20261127T060113Z`
- [ ] `/ign/control0{1,2,3}.kubeops.com.ign` return HTTP 200
- [ ] `/artifacts/v1.31.4/kubeadm` returns HTTP 200
- [ ] Join-info starts as 404
- [ ] Firewall allows TCP **8787** from guest network to installer
- [ ] VIP `192.168.200.5` configured
- [ ] HAProxy (or LB) TCP 6443 → `.10/.11/.12:6443` running

### Phase B — VMware VMs

- [ ] FCOS live ISO available in VMware
- [ ] Three VMs created (CPU/RAM/disk/NIC as above)
- [ ] NICs on `192.168.200.0/24` network
- [ ] DHCP reservations (or equivalent) for `.10` / `.11` / `.12`
- [ ] Confirmed install disk name (`vda` vs `sda`)

### Phase C — ISO install (per VM)

- [ ] control01: kernel args + correct Ignition URL → install → power off
- [ ] Detach ISO; boot from disk
- [ ] control02: same with its Ignition URL
- [ ] control03: same with its Ignition URL

### Phase D — Bootstrap wait

- [ ] control01 SSH up; prepare log shows downloads from `.../artifacts/...`
- [ ] control01 bootstrap completes; join-info becomes 200
- [ ] control02/03 join successfully
- [ ] VIP `readyz` returns ok
- [ ] `kubectl get nodes` shows 3 Ready

### Phase E — Done

- [ ] Admin kubeconfig saved under `/root/kubeops-engine/kube/config`
- [ ] Installer can remain up (artifacts still useful); join-info may stay for rebuilds
- [ ] Document any VMware-specific disk/NIC deviations for the next run

---

## 8. Timing (typical)

| Phase | Approximate duration |
|-------|----------------------|
| ISO write per VM | 3–10 minutes |
| First boot + prepare (CRI-O + binaries) | 2–10 minutes (rpm-ostree may reboot once) |
| Primary `kubeadm init` + Calico | 3–8 minutes |
| Secondary joins | 2–5 minutes after join-info |
| Pods all Running | a few more minutes |

Do not power-cycle aggressively during prepare/bootstrap unless a node is clearly stuck >20 minutes with error logs.

---

## 9. Troubleshooting (VMware-specific)

| Symptom | Likely cause | What to do |
|---------|--------------|------------|
| ISO: cannot fetch Ignition | Guest cannot reach `192.168.222.142:8787` | Fix VMnet/routing/firewall; test `curl` from another VM on same port group |
| Install writes then won’t boot | ISO still attached / wrong boot order | Disconnect ISO; boot disk |
| Wrong disk erased / install fails | `install_dev` wrong (`vda` vs `sda`) | `lsblk` in live env; fix args |
| Prepare stuck downloading | Artifact URL unreachable | From guest: `curl -I http://192.168.222.142:8787/artifacts/v1.31.4/kubeadm` |
| CRI-O flapping | Watchdog (should already be disabled) | Check `/etc/systemd/system/crio.service.d/10-nowatchdog.conf` |
| Secondaries never join | VIP down or join-info never published | Fix HAProxy/VIP; read primary bootstrap log; `curl` join-info |
| Nodes Ready but no Calico | Image pull / CIDR | `kubectl -n kube-system get pods -o wide`; check logs |
| Hostname/IP mismatch | DHCP gave wrong address | Fix reservation; advertise IP in Ignition must match real NIC IP |
| `Permission denied (publickey)` | Wrong private key | Use the key matching what was pasted into the GUI |

Useful guest commands:

```bash
sudo journalctl -u prepare-k8s-node -u kubeops-bootstrap -b --no-pager
sudo cat /etc/kubeops/cluster.env
ip -br addr
curl -I http://192.168.222.142:8787/api/health
```

---

## 10. Security notes for this run

| Secret | Location | Note |
|--------|----------|------|
| Bootstrap token | Embedded in Ignition + `cluster.json` | Treat generate output as secret |
| Certificate key | Same | Needed for control-plane joins |
| Join-info JSON | Installer API after primary init | Mode 0600 on host file |
| SSH access | Keys in Ignition | Protect private key |

Do not commit `cluster.json` / `.ign` with live tokens to public remotes if tokens are still valid.

---

## 11. What this host already prepared for you

As of report generation:

| Item | Status |
|------|--------|
| Ignition set `20261127T060113Z` | Present on disk |
| Installer on `0.0.0.0:8787` | Serving this set |
| Ignition HTTP URLs | Verified **200** for all three nodes |
| Artifact mirror v1.31.4 | Ready |
| Join-info | Cleared (**404**) — ready for a fresh primary publish |
| Guest VMs | **Not created here** — create them in VMware using this report |
| HAProxy / VIP | **You must configure** on the path to `192.168.200.5` before secondary joins |

---

## 12. One-page cheat sheet

```text
Installer:  http://192.168.222.142:8787/
VIP:        192.168.200.5:6443
CNI:        calico / 192.168.0.0/16
K8s:        v1.31.4

control01  192.168.200.10  →  .../ign/control01.kubeops.com.ign
control02  192.168.200.11  →  .../ign/control02.kubeops.com.ign
control03  192.168.200.12  →  .../ign/control03.kubeops.com.ign

ISO append:
  ignition.platform.id=metal
  coreos.inst.install_dev=/dev/vda   # or /dev/sda on VMware
  coreos.inst.ignition_url=<url above>

Keep :8787 up. Detach ISO after install. Wait for markers + 3 Ready nodes.
```

---

*End of VMware installation report for generation `20261127T060113Z`.*
