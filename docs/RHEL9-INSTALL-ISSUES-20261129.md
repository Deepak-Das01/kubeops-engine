# KubeOps Engine install notes — RHEL 9 host (2026-11-29)

**Target host:** `kvm-engine` / `192.168.222.145`  
**OS:** Red Hat Enterprise Linux 9.9 (Plow)  
**Outcome:** Install succeeded after several script/host fixes; installer **1.2.7** active on `:8787`.  
**Engine tip at success:** `cdafe11`

This run was the first real multi-OS validation of `scripts/prerequisites.sh` on RHEL (previous soak was Ubuntu only).

---

## Issue timeline (what broke, in order)

### 1. Hand-copied `pre.sh` was corrupt (syntax error)

**Symptom**

```text
/root/pre.sh: line 1: syntax error near unexpected token `('
ps Engine — multi-OS host prerequisites (Ubuntu/Debian + Fedora/RHEL family).
```

**Cause**

- Missing `#!/bin/bash`.
- First comment line truncated: `# KubeOps Engine…` became `ps Engine…` (leading `# KubeO` lost during copy/paste).
- File was double-spaced (~482 lines vs ~241); content otherwise mostly intact.

**Fix**

- Do not hand-paste the script into a text file.
- Fetch from git / commit-pinned raw URL, or copy from a known-good tree.

---

### 2. GitHub `raw.githubusercontent.com` served a stale `prerequisites.sh`

**Symptom**

- After a fix was pushed to `main`, `curl …/main/scripts/prerequisites.sh` on the RHEL host still downloaded the **old** body (`bridge-utils` still in the required `dnf` line).
- Local `git ls-remote` already showed the new commit; host `md5sum` matched the pre-fix file.

**Cause**

- CDN / raw-content cache lag for the `main` branch tip.

**Fix / workaround**

- Pin by commit SHA when curling:

  ```bash
  curl -fsSL https://raw.githubusercontent.com/Deepak-Das01/kubeops-engine/<commit>/scripts/prerequisites.sh -o /root/prerequisites.sh
  ```

- Or `scp` / `git clone` / `git pull` instead of raw `main`.
- Always `bash -n` and `grep` for known markers (e.g. `python3.12`, absence of required `bridge-utils` on the fedora path) before running.

---

### 3. `bridge-utils` does not exist on RHEL 9 — whole `dnf` transaction failed

**Symptom**

```text
No match for argument: bridge-utils
Error: Unable to find a match: bridge-utils
==> enabling libvirtd
Failed to enable unit: Unit file libvirtd.service does not exist.
```

**Cause**

- Early `install_packages_fedora()` listed `bridge-utils` in the **required** package set (Debian/Ubuntu name).
- On RHEL 9 that name is unavailable; one bad NEVRA fails the entire transaction.
- Script used `|| true` on that install, so it continued anyway — **libvirt packages were never installed**, then `systemctl enable libvirtd` failed.

**Fix (in repo)**

- Required RHEL packages: `libvirt`, `libvirt-daemon*`, `qemu-kvm`, `iproute`, etc. — **no** `bridge-utils`.
- Bridge tooling on RHEL comes from `iproute` (`bridge` / `ip link`).
- Do not swallow failures on the required package set.

**Commits:** `148d6e5`, `1cc70ca`

---

### 4. `genisoimage` / `mkisofs` naming on RHEL 9

**Symptom**

- Optional ISO helper packages missing under Debian names; `xorriso` available and installable.

**Cause**

- Package names differ by distro/release.

**Fix**

- Try `genisoimage` → `mkisofs` → `xorriso` as fallbacks (warn if none).

---

### 5. System Python on RHEL 9 is 3.9; installer requires ≥ 3.10

**Symptom**

```text
ERROR: Package 'kubeops-installer' requires a different Python: 3.9.25 not in '>=3.10'
```

(venv path showed `…/python3.9/site-packages`)

**Cause**

- `installer/pyproject.toml`: `requires-python = ">=3.10"`.
- RHEL 9 default `python3` → **3.9**.
- `05-setup-installer-service.sh` originally always ran `python3 -m venv`.

**Fix (in repo)**

- `prerequisites.sh` installs `python3.12` (fallback `python3.11`) on the fedora/RHEL path.
- `05-setup-installer-service.sh` picks `python3.12` / `3.11` / `3.10` / compatible `python3`, and **recreates** a venv if it is &lt; 3.10.

**Host packages used:** `python3.12`, `python3.12-pip` (AppStream).  
**Commit:** `cdafe11`

---

### 6. Re-running `/root/prerequisites.sh` after Python 3.12 install still used old engine scripts

**Symptom**

- `python3.12` was installed successfully.
- Re-run of `./prerequisites.sh` still built/used a **3.9** venv and failed the same `requires-python` check.
- Log did **not** show `creating/updating venv … (with python3.12: …)`.

**Cause**

- Standalone `/root/prerequisites.sh` clones (or reuses) `/root/kubeops-engine`, then runs **`/root/kubeops-engine/install-installer.sh`**.
- That tree was cloned **before** `cdafe11`; `ensure_engine_tree` skips re-clone when `.git` already exists.
- So the host kept old `scripts/05-setup-installer-service.sh` (no `pick_python`).

**Fix / operator steps**

```bash
cd /root/kubeops-engine
git pull --ff-only origin main
rm -rf installer/.venv
./install-installer.sh
```

Or refresh `/root/prerequisites.sh` **and** pull the engine before re-running the full bootstrap.

**Lesson:** `prerequisites.sh` is not enough on a second attempt if the engine checkout is stale; pull (or delete and re-clone) the engine tree.

---

### 7. First start: HTTP health “unreachable” while artifact prefetch runs

**Symptom**

- `kubeops-installer.service` **active**, but `curl :8787` refused for ~1–2 minutes.
- Process held open `artifacts/v1.31.4/kubeadm.partial`.

**Cause**

- On startup, the app calls `ensure_artifacts()` **before** `uvicorn` binds (see `app.py`).
- Slow pull from upstream mirrors delays GUI/API readiness.

**Operator note**

- Wait for prefetch, or pre-seed `installer/artifacts/`, then re-check `kubeops-install status`.
- Not an RHEL-specific bug; more visible on a cold host/network.

---

## What worked after fixes

| Check | Result |
|-------|--------|
| OS family detect | `fedora` (`ID=rhel`) |
| libvirtd | enabled/active; pool `default` + net `k8snet` |
| Go | 1.22.12 under `/usr/local/go` |
| Clones | `/root/kubeops-platform`, `/root/kubeops-engine` |
| Venv | Python **3.12.16** |
| Service | `kubeops-installer` 1.2.7, health ok on `:8787` |

Optional follow-ups on this host (not blockers for GUI):

- `scripts/04-setup-haproxy-vip.sh` (API VIP)
- `scripts/06-install-coreos-installer.sh` + base FCOS live ISO (ISO Creation)

---

## Recommended RHEL 9 install sequence (post-fixes)

```bash
# Prefer clone over curl main (avoids raw CDN stale content)
git clone https://github.com/Deepak-Das01/kubeops-engine.git /root/kubeops-engine
cd /root/kubeops-engine
git pull --ff-only   # ensure tip includes RHEL fixes

sudo ./scripts/prerequisites.sh
sudo ./scripts/04-setup-haproxy-vip.sh

kubeops-install status
# GUI: http://<host-ip>:8787/
# Token: sudo grep KUBEOPS_API_TOKEN /etc/kubeops/installer.env
```

If curl is required, pin a commit SHA and verify:

```bash
curl -fsSL https://raw.githubusercontent.com/Deepak-Das01/kubeops-engine/cdafe11/scripts/prerequisites.sh -o /root/prerequisites.sh
bash -n /root/prerequisites.sh
grep -q python3.12 /root/prerequisites.sh
grep 'libvirt-daemon-config-network' /root/prerequisites.sh
```

---

## Repo fixes landed during this run

| Commit | Change |
|--------|--------|
| `148d6e5` | RHEL package set without required `bridge-utils`; clearer libvirt enable |
| `1cc70ca` | Drop leftover optional `bridge-utils` dnf noise |
| `cdafe11` | Install `python3.12` on RHEL path; venv picker + recreate if &lt; 3.10 |

---

## Open / residual risks

1. **Stale engine tree** on re-run: `prerequisites.sh` should ideally `git pull --ff-only` when `ENGINE_DIR` already exists (not implemented yet).
2. **Raw `main` curl** remains cache-risky for operators.
3. **Startup blocks on artifact mirror** before listen — consider binding first, prefetch in background (product change).
4. **`04-setup-haproxy-vip.sh`** still Debian/`apt`-oriented in places — not validated end-to-end on this RHEL host in this run.
5. Fedora/RHEL package names for edge releases (Amazon Linux, older RHEL 8) not exercised.
