# Observe-only report — `20261128-kubeops-ha` ISO boot cluster

**Date:** 2026-11-28 (host local / UTC)  
**Mode:** Observation + HAProxy align only — **no** guest SSH, no VM create/destroy, no Ignition patch, no platform redeploy  
**Generate dir:** `/root/kubeops-engine/installer/output/20261128-kubeops-ha`  
**Engine:** `a7a1ef5` (1.2.2)  
**Platform clone:** local `19315a9`, **behind** `origin/main` by 1 (`2a51e16` Harden FCOS/CRI-O)  

---

## 1. Cluster shape (from generate)

| Field | Value |
|-------|--------|
| Cluster name | `kubeops-ha` |
| Generated at | `2026-11-28T13:44:17Z` |
| CNI / pod CIDR | Flannel / `10.244.0.0/16` |
| Kubernetes | `v1.31.4` |
| API endpoint | `192.168.200.5:6443` |
| Platform toggle | **on** (`install_kubeops_platform: true`) |
| Untaint CPs | **off** (`untaint_control_planes: false`) |
| Auto bootstrap | true |
| Join / artifacts | `http://192.168.222.142:8787/...` (Bearer) |

| Node | Role | Planned IP | ISO |
|------|------|------------|-----|
| `c01.kubeops.com` | control-plane (primary) | `.100` | ~922 MiB |
| `c02.kubeops.com` | control-plane (secondary) | `.101` | ~922 MiB |
| `c03.kubeops.com` | control-plane (secondary) | `.102` | ~922 MiB |
| `w01.kubeops.com` | worker | `.110` | ~922 MiB |
| `w02.kubeops.com` | worker | `.111` | ~922 MiB |

**Ignition platform injection (good vs prior lab-ha):**  
`install-platform` + `kubeops-platform.service` present on **c01/c02/c03**; absent on workers (expected).  
`KUBEOPS_EXPECTED_CONTROL_PLANES=3` and `KUBEOPS_CP_HOSTNAMES=c01…,c02…,c03…` set on all nodes’ `cluster.env`.

**Monitor at snapshot:** 3 CP rows seeded `pending 0%` (workers not in progress store by design). `join_info: false`. No libvirt domains running.

---

## 2. Host actions performed (allowed)

| Action | Result |
|--------|--------|
| HAProxy + API VIP refresh | `192.168.200.5:6443` → `.100` / `.101` / `.102` |
| VIP on `virbr-k8s` | present; `haproxy` + `kubeops-api-vip` **active** |

No other intervention.

---

## 3. Issue register (resolve later)

Severity: **P0** blocks happy-path boot/join/platform · **P1** likely break or flaky · **P2** ops/docs debt · **P3** polish.

### P0 — DHCP / hostname / IP mismatch (workers + CP names)

| Item | Detail |
|------|--------|
| **Symptom risk** | Guests may not get the IPs baked into Ignition/`KUBEOPS_ADVERTISE_IP`; kubeadm advertise/join and Monitor IP fields diverge. |
| **Evidence** | libvirt `k8snet` still reserves: `control01/02/03` → `.100/.101/.102`, single `worker01` → **`.130`**. Generate expects hostnames **`c01/c02/c03/w01/w02`** and workers **`.110` / `.111`**. No DHCP host entries for `.110`/`.111` or `c0x` names. |
| **Owner** | Host ops / engine lab net (`k8snet.xml`) |
| **Later fix** | Redefine `k8snet` DHCP statics to match generate (MACs + `c01…` / `w01…` / `.110`/`.111`); boot VMs with matching MACs. |

### P0 — Platform artifact bundle stale vs platform `main`

| Item | Detail |
|------|--------|
| **Symptom risk** | Cluster installs **old** operators/images; team FCOS fixes (FQ images, CP tolerations, podman-first, multi-IP OIDC) **not** in the bundle used at generate time. |
| **Evidence** | Bundle mtime `2026-11-28 06:31` (~166 MiB). Platform remote commit `2a51e16` (*Harden platform install for Fedora CoreOS / CRI-O*) not pulled locally. |
| **Owner** | Platform rebuild + engine `ensure_platform_bundle(force=True)` before next generate |
| **Later fix** | `git pull` platform → rebuild operators → regenerate engine platform bundle → **re-generate ISOs** (current ISOs embed old install script + serve old tarball). |

### P1 — CP `NoSchedule` + platform workloads (untaint off)

| Item | Detail |
|------|--------|
| **Symptom risk** | Dex/dashboard/metrics/operators **Pending** on CP-only phases until workers join **or** platform images include CP tolerations (in unreleased bundle) **or** untaint toggle on. |
| **Evidence** | `untaint_control_planes: false`. Workers exist in this design (`.110/.111`) so long-term OK once workers Ready; early platform deploy (after 3 CPs Ready, **before** workers) can still Pending. |
| **Owner** | Engine toggle default / platform tolerations in new bundle |
| **Later fix** | Pull platform `2a51e16` **or** regenerate with untaint on **or** delay platform until workers Ready (product change). |

### P1 — Console / Dex NodePort reachability from laptop

| Item | Detail |
|------|--------|
| **Symptom risk** | HAProxy VIP fronts **:6443 only**. Console `:30443` / Dex `:32056` are per-node; OIDC issuer/redirect/cookie domains historically single-IP. |
| **Evidence** | Prior lab needed DNAT + OIDC retarget to `192.168.222.142`. Platform `2a51e16` widens multi-IP redirects (not in current bundle). |
| **Owner** | Host port-forward + platform OIDC after new bundle |
| **Later fix** | After cluster up: DNAT 30443/32056; or SOCKS; or rebuild with multi-IP OIDC. |

### P1 — CRI-O `cni0` / `10.85` vs Flannel (mitigated in Ignition, watch live)

| Item | Detail |
|------|--------|
| **Symptom risk** | `FailedCreatePodSandBox` if default CRI-O bridge wins before Flannel. |
| **Evidence** | Embedded `prepare`/`bootstrap`/`platform` scripts include `clear_crio_default_cni0` + `20-no-default-cni0` unit. |
| **Owner** | Engine (done in 1.2.2) — **verify on first CP after boot** |
| **Later fix** | If seen live: confirm `/etc/cni/net.d/` has no `100-crio-bridge`; `cni0` is `10.244.x.1/24`. |

### P2 — Monitor does not seed worker progress rows

| Item | Detail |
|------|--------|
| **Symptom risk** | UI shows 3 CPs only; workers invisible on Monitor Host. |
| **Evidence** | Progress API `node_count=3` after generate (CP-only telemetry design). |
| **Owner** | Engine product |
| **Later fix** | Optional worker progress or document “CP-only Monitor”. |

### P2 — Workers carry `KUBEOPS_INSTALL_PLATFORM=1` without platform unit

| Item | Detail |
|------|--------|
| **Symptom risk** | Low (no unit on workers). Env flag alone should not run install. |
| **Evidence** | Worker `.bu`: no `install-platform` file / no `kubeops-platform.service`; env still `INSTALL_PLATFORM=1`. |
| **Owner** | Engine generator hygiene |
| **Later fix** | Set `KUBEOPS_INSTALL_PLATFORM=0` on workers in `cluster.env`. |

### P2 — Platform bundle missing from checksums index (observe)

| Item | Detail |
|------|--------|
| **Symptom risk** | Integrity verify may skip platform tarball if key absent from `checksums.json`. |
| **Evidence** | Quick scan of top-level checksum keys found no `platform` entry (confirm nested path on resolve). |
| **Owner** | Engine `platform_bundle` / mirror |
| **Later fix** | Ensure bundle SHA recorded in `checksums.json` and verified on fetch. |

### P2 — Installer artifacts list omits Flannel / platform in `/api/health` “present”

| Item | Detail |
|------|--------|
| **Symptom risk** | Cosmetic / confusion; Flannel may still be fetched by URL at bootstrap. |
| **Evidence** | Health `present` lists kube binaries, cni-plugins, crictl, calico yaml — not flannel yaml / platform tarball. |
| **Owner** | Engine mirror/health |
| **Later fix** | Include flannel + platform in artifact status when platform toggle on. |

### P3 — Hostname rename vs prior lab (`control0x` → `c0x`)

| Item | Detail |
|------|--------|
| **Symptom risk** | Ops confusion; leftover DHCP hostnames; docs/scripts still say control01. |
| **Evidence** | Generate uses `c01…`; DHCP XML still `control01…`. |
| **Owner** | Ops naming consistency |

### P3 — ISOs are secrets

| Item | Detail |
|------|--------|
| **Note** | Each ISO embeds Ignition + API token; treat as credentials (UI warning). Rotate token if ISOs leak. |

---

## 4. Embedded script sanity (c01 Ignition — no runtime proof)

| Script | CNI `cni0` guard | Platform wait-all-CPs / preload | Telemetry primary vs secondary gate |
|--------|------------------|----------------------------------|-------------------------------------|
| prepare | yes | n/a | n/a |
| bootstrap | yes | n/a | n/a |
| install-kubeops-platform | yes | yes | n/a |
| kubeops-telemetry-agent | n/a | images marker aware | yes (primary install marker / secondary ready) |

---

## 5. Expected bootstrap sequence (when ISOs are booted)

1. ISO auto-install → reboot from disk.  
2. `prepare-k8s-node` → CRI-O/kubeadm (possible rpm-ostree reboot).  
3. `kubeops-bootstrap`: c01 `init` + CNI + DNS + join-info; c02/c03/w01/w02 join via VIP.  
4. **Requires** HAProxy VIP (done) + DHCP/IP alignment (**open P0**).  
5. Platform: all CPs preload; primary waits for 3 CP Ready then deploys — **bundle freshness P0** and **taint P1** apply.  
6. Workers Ready → general scheduling even with untaint off.

---

## 6. Recommended resolve order (later — do not start now)

1. Fix `k8snet` DHCP to `c01/c02/c03` + `w01/w02` at `.100–.102` / `.110–.111` with stable MACs.  
2. `git pull` kubeops-platform → rebuild → force engine platform bundle → **regenerate ISOs**.  
3. Boot five machines from new ISOs; confirm VIP `/readyz`, three CP Ready, two workers Ready.  
4. Validate `cni0` is Flannel; no `ImageInspectError`; console `:30443` + Dex.  
5. Laptop access: DNAT or multi-IP OIDC from new platform.  
6. Close P2 generator/health/checksum hygiene in a follow-up engine PR.

---

## 7. Snapshot checklist (at report time)

| Check | Status |
|-------|--------|
| 5× ISOs present under `20261128-kubeops-ha` | yes |
| Platform on all three CP Ignitions | yes |
| HAProxy → `.100/.101/.102` | yes (updated) |
| VIP `.5` up | yes |
| VMs running | **no** (none defined) |
| join-info published | no |
| Platform repo up to date | **no** (behind 1) |
| DHCP aligned to generate | **no** |

---

*End of observe-only report. No guest or VM changes were made beyond HAProxy/VIP refresh.*
