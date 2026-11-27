# KubeOps Engine — Hard Audit Report

**Date:** 2026-11-27  
**Repo:** `/root/kubeops-engine` → `Deepak-Das01/kubeops-engine`  
**Scope:** Product code (uncommitted delta + runtime), live HA lab cluster, security review  
**Ignition under test:** `installer/output/20261127T082021Z`  
**Verdict:** **Lab-ready / not production-hardened** — functional HA zero-touch works; critical network-exposed secret surfaces remain by design for lab convenience.

---

## 1. Executive summary

| Area | Result |
|------|--------|
| Live cluster health | **PASS** — 3/3 Ready, VIP ok, pods healthy |
| Namespace separation | **PASS** — Calico → `kubeops-cni`, CoreDNS → `kubeops-dns` |
| Zero-touch path | **PASS** (with FCOS hardenings: ostree reboot, CRI-O `plugin_dirs`) |
| Security (lab threat model) | **FAIL for production** — 2 Critical, 4 High, 3 Medium, 2 Low |
| Code packing | Changes committed/pushed with this report |

---

## 2. Live cluster snapshot (audit time)

| Check | Result |
|-------|--------|
| Nodes | `control01/02/03.kubeops.com` **Ready** v1.31.4 · cri-o://1.32.0 |
| VIP `192.168.200.5:6443/readyz` | **ok** |
| `kubeops-cni` | 4/4 Running (3× calico-node + controllers) |
| `kubeops-dns` | 2/2 CoreDNS Running · `kube-dns` ClusterIP `10.96.0.10` |
| Calico/CoreDNS in `kube-system` | **None** |
| Control-plane pods (`kube-system`) | All Running (etcd/API/CM/scheduler/proxy ×3) |
| Installer `:8787` | Healthy · artifacts ready · join-info present |
| VMs | `control01/02/03` running on libvirt `k8snet` |

```bash
export KUBECONFIG=/root/kubeops-engine/kube/config
kubectl get nodes -o wide
kubectl get pods -n kubeops-cni
kubectl get pods,svc -n kubeops-dns
```

---

## 3. Product delta audited (packed)

| Change | Purpose |
|--------|---------|
| CNI install into **`kubeops-cni`** | Calico/Flannel out of `kube-system` |
| CoreDNS relocate to **`kubeops-dns`** | Preserve `kube-dns` ClusterIP |
| CRI-O `plugin_dirs = ["/opt/cni/bin"]` | Fix FCOS RO `/usr/libexec/cni` fatal |
| rpm-ostree **staged + reboot** (not apply-live-only) | Survive guest/host reboot |
| Stale prepare-marker recovery | Re-prepare if cri-o package missing |
| prepare unit: remove `ConditionPathExists` gate; restart on failure | Recoverability |
| UI: remove hero CTAs + topbar hint | Cleaner installer UX |
| Docs: VMware + KVM reports | Operator runbooks |

Files: `bootstrap-cluster.sh` (installer+bin), `prepare-k8s-node.sh` (installer+bin), `generator.py`, `static/index.html`, `static/app.js`, `docs/*`.

---

## 4. Functional / ops audit

| Item | Status | Notes |
|------|--------|-------|
| Ignition generate → serve → ISO → join | Pass | Validated on KVM with `20261127T082021Z` |
| Host artifact mirror preferred | Pass | Nodes pull `192.168.222.142:8787/artifacts` |
| HA VIP + HAProxy | Pass | Required before secondary joins |
| Guest→installer reachability | Pass | Needs INPUT allow + optional DNAT hairpin for ens33 IP |
| FCOS CRI-O start | Pass after `plugin_dirs` fix | Without it: `mkdir /usr/libexec/cni: read-only` |
| Ostree layering durability | Pass after reboot strategy | apply-live-only previously lost cri-o after reboot |
| bin/ vs installer script sync | Pass | Diff clean at audit time |
| `.gitignore` secrets | Pass | `output/`, `.join-info.json`, `artifacts/`, `kube/config` ignored |
| README product doc | Partial | Still thin on `kubeops-cni`/`kubeops-dns` (see packed docs) |

---

## 5. Security audit (hard)

Security Review of uncommitted changes: [Review](fccf5329-21f3-4126-907e-ff5f03940aec)

| Severity | Location | Finding |
|----------|----------|---------|
| **Critical** | `app.py` join-info API | Unauthenticated PUT/GET/DELETE on `0.0.0.0` exposes/allows poisoning of bootstrap **token + certificate_key** |
| **Critical** | `generator.py` + `/ign/*` | Same secrets in cleartext Ignition/`cluster.json` over HTTP |
| **High** | `bootstrap-cluster.sh` init | `--token-ttl=0` → non-expiring bootstrap token |
| **High** | `generator.py` cluster.env | Workers also embed `KUBEOPS_CERTIFICATE_KEY` (CP join material) |
| **High** | `/artifacts` + mirror | Unauthenticated HTTP binary mirror, **no checksums** → supply-chain RCE if host net compromised |
| **High** | join fallback | Empty CA hash → `--discovery-token-unsafe-skip-ca-verification` |
| **Medium** | `kubeops-cni` NS | Whole-namespace PSA **privileged** |
| **Medium** | `relocate_coredns` | Deletes old Service before proving new DNS healthy; fail-open WARNING |
| **Medium** | prepare policy fallback | `insecureAcceptAnything` if no FCOS policy.json |
| **Low** | `/tmp/kubeops-join-info.json` | Not chmod 600 |
| **Low** | `/ign/{name}` | Weaker path containment than `/api/download` |

### Positive hardening observed

- CRI-O forced to `/opt/cni/bin` (FCOS-safe).  
- Watchdog disabled for early-boot CRI-O stability.  
- Flexvolume remapped to writable path.  
- Curl retries + kubeadm init/join retries.  
- Gitignore excludes generate output and join-info.

### Lab vs production

This product is a **lab/automation engine**. Critical findings are acceptable only on an isolated lab network with trusted operators. **Do not** expose `:8787` to untrusted networks.

**Priority remediations (future):**

1. AuthN/TLS for join-info; bind installer to lab bridge; auto-expire join-info.  
2. Do not embed cert key on workers; short-TTL tokens; omit secrets from `cluster.json`.  
3. Pin artifact checksums in Ignition and verify before `chmod +x`.

---

## 6. Risk register (ops)

| Risk | Likelihood | Impact | Mitigation in tree / lab |
|------|------------|--------|---------------------------|
| Installer serves stale Ignition dir | Med | Wrong cluster config | Verify served SHA == generate output before ISO |
| Guest cannot reach serve IP | Med | ISO/bootstrap fail | Route/DNAT/firewall to `:8787` |
| VIP down during joins | Med | Secondaries hang | Start HAProxy before bootstrap |
| Ostree reboot mid-wait | Med | Domains shut off | Auto `virsh start` after power-off |
| DNS cutover blip | Low–Med | Brief DNS loss | Relocate only after CNI Ready (future) |

---

## 7. Compliance with stated product goals

| Goal | Met? |
|------|------|
| Zero-touch after Ignition | Yes (lab path) |
| HA 3-CP + Calico | Yes |
| Host artifact mirror | Yes |
| CNI in dedicated NS | Yes (`kubeops-cni`) |
| CoreDNS in dedicated NS | Yes (`kubeops-dns`) |
| Production multi-tenant security | **No** |

---

## 8. Packing inventory

Committed/pushed with this audit cycle:

- Bootstrap/prepare hardenings + namespace moves  
- Generator env (`KUBEOPS_CNI_NAMESPACE`, `KUBEOPS_DNS_NAMESPACE`)  
- UI cleanup  
- Docs: VMware install, KVM test, **this hard audit**

Not packed (gitignored by design): `installer/output/`, `installer/artifacts/`, `kube/config`, `.join-info.json`, SSH private keys.

---

## 9. Final scorecard

| Category | Score | Comment |
|----------|-------|---------|
| Functionality | **A** | HA cluster green; namespaces correct |
| Operability | **B+** | Needs careful host VIP/installer hygiene |
| Security (lab) | **C** | Explicit trust-the-LAN model |
| Security (prod) | **F** | Must not ship as-is to hostile nets |
| Documentation | **B** | Strong runbooks; product README lagging NS details |
| Overall (lab product) | **B** | Ship for lab; schedule secret/API hardening |

---

*Hard audit completed 2026-11-27. Cluster verified Ready with `kubeops-cni` + `kubeops-dns`.*
