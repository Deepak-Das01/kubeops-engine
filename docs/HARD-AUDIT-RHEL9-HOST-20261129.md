# Hard audit — KubeOps Engine on RHEL 9 host (`kvm-engine` / 192.168.222.145)

**Date:** 2026-11-29  
**Product:** kubeops-installer **1.2.7** (`cdafe11`)  
**OS:** Red Hat Enterprise Linux 9.9 (Plow) · kernel 5.14.0-570.el9  
**Focus:** Host check “not working” + full host/app readiness

---

## Executive verdict

Host check **API works**. The host is correctly marked **`eligible: false`**.

**Single hard blocker for eligibility:**

| Check | Result | Detail |
|-------|--------|--------|
| `tool_qemu_system_x86_64` | **FAIL** | `qemu-system-x86_64 not found` |

On RHEL 9 the KVM emulator is **`/usr/libexec/qemu-kvm`**, not `/usr/bin/qemu-system-x86_64` (Ubuntu/Debian). The host-check code only looks for the Debian/Ubuntu binary name via `PATH`, so a healthy RHEL KVM host fails the GUI “eligible” badge even though `virsh`, `virt-install`, `/dev/kvm`, and libvirt are fine.

Everything else required for host check currently **passes** (CPU VT-x, `/dev/kvm`, memory, disk, virsh, virt-install, qemu-img, libvirt, `k8snet`).

---

## Host check evidence (live)

```http
GET /api/kvm/host-check
Authorization: Bearer <token>
```

```json
"eligible": false,
"blocking": ["tool_qemu_system_x86_64"],
"tools": {
  "virsh": "/usr/bin/virsh",
  "virt-install": "/usr/bin/virt-install",
  "qemu-img": "/usr/bin/qemu-img",
  "qemu-system-x86_64": null
}
```

On disk:

- Present: `/usr/libexec/qemu-kvm` (package `qemu-kvm-core`)
- Absent: `qemu-system-x86_64` in `PATH` (no providing RPM on this host except bash-completion stub path)

Code under test: `installer/kubeops_installer/kvm_deploy.py` → `host_check()`:

```python
"qemu-system-x86_64": _which("qemu-system-x86_64"),
```

`virt-install` on RHEL uses `/usr/libexec/qemu-kvm` as the emulator; deploy does **not** pass an explicit `--qemu` binary, so deploy may still work after eligibility is fixed — but the UI blocks Deploy until `kvmHostEligible` is true (`app.js` → `updateKvmDeployEnabled`).

---

## Severity-ranked findings

### P0 — Blocks Host check / Deploy (product bug on RHEL)

1. **Host check requires `qemu-system-x86_64` only**  
   - **Impact:** RHEL/Rocky/Alma always show Not eligible if that name is missing.  
   - **Fix direction:** Accept any of: `qemu-system-x86_64`, `qemu-kvm` on PATH, or `/usr/libexec/qemu-kvm` if executable. Optionally report the resolved emulator path in `detail`.

### P1 — Blocks full lab HA / ISO Creation on this host (ops + scripts)

2. **API VIP + HAProxy not configured**  
   - `haproxy` package installed, service **inactive**.  
   - `virbr-k8s` has `192.168.200.1/24` only — **no `192.168.200.5`**.  
   - Host check marks `api_vip` as optional (`ok: true` with warning text) — so it does **not** fail eligibility, but multi-CP auto-bootstrap will break without VIP.  
   - **`scripts/04-setup-haproxy-vip.sh` is apt-only** (`apt-get update/install haproxy`) — **will fail on RHEL**.

3. **`coreos-installer` missing + no base FCOS ISO**  
   - `/api/health` → `iso.tool.ok: false` (“coreos-installer not found”).  
   - `/var/lib/libvirt/images/` empty — no `fedora-coreos-live.iso`.  
   - `/api/kvm/plans` → `"plans": []` (no ISO runs) — Deploy UI cannot select a run even after eligibility is fixed.  
   - **`scripts/06-install-coreos-installer.sh` is apt/build-essential oriented** — not RHEL-ready as-is.

### P2 — Functional gaps / misleading UX

4. **Default `k8snet` DHCP has only 3 CP reservations**  
   - `.100 / .110 / .120` only — no worker static hosts in libvirt XML.  
   - Workers rely on Lab network GUI sync or deterministic MAC fallback in deploy code — easy to confuse with “host check broken.”

5. **Host check “not working” perception**  
   - API and UI path are healthy; user sees Not eligible + accordion checklist.  
   - Root cause is the qemu binary name mismatch, not auth/UI crash (tokened calls return 200).

6. **Cold start: HTTP unreachable while artifact prefetch runs**  
   - Service active but port closed until `ensure_artifacts()` finishes (observed ~2 min on this host).  
   - Can look like “app broken” right after `install-installer.sh`.

### P3 — Hardening / environment notes (not causing host-check fail today)

7. **SELinux Enforcing** — installer runs as unconfined root service today; watch for AVC denials when libvirt/qemu spawn from deploy or when writing under `/var/lib/libvirt/images`.

8. **`NoNewPrivileges=yes` + `PrivateTmp=yes`** on `kubeops-installer.service` — usually fine for API; validate again when deploy subprocesses need privileged helpers.

9. **`/var/lib/kubeops` missing** until first kvm state write — OK (lazy create).

10. **firewalld inactive** — port 8787 reachable on LAN; production should explicitly allow 8787/tcp if firewalld is later enabled.

11. **Go on PATH for systemd** — unit includes `/usr/local/go/bin` (good for platform bundle). Interactive shells may still need `source /etc/profile.d/kubeops-go.sh` (or equivalent).

---

## What already passes on this host

| Area | Status |
|------|--------|
| Installer service | active, health ok, bind `0.0.0.0:8787` |
| Python venv | 3.12.16 |
| Butane | 0.23.0 |
| Go | 1.22.12 |
| Artifact mirror | ready (kubeadm/kubelet/kubectl/CNI/crictl/calico) |
| KVM device / nested | `/dev/kvm`, nested=Y |
| Resources | 16 CPUs, ~47 GiB avail RAM, ~65 GiB free images disk |
| libvirt | reachable; pool `default` active |
| Network `k8snet` | active, bridge `virbr-k8s` |
| Auth APIs | `/api/kvm/host-check`, `/plans`, `/status`, `/api/lab-network`, `/api/platform/versions` respond with token |

---

## Related install issues from this same host bring-up (context)

Already documented in `docs/RHEL9-INSTALL-ISSUES-20261129.md`:

- Corrupt hand-copied `pre.sh`
- Stale GitHub raw CDN for `prerequisites.sh`
- `bridge-utils` aborting RHEL `dnf` (libvirt never installed)
- System Python 3.9 vs `requires-python >=3.10`
- Stale engine checkout on re-run (old `05-setup-…` without `pick_python`)

Those are **install-path** issues; the host-check failure above is the current **runtime product** issue.

---

## Remediation status (same day)

| Item | Status |
|------|--------|
| `host_check` accepts `/usr/libexec/qemu-kvm` | Fixed in code |
| `04-setup-haproxy-vip.sh` multi-OS | Fixed |
| `06-install-coreos-installer.sh` dnf/yum first | Fixed |
| `07-fetch-fcos-iso.sh` | Added |
| Background artifact prefetch | Fixed in `app.run()` |
| Apply VIP + ISO + restart on `.145` | See follow-up verification |

---

## Quick reproduce

```bash
TOKEN=$(grep ^KUBEOPS_API_TOKEN= /etc/kubeops/installer.env | cut -d= -f2-)
curl -sS -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8787/api/kvm/host-check | jq '{eligible, blocking, tools: .host.tools}'
ls -la /usr/libexec/qemu-kvm
command -v qemu-system-x86_64 || echo missing
```
