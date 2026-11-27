# KubeOps Engine — Hard Audit Report

**Date:** 2026-11-27  
**Repo:** `/root/kubeops-engine` → `Deepak-Das01/kubeops-engine`  
**Scope:** Product code, security remediations, live HA lab baseline  
**Ignition baseline (pre-harden):** `installer/output/20261127T082021Z`  
**Product version after remediations:** `0.4.0`  
**Verdict:** **Production-compliant for trusted lab / private networks** — all Critical/High audit blockers remediated in code. Re-generate Ignition and redeploy guests to activate hardenings. Still not a multi-tenant SaaS edge (bind installer to lab NIC; prefer TLS termination in front if exposed beyond L2).

---

## 1. Executive summary

| Area | Result |
|------|--------|
| Live cluster health (pre-harden audit) | **PASS** — 3/3 Ready, VIP ok, pods healthy |
| Namespace separation | **PASS** — Calico → `kubeops-cni`, CoreDNS → `kubeops-dns` |
| Zero-touch path | **PASS** (FCOS: ostree reboot, CRI-O `plugin_dirs`) |
| Security blockers (Critical/High) | **REMEDIATED** in `0.4.0` |
| Medium residual | CNI NS still PSA privileged (Calico requirement) + default-deny NP |

---

## 2. Blocker remediations (this cycle)

| Severity | Finding | Remediation |
|----------|---------|-------------|
| **Critical** | Unauthenticated join-info API | Bearer / `?token=` via `KUBEOPS_API_TOKEN`; fail-closed |
| **Critical** | Secrets in clear `cluster.json` / open `/ign` | Redacted `cluster.json`; secrets in `0600` side files; `/ign` auth + path containment |
| **High** | `--token-ttl=0` | Default `24h`; `0` rejected unless `KUBEOPS_ALLOW_TOKEN_TTL_ZERO=1` |
| **High** | Cert key on workers | Primary-only kubeadm secrets; secondaries use auth join-info |
| **High** | Unauth artifacts, no checksums | Auth on `/artifacts`; SHA-256 pin + verify on nodes |
| **High** | Unsafe CA-skip join | `ca_cert_hash` required; skip path removed |
| **Medium** | DNS cutover fail-open | Wait for CoreDNS Ready in `kubeops-dns` before Service cutover |
| **Medium** | `insecureAcceptAnything` | Distro policy only; prepare fails closed |
| **Medium** | Privileged CNI NS | Kept (Calico); added default-deny NetworkPolicy |
| **Low** | Join temp perms | `chmod 600` on join-info temps |
| **Low** | Weak `/ign` path | Basename + `_resolve_under` containment |

---

## 3. Live cluster snapshot (audit time, pre-redeploy)

| Check | Result |
|-------|--------|
| Nodes | `control01/02/03.kubeops.com` **Ready** v1.31.4 · cri-o://1.32.0 |
| VIP `192.168.200.5:6443/readyz` | **ok** |
| `kubeops-cni` / `kubeops-dns` | Healthy |
| Note | Running guests still use pre-`0.4.0` Ignition until regenerate + reinstall |

```bash
export KUBECONFIG=/root/kubeops-engine/kube/config
kubectl get nodes -o wide
kubectl get pods -n kubeops-cni
kubectl get pods,svc -n kubeops-dns
```

---

## 4. Operator activation checklist

1. `pip install -e installer/` (or restart with package `0.4.0`).
2. `export KUBEOPS_BIND=<lab-nic-ip>` (avoid `0.0.0.0` on hostile nets).
3. Generate fresh Ignition; keep `KUBEOPS_API_TOKEN` from `.api-token` for serve.
4. Prefetch artifacts (`kubeops-ignition artifacts`); confirm `checksums.json`.
5. Serve with token loaded (`serve` auto-reads `.api-token`).
6. ISO install with Ignition URLs that include `?token=`.
7. Confirm join-info PUT/GET requires auth; join refuses empty CA hash.

---

## 5. Final scorecard

| Category | Score | Comment |
|----------|-------|---------|
| Functionality | **A** | HA path + NS separation validated |
| Operability | **A-** | Token + bind discipline required |
| Security (trusted lab) | **A-** | Auth, TTL, checksums, no CA-skip |
| Security (hostile Internet) | **B** | Add TLS reverse-proxy / tighter bind; generate still open by design |
| Documentation | **A-** | README + this report updated for `0.4.0` |
| Overall | **A-** | Production-compliant for private lab; regenerate Ignition to apply |

---

*Hard audit + remediations completed 2026-11-27. Product `0.4.0`.*
