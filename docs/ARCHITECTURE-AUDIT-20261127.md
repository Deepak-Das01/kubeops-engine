# KubeOps Engine — Full Architecture Audit

**Date:** 2026-11-27  
**Product:** KubeOps Engine **1.0.7** (stable)  
**Live reference cluster:** `kp1.node` / `kp2.node` / `kp3.node` (Ignition `20261127T105558Z`)  
**Auditor scope:** Code + live HA lab (KVM + FCOS + CRI-O + kubeadm)  
**Verdict:** **PASS with findings** — production-auth zero-touch HA path validated; telemetry rename complete; residual hardening items listed below.

---

## 1. Executive summary

KubeOps Engine is a **host-side Ignition factory + authenticated bootstrap API** that zero-touches Fedora CoreOS guests into a multi control-plane Kubernetes cluster (CRI-O, kubeadm, Calico in `kubeops-cni`, CoreDNS in `kubeops-dns`).

Live validation on this host:

| Layer | Result |
|-------|--------|
| 3× CP Ready (`v1.31.4`, CRI-O) | **PASS** |
| HA VIP `192.168.200.5:6443/readyz` | **PASS** |
| CNI / DNS namespaces | **PASS** |
| Installer auth (Bearer / `?token=`) | **PASS** |
| Progress timeline (Ignition → Ready) | **PASS** |
| Static telemetry pods `kubeops-telemetry/*` | **PASS** (renamed from `kubeops-progress`) |

---

## 2. System context diagram

```text
┌─────────────────────────── Ubuntu KVM host ───────────────────────────┐
│  virt / k8snet (virbr-k8s 192.168.200.0/24)                            │
│  HAProxy VIP 192.168.200.5:6443 ──► kp1/2/3:6443                       │
│  FastAPI installer :8787  (auth)                                       │
│    /ign  /artifacts  /api/cluster/join-info  /api/cluster/progress     │
│    GUI Progress panel                                                  │
│  Optional rootfs HTTP :8000                                            │
└───────────────┬───────────────────────────┬────────────────────────────┘
                │ Ignition URL + artifacts  │ progress PUT/POST
                ▼                           ▼
┌─ FCOS CP guests (kp1/kp2/kp3) ────────────────────────────────────────┐
│  Ignition → prepare-k8s-node.service → kubeops-bootstrap.service       │
│  systemd kubeops-telemetry.timer (pre-kubelet gap filler)              │
│  kubeadm init/join + CNI + DNS relocate                                │
│  static pod kubeops-telemetry (ns kubeops-telemetry) post-kubelet      │
└───────────────────────────────────────────────────────────────────────┘
```

---

## 3. Logical architecture (components)

### 3.1 Host product (`installer/`)

| Component | Role |
|-----------|------|
| `generator.py` | Butane → Ignition; embeds scripts, `cluster.env`, CP-only telemetry units |
| `app.py` | FastAPI GUI + authenticated APIs + `/ign` start-detection |
| `progress.py` | `.node-progress.json` store; phase monotonicity |
| `mirror.py` | Prefetch kube/CNI artifacts + SHA-256 |
| `security.py` | Bearer / `?token=` fail-closed helpers |
| `models.py` | ClusterSpec / NodeSpec validation |
| `cli.py` | `kubeops-ignition generate|serve|artifacts|zip` |
| static UI | Wizard + live **Control-plane progress** panel |

### 3.2 Guest runtime (embedded by Ignition)

| Unit / path | Role |
|-------------|------|
| `prepare-k8s-node.service` | rpm-ostree CRI-O, binaries, checksum verify |
| `kubeops-bootstrap.service` | kubeadm init/join, CNI, DNS, join-info publish |
| `report-progress.sh` | Best-effort phase PUT to installer |
| `kubeops-telemetry.timer` | CP-only gap filler before/during bootstrap |
| `kubeops-telemetry` static pod | Post-kubelet Ready/CNI/etcd heartbeats (wget POST) |

### 3.3 Namespaces (cluster)

| Namespace | Purpose |
|-----------|---------|
| `kube-system` | etcd / API / controller / scheduler / proxy |
| `kubeops-cni` | Calico (privileged PSA + default-deny NP) |
| `kubeops-dns` | Relocated CoreDNS; preserves `kube-dns` ClusterIP |
| `kubeops-telemetry` | Per-CP static telemetry pods |

### 3.4 Telemetry rename (1.0.7)

| Before | After |
|--------|-------|
| Pod `kubeops-progress` in `kube-system` | Pod **`kubeops-telemetry`** in **`kubeops-telemetry`** |
| Manifest `…/kubeops-progress.yaml` | `…/kubeops-telemetry.yaml` |
| Scripts `kubeops-progress-*.sh` | `kubeops-telemetry-*.sh` |
| Mirror name `kubeops-progress-kpN.node` | **`kubeops-telemetry-kpN.node`** |

Live:

```text
kubeops-telemetry   kubeops-telemetry-kp1.node   1/1 Running
kubeops-telemetry   kubeops-telemetry-kp2.node   1/1 Running
kubeops-telemetry   kubeops-telemetry-kp3.node   1/1 Running
```

---

## 4. Control flows

### 4.1 Install / bootstrap

1. Generate Ignition (seeds CP progress rows = `pending`).
2. Keep installer up with `KUBEOPS_API_TOKEN`.
3. ISO fetches `/ign/<host>.ign?token=` → phase **`ignition_fetched`** (install started).
4. Guest prepare → progress hooks + telemetry timer.
5. Primary: `kubeadm init` → CNI → DNS → PUT join-info (token, cert-key, **required** CA hash).
6. Secondaries: poll join-info → `kubeadm join --control-plane`.
7. Write `kubeops-telemetry` static pod; heartbeats → dashboard `ready` + conditions.

### 4.2 Progress phase model

`pending` → `ignition_fetched` → `booting` → `preparing` → `prepared` → `init`|`joining` → `cni` → `dns` → `ready` (`failed` sticky until recovery)

API:

- `GET|DELETE /api/cluster/progress`
- `PUT|POST /api/cluster/nodes/{hostname}/progress` (POST required for busybox wget)

---

## 5. Security posture

| Control | Status | Notes |
|---------|--------|-------|
| API auth fail-closed | **OK** | join-info, artifacts, `/ign`, progress, downloads |
| Generate open | **Accept** | Needed for UI bootstrap; bind to lab NIC (`KUBEOPS_BIND`) |
| Primary-only bootstrap secrets in Ignition | **OK** | Secondaries fetch via auth API |
| Finite bootstrap token TTL (default 24h) | **OK** | `ttl=0` blocked by default |
| Join requires `ca_cert_hash` | **OK** | Unsafe CA skip removed |
| Artifact SHA-256 pin/verify | **OK** | Quoted JSON in `cluster.env` |
| Image policy (no insecureAcceptAnything) | **OK** | Distro `policy.json` only |
| Secret side-files `0600`, excluded from zip | **OK** | `.api-token`, `.cluster-secrets.json` |
| Progress store mode `0600` | **OK** | `.node-progress.json` |
| Telemetry pods hostPath `/` read-only | **OK** | Still powerful; CP-only |
| Busybox wget POST (no host curl in container) | **OK** | Dynamic libcurl unavailable in busybox |

---

## 6. Findings (severity ordered)

### High

| ID | Finding | Status / recommendation |
|----|---------|-------------------------|
| H1 | Docker Hub Calico pulls can stall Init containers | Observed; mitigate with pre-pull / mirror. Prefer private mirror in air-gapped labs. |
| H2 | Installer process can die leaving VMs without join-info/artifacts | Operational: supervise `kubeops-ignition serve` (systemd unit on host). |

### Medium

| ID | Finding | Status / recommendation |
|----|---------|-------------------------|
| M1 | Early telemetry agent could overwrite newer detail/percent | Mitigated in `progress.py` (phase-gated updates) + agent ordering. |
| M2 | Static pod initially used host `curl`/`grep` (broken in busybox) | Fixed: busybox wget **POST** + host `kubectl` only. |
| M3 | `/api/generate` unauthenticated | Documented trade-off; require `KUBEOPS_BIND` to trusted interface; optional future: auth after first token. |
| M4 | VIP/HAProxy/DNAT are host ops outside Ignition | Keep `scripts/04-setup-haproxy-vip.sh` in runbooks; document as hard HA prerequisite. |

### Low

| ID | Finding | Status / recommendation |
|----|---------|-------------------------|
| L1 | Progress percent can plateau at 95 until static-pod conditions land | Expected; static pod sets 100 + conditions. |
| L2 | Worker telemetry out of scope | By design (CP-only). |
| L3 | Telemetry image `busybox:1.36` pulls from Docker Hub | Prefetch/cache on nodes or mirror; already IfNotPresent after first pull. |
| L4 | Legacy `kubeops-progress` naming | Removed in 1.0.7; live cluster cleaned. |

---

## 7. Scorecard

| Area | Grade | Comment |
|------|-------|---------|
| Zero-touch bootstrap | **A** | Validated end-to-end HA |
| Auth / secrets | **A-** | Strong; generate endpoint still open by design |
| Supply chain (artifacts) | **A-** | Checksums + auth; CNI images still public registry |
| Observability / telemetry | **A** | Hybrid path + dashboard; renamed cleanly |
| HA / networking | **B+** | Works; host VIP/LB still manual |
| Operability | **B+** | Need supervised installer + Calico pull strategy |
| Documentation | **A-** | README + this audit |

**Overall: A- / PASS**

---

## 8. Live cluster snapshot (audit time)

```text
NAME       STATUS   ROLES           VERSION   INTERNAL-IP
kp1.node   Ready    control-plane   v1.31.4   192.168.200.10
kp2.node   Ready    control-plane   v1.31.4   192.168.200.11
kp3.node   Ready    control-plane   v1.31.4   192.168.200.12

Namespaces: kubeops-cni · kubeops-dns · kubeops-telemetry
VIP readyz: ok
```

Verify commands:

```bash
export KUBECONFIG=/root/kubeops-engine/kube/config
kubectl get pods -n kubeops-telemetry -o wide
kubectl get pods -n kubeops-cni,kubeops-dns
curl -sk https://192.168.200.5:6443/readyz; echo
```

---

## 9. Recommendations (next)

1. Host **systemd unit** for `kubeops-ignition serve` with `KUBEOPS_API_TOKEN` / `KUBEOPS_BIND`.
2. Prefetch/mirror Calico images into the artifact path or a local registry.
3. Regenerate Ignition for new clusters so guests embed `kubeops-telemetry-*` scripts natively (live kp* nodes were hotpatched).
4. Optional: worker telemetry later under the same `kubeops-telemetry` namespace pattern.
5. Commit/tag **1.0.7** after review.

---

## 10. Conclusion

Architecture is coherent: **Ignition-first, auth-gated bootstrap, host mirror, HA VIP, dedicated CNI/DNS/telemetry namespaces**. The kp* redeploy proved the progress pipeline from Ignition fetch through Ready, and the telemetry static pods are correctly named **`kubeops-telemetry`** in namespace **`kubeops-telemetry`**.

Residual risk is operational (installer uptime, public image pulls), not structural design failure.
