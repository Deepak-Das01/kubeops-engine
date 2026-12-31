# KubeOps Engine

**Product version:** **1.2.8** (stable)
**Product type:** Zero-touch Kubernetes lab platform for KVM + Fedora CoreOS (production-auth hardened)  
**Repository:** [Deepak-Das01/kubeops-engine](https://github.com/Deepak-Das01/kubeops-engine)

KubeOps Engine turns a KVM host (Ubuntu/Debian or Fedora/RHEL family) into a self-bootstrapping Kubernetes lab. You generate Fedora CoreOS Ignition (GUI or CLI), then either boot the stock FCOS live ISO with an Ignition URL **or** build **per-node Ignition-embedded ISOs** (ISO Creation) for VMware / Proxmox / KVM. Leave the installer API running: nodes install **CRI-O**, **kubeadm**, and your chosen CNI, form the cluster, and join additional control-planes or workers — without SSH injection for the happy path.

---

## 1. Product overview

| Attribute | Detail |
|-----------|--------|
| **What it is** | End-to-end lab stack: Ignition generator + HTTP serve/API + node prepare/bootstrap scripts + optional host KVM helpers |
| **What it installs** | Kubernetes control-plane(s) and workers on Fedora CoreOS guests |
| **Runtime on nodes** | CRI-O + kubelet + kubeadm |
| **Default CNI** | Calico (`v3.29.1`) in **`kubeops-cni`**; Flannel optional (same NS) |
| **Cluster DNS** | CoreDNS relocated to **`kubeops-dns`** (keeps `kube-dns` ClusterIP) |
| **Default Kubernetes** | `v1.31.4` (configurable) |
| **Install method** | (A) FCOS live ISO + `coreos.inst.ignition_url` · (B) **customized ISO** with embedded Ignition + auto disk pick |
| **Zero-touch** | After Ignition, `prepare-k8s-node.service` then `kubeops-bootstrap.service` run init/join/CNI |
| **HA** | Multi control-plane via `control-plane-endpoint` (host HAProxy VIP) + shared bootstrap token / certificate key |
| **Host role** | Hypervisor + Ignition/join-info/artifact mirror — **not** a Kubernetes node |

### Design goals

1. **Ignition-first** — all node identity, SSH, and bootstrap config baked into Butane → Ignition.
2. **Zero-touch after first boot** — no manual `kubeadm` on guests when auto-bootstrap is on.
3. **Lab-friendly mirror** — kube binaries and CNI manifests served from the host so nodes do not depend on `dl.k8s.io` during bootstrap.
4. **HA-ready** — three (or more) control-planes behind a VIP/LB endpoint.
5. **FQDN hostnames** — DNS names such as `cp1.kubeops.com` are first-class.

---

## 2. Reference lab topology

Validated reference layout (libvirt NAT `k8snet` — see `k8snet.xml`):

| Node | Hostname | IP | Role | MAC (DHCP reservation) |
|------|----------|-----|------|------------------------|
| Primary CP | `control01.kubeops.com` | `192.168.200.100` | control-plane (primary / init) | `52:54:00:c1:01:01` |
| Secondary CP | `control02.kubeops.com` | `192.168.200.110` | control-plane (join) | `52:54:00:c1:01:02` |
| Secondary CP | `control03.kubeops.com` | `192.168.200.120` | control-plane (join) | `52:54:00:c1:01:03` |
| Worker | `worker01.kubeops.com` | `192.168.200.130` | worker | `52:54:00:c1:01:04` |

| Host / service | Address | Purpose |
|----------------|---------|---------|
| KVM gateway | `192.168.200.1` | NAT gateway; installer + optional rootfs HTTP |
| Libvirt network | `k8snet` · `192.168.200.0/24` · bridge `virbr-k8s` | DHCP + static host entries |
| DHCP dynamic pool | `192.168.200.150`–`200` | Unreserved leases |
| API VIP / LB | `192.168.200.5:6443` | **HAProxy** on host → CP `:6443` (see §6) |
| Ignition / join-info / artifacts | `http://192.168.200.1:8787` (or host LAN IP) | FastAPI installer (**auth required**) |
| FCOS rootfs (optional) | `http://192.168.200.1:8000/...` | Live ISO `coreos.live.rootfs_url` |

Workers use the same prepare/bootstrap path and join without `--control-plane`. Hostnames/IPs are configurable in the GUI/CLI; the table above is the checked-in lab default.

---

## 3. Product components

```text
kubeops-engine/
├── README.md                      # This product document
├── install-installer.sh           # One-shot host installer bootstrap (venv + systemd)
├── k8snet.xml                     # Libvirt NAT network definition
├── installer/                     # Product core: GUI + CLI + API + scripts embedded in Ignition
│   ├── pyproject.toml             # Package kubeops-installer 1.2.8
│   │                              #   entrypoints: kubeops-ignition · kubeops-install
│   ├── requirements.txt
│   ├── static/                    # Web UI
│   ├── artifacts/                 # Host mirror (gitignored)
│   ├── output/                    # Generated Ignition runs (gitignored)
│   └── kubeops_installer/
│       ├── models.py              # ClusterSpec / NodeSpec
│       ├── generator.py           # Butane → Ignition + cluster.json
│       ├── mirror.py              # Prefetch kube/CNI artifacts + SHA-256
│       ├── security.py            # API Bearer / ?token=
│       ├── progress.py            # CP progress store
│       ├── platform_bundle.py     # Package kubeops-platform operators by version
│       ├── kubeconfig_fetch.py    # Download / save admin kubeconfig from primary
│       ├── lab_network.py         # Lab network MAC pool + k8snet/HAProxy apply
│       ├── kvm_deploy.py          # Host check + VM deploy / stop / start / destroy
│       ├── app.py                 # FastAPI GUI + APIs
│       ├── cli.py                 # kubeops-ignition CLI
│       ├── iso_builder.py         # coreos-installer iso customize wrapper
│       ├── pick-install-disk.sh   # ISO pre-install: auto largest disk
│       ├── service_ctl.py         # kubeops-install CLI (install/uninstall/start/stop/status/version)
│       ├── prepare-k8s-node.sh
│       ├── bootstrap-cluster.sh
│       ├── install-kubeops-platform.sh
│       ├── report-progress.sh
│       └── kubeops-telemetry-agent.sh   # systemd CP progress agent
├── bin/                           # Copies of prepare/bootstrap for host/legacy use
├── scripts/
│   ├── prerequisites.sh           # Multi-OS host bootstrap (preferred on a new host)
│   ├── prerequiets.sh             # Alias → prerequisites.sh
│   ├── 00-host-cleanup.sh
│   ├── 01-host-kvm-setup.sh       # Debian/Ubuntu KVM helpers (optional disk)
│   ├── 02-create-vms.sh
│   ├── 03-bootstrap-cluster.sh    # Legacy SSH bootstrap
│   ├── 04-setup-haproxy-vip.sh          # Multi-OS HAProxy + API VIP (+ SELinux on RHEL)
│   ├── 05-setup-installer-service.sh    # Same as install-installer.sh
│   ├── 06-install-coreos-installer.sh   # Host tool for ISO Creation (dnf/yum or cargo)
│   ├── 07-fetch-fcos-iso.sh             # Download FCOS live ISO for ISO Creation
│   ├── kubeops-installer.service
│   └── kubeops-installer.env.example
├── butane/ / ignition/            # Legacy static configs
├── ssh/                           # Lab SSH key (private gitignored)
└── kube/config                    # Admin kubeconfig after bootstrap (gitignored)
```

### 3.1 Ignition Installer (GUI + API)

| Item | Detail |
|------|--------|
| Package | `kubeops-installer` **1.2.8** |
| Preferred start | **`scripts/prerequisites.sh`** (multi-OS) then **systemd** `kubeops-installer.service` via `kubeops-install` |
| Manual start | `python -m kubeops_installer` or `kubeops-ignition serve` |
| Bind / port | `KUBEOPS_BIND` (default `0.0.0.0`) · `KUBEOPS_PORT` (default **8787**) |
| Host env file | `/etc/kubeops/installer.env` (`0600`) — port, bind, `KUBEOPS_API_TOKEN` |
| Restart policy | `Restart=always` · `RestartSec=3` |
| Auth | Fail-closed Bearer / `?token=` on join-info, artifacts, `/ign`, downloads, progress |
| UI | Brand: **KubeOps Engine** — Ignition configs · **ISO Creation** · **KVM Deployer** · Monitor Host · Documentation |
| Stack | FastAPI · Uvicorn · Pydantic v2 · Butane on PATH |

**HTTP surface**

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| `GET` | `/` | no | Installer UI |
| `GET` | `/static/*` | no | UI assets |
| `GET` | `/api/health` | no | Health: butane, join-info, artifacts, progress counts |
| `POST` | `/api/generate` | no* | Generate Butane/Ignition; returns `api_token` + Ignition URLs |
| `GET` | `/api/download/{name}.zip` | **yes** | Download generated zip |
| `GET` | `/api/iso/status` | **yes** | `coreos-installer` + base ISO + generate runs |
| `GET` | `/api/iso/runs` | **yes** | List generate dirs with `.ign` / `.iso` |
| `POST` | `/api/iso/build` | **yes** | Build per-node customized live ISOs |
| `GET` | `/api/iso/download/{run}/{host}.iso` | **yes** | Download an Ignition-embedded ISO |
| `GET` | `/ign/{hostname}.ign` | **yes** (`?token=` for ISO) | Serve Ignition (marks `ignition_fetched`) |
| `GET`/`PUT`/`DELETE` | `/api/cluster/join-info` | **yes** | Publish / poll / clear join credentials |
| `GET`/`DELETE` | `/api/cluster/progress` | **yes** | CP progress dashboard store (`kubeconfig_available`) |
| `GET` | `/api/cluster/kubeconfig` | **yes** | Download admin kubeconfig (all CP `node_ready`) |
| `POST` | `/api/cluster/kubeconfig/save-host` | **yes** | Write `/root/<cluster-name>-config` on installer host |
| `PUT`/`POST` | `/api/cluster/nodes/{hostname}/progress` | **yes** | Node progress heartbeat |
| `GET` | `/api/platform/versions` | no | List kubeops-platform versions (`latest` first) |
| `GET`/`POST` | `/api/lab-network` · `/api/lab-network/apply` | **yes** | Lab DHCP/HAProxy editor |
| `GET` | `/api/kvm/host-check` · `/api/kvm/plans` · `/api/kvm/status` | **yes** | KVM eligibility, ISO plans, deploy status |
| `POST` | `/api/kvm/deploy` | **yes** | Deploy customized-ISO VMs |
| `POST` | `/api/kvm/manage` | **yes** | `stop` / `start` / `destroy` all cluster VMs |
| `POST` | `/api/artifacts/ensure` | **yes** | Prefetch host artifact mirror |
| `GET` | `/artifacts/*` | **yes** | Checksummed kube/CNI mirror |

\*Generate stays open so the UI can bootstrap a token; bind the installer to a trusted lab NIC. Set `KUBEOPS_REQUIRE_AUTH=0` only for break-glass.

On start and on generate (when auto-bootstrap is on), the product **prefetches** artifacts into `installer/artifacts/` and writes `checksums.json`.

### 3.2 Host CLI — `kubeops-install`

Controls the **host** installer systemd service (not guest nodes).

| Command | Root? | Purpose |
|---------|-------|---------|
| `kubeops-install install` | yes | `pip install -e` into venv, write unit + `/etc/kubeops/installer.env`, enable + start |
| `kubeops-install uninstall` | yes | Stop/disable and remove `kubeops-installer.service` (optional `--purge` deletes env/token) |
| `kubeops-install start` | yes | `systemctl start kubeops-installer` |
| `kubeops-install stop` | yes | `systemctl stop kubeops-installer` |
| `sudo /usr/local/bin/kubeops-install status` | yes | Unit state, PID, bind, HTTP `/api/health`, artifacts, progress |
| `kubeops-install restart` | root | Reinstall package into venv, refresh unit, restart — aligns running API with on-disk configs |
| `kubeops-install version` | no | Print package version (`1.2.8`) |

**New host (Ubuntu/Debian or Fedora/RHEL) — preferred one-shot:**

```bash
# From a clone of this repo:
sudo ./scripts/prerequisites.sh
# Alias: sudo ./scripts/prerequiets.sh

# Or curl raw from main (then run as root):
# curl -fsSL https://raw.githubusercontent.com/Deepak-Das01/kubeops-engine/main/scripts/prerequisites.sh | sudo bash
```

`prerequisites.sh` detects the OS family, installs KVM/libvirt/Python/HAProxy packages (`apt` or `dnf`/`yum`), enables `libvirtd`, installs Go 1.22.x and Butane if missing, clones `kubeops-platform` under `/root` when needed, defines `k8snet`, then runs `install-installer.sh`.

| Env var | Default | Purpose |
|---------|---------|---------|
| `KUBEOPS_LIBVIRT_DISK` | unset | Extra disk name (e.g. `sdb`) to format for `/var/lib/libvirt/images` — **destructive**; leave empty on shared hosts |
| `SKIP_INSTALLER` | `0` | Set `1` to stop after packages/network (skip systemd installer) |
| `GO_VERSION` | `1.22.12` | Go tarball version when `go` is not on PATH |
| `KUBEOPS_ENGINE_ROOT` / `KUBEOPS_PLATFORM_ROOT` | `/root/kubeops-engine` / `/root/kubeops-platform` | Clone destinations |

**Installer-only (repo already cloned, packages already present):**

```bash
sudo /root/kubeops-engine/install-installer.sh
# equivalent: sudo /root/kubeops-engine/scripts/05-setup-installer-service.sh
```

What the installer one-shot does:

1. Stages the application under `/opt/kubeops-engine` and creates or updates its `installer/.venv`. Run this script again after pulling updates.
2. `pip install -e ./installer`
3. Symlinks `kubeops-install` and `kubeops-ignition` → `/usr/local/bin/`
4. Runs `kubeops-install install` (unit + env + start on `:8787`)

```bash
sudo /usr/local/bin/kubeops-install status
kubeops-install version
sudo /usr/local/bin/kubeops-install stop
sudo /usr/local/bin/kubeops-install start
sudo /usr/local/bin/kubeops-install restart   # reinstall package + refresh unit + restart (align configs)
sudo /usr/local/bin/kubeops-install uninstall          # remove systemd service (keeps installer.env)
sudo /usr/local/bin/kubeops-install uninstall --purge  # also delete /etc/kubeops/installer.env
journalctl -u kubeops-installer -f
# token / bind / port:
sudo cat /etc/kubeops/installer.env
```

### 3.3 CLI — `kubeops-ignition`

| Command | Purpose |
|---------|---------|
| `generate` | Build per-node `.bu` / `.ign`, `cluster.json`, `install-hints.txt`, `manifest.json` |
| `iso status` | Check `coreos-installer` + base live ISO readiness |
| `iso list` | List generate runs under `installer/output/` |
| `iso build` | Build per-node Ignition-embedded live ISOs (`dest=auto` by default) |
| `artifacts` | Download/update host mirror for a Kubernetes version |
| `serve` | HTTP-serve a generate output dir + join-info API + `/artifacts` |
| `zip` | Zip an existing output directory |

**`generate` flags**

| Flag | Default | Description |
|------|---------|-------------|
| `--node hostname:role[:ip]` | required (repeatable) | Node; role `control-plane` or `worker` |
| `--ssh-key` / `--ssh-key-file` | required (≥1 key) | SSH public key(s) for `core` |
| `--cluster-name` | `cluster` | Name used in output dir/zip: `YYYYMMDD-<name>` |
| `--cni` | `calico` | `calico` \| `flannel` |
| `--pod-cidr` | CNI default | Pod network CIDR |
| `--k8s-version` | `v1.31.4` | Kubernetes version (`v` prefix optional) |
| `--password` / `--password-env` | none | Optional password for `core` (SHA-512 hash in Ignition) |
| `--out` | `YYYYMMDD-<cluster-name>` under `installer/output/` | Output directory |
| `--serve-base` | `http://HOST:8787` | Base URL written into install hints / derived join & artifact URLs |
| `--auto-bootstrap` | **on** | Embed zero-touch init/join |
| `--no-auto-bootstrap` | — | Prepare CRI-O/kubeadm only |
| `--control-plane-endpoint` | auto for single CP | VIP/LB `host:port` (required for multi-CP auto-bootstrap) |
| `--join-info-url` | `<serve-base>/api/cluster/join-info` | PUT/GET join credentials |
| `--artifact-base` | `<serve-base>/artifacts` | HTTP base for binaries/manifests |
| `--api-token` | env / generated | Bearer token for join-info + artifacts + `/ign` |
| `--bootstrap-token-ttl` | `24h` | kubeadm bootstrap token TTL (`0` blocked unless `KUBEOPS_ALLOW_TOKEN_TTL_ZERO=1`) |

**`iso build` flags**

| Flag | Default | Description |
|------|---------|-------------|
| `--run` | newest generate dir | Generate id under `installer/output/` |
| `--dir` | — | Explicit generate directory |
| `--dest-device` | **`auto`** | `auto` = largest suitable disk at boot; or fixed `/dev/vda`, `/dev/sda`, `/dev/nvme0n1` |
| `--base-iso` | `KUBEOPS_BASE_ISO` or libvirt FCOS live ISO | Stock FCOS live ISO to customize |
| `--node` | all `.ign` in run | Limit build to one hostname (repeatable) |
| `--dest-console` | `ttyS0,115200n8` | Console for installed system |

### 3.4 Cluster / node data model

**NodeSpec**

| Field | Rules |
|-------|--------|
| `hostname` | DNS label or FQDN (`cp1`, `cp1.kubeops.com`); lowercase; unique; **not** an IP |
| `role` | `control-plane` \| `worker` |
| `ip` | Optional IPv4; **required** when `auto_bootstrap` is true |

**ClusterSpec**

| Field | Default / notes |
|-------|-----------------|
| `cluster_name` | `cluster` — DNS-ish (`lab-ha`); drives output naming |
| `cni` | `calico` |
| `pod_cidr` | Calico `192.168.0.0/16` · Flannel `10.244.0.0/16` |
| `k8s_version` | `v1.31.4` |
| `ssh_keys` | ≥1 valid public key line |
| `password` | Optional |
| `nodes` | ≥1; ≥1 control-plane |
| `auto_bootstrap` | `true` |
| `control_plane_endpoint` | Single CP → that IP:6443; multi-CP → required VIP/LB |
| `join_info_url` | Required if auto-bootstrap |
| `artifact_base_url` | Defaults beside join-info host |
| `api_token` | Generated if unset; embedded in Ignition for API auth |
| `bootstrap_token_ttl` | `24h` (finite; `0` rejected by default) |

### 3.5 Generated artifacts (per run)

Each generate writes `installer/output/YYYYMMDD-<cluster-name>/` and a sibling zip `YYYYMMDD-<cluster-name>.zip`. Only the **last 3** cluster directories (and their zips) are kept under `installer/output/`; older runs are deleted automatically.

| File | Contents |
|------|----------|
| `{hostname}.bu` | Butane 1.5.0 (FCOS) source |
| `{hostname}.ign` | Compiled Ignition JSON |
| `cluster.json` | Spec snapshot with **redacted** bootstrap secrets + security flags |
| `.cluster-secrets.json` | `0600` side file: api_token, bootstrap_token, certificate_key (not in zip) |
| `.api-token` | `0600` token for `serve` / host env |
| `install-hints.txt` | Kernel args with `?token=` Ignition URLs |
| `manifest.json` | File list |
| `YYYYMMDD-<cluster-name>.zip` | Zip of public files (**excludes** `.api-token` / `.cluster-secrets.json`) |
| `{hostname}.iso` | Optional: FCOS live ISO customized with `--dest-ignition` + `--dest-device` (ISO Creation / `kubeops-ignition iso build`) |

Output dirs are gitignored. Never commit `.api-token` or `.cluster-secrets.json`. Treat `*.iso` as secrets (Ignition + token embedded).

### 3.5.1 Ignition-applied ISOs (unattended boot)

Requires host `coreos-installer` and a base FCOS live ISO.

```bash
# One-time on the installer host
sudo ./scripts/06-install-coreos-installer.sh
# Base ISO (default path):
#   export KUBEOPS_BASE_ISO=/var/lib/libvirt/images/fedora-coreos-live.iso

kubeops-ignition iso status
kubeops-ignition iso list
```

**Build ISOs (auto disk — recommended for VMware / Proxmox / mixed labs):**

```bash
# All nodes in a generate run (dest=auto picks largest non-removable disk ≥20GiB at boot)
kubeops-ignition iso build --run 20261127-kubeops-ha

# Single node
kubeops-ignition iso build --run 20261127-kubeops-ha --node c01.kubeops.com

# Fixed disk override (KVM virtio often /dev/vda)
kubeops-ignition iso build --run 20261127-kubeops-ha --dest-device /dev/vda
```

**API examples** (token from `/etc/kubeops/installer.env` or generate output `.api-token`):

```bash
TOKEN=$(sudo grep '^KUBEOPS_API_TOKEN=' /etc/kubeops/installer.env | cut -d= -f2-)

curl -sS -H "Authorization: Bearer $TOKEN" \
  http://127.0.0.1:8787/api/iso/status | jq

curl -sS -X POST -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"run_id":"20261127-kubeops-ha","dest_device":"auto"}' \
  http://127.0.0.1:8787/api/iso/build | jq

# Download (also available from ISO Creation UI)
curl -fsS -H "Authorization: Bearer $TOKEN" \
  -o c01.kubeops.com.iso \
  "http://127.0.0.1:8787/api/iso/download/20261127-kubeops-ha/c01.kubeops.com.iso"
```

UI: **ISO Creation** — pick generate run → Install disk `auto` (default) → **Build ISOs** → download per-node `.iso`.

Boot each customized ISO on the target VM (VMware/Proxmox/KVM). After install + reboot, keep the installer up for artifacts + join-info. Treat `*.iso` as secrets (Ignition + API token embedded).

**SSH after first reboot** (FCOS user is always `core`):

```bash
ssh -i /root/kubeops-engine/ssh/id_ed25519 core@192.168.222.144
# or: ssh -i ~/.ssh/id_ed25519 core@<node-ip>
```

### 3.6 What Ignition embeds on each node

| Path / unit | Purpose |
|-------------|---------|
| `/etc/hostname` | Node hostname / FQDN |
| `/etc/sysctl.d/99-kubernetes.conf` | `ip_forward`, bridge-nf-call-* |
| `/etc/modules-load.d/k8s.conf` | `overlay`, `br_netfilter` |
| `/etc/kubeops/role` | `control-plane` or `worker` |
| `/etc/kubeops/cni`, `pod-cidr`, `k8s-version` | Cluster choices |
| `/etc/kubeops/cluster.env` | Bootstrap env mode `0600` — API token + checksums on all nodes; kubeadm token/cert-key **primary CP only** |
| `/usr/local/bin/prepare-k8s-node.sh` | Node prepare script |
| `/usr/local/bin/bootstrap-cluster.sh` | Node bootstrap script |
| `/usr/local/bin/report-progress.sh` | CP progress PUT helper (host `curl`) |
| `/usr/local/bin/kubeops-telemetry-agent.sh` | CP progress agent (markers + kubectl conditions) |
| `prepare-k8s-node.service` | Oneshot; marker `/var/lib/k8s-node-prepared` |
| `kubeops-bootstrap.service` | Oneshot after prepare; marker `/var/lib/k8s-bootstrapped`; restart on failure |
| `kubeops-telemetry.timer` / `.service` | CP-only; polls every ~15s → installer progress API (`source: systemd`) |
| `zincati.service` | **Masked** (disable auto OS updates during lab life) |
| `core` user | SSH authorized keys; optional password hash |

**Bootstrap roles** (derived at generate time):

| Node | `KUBEOPS_BOOTSTRAP` |
|------|---------------------|
| First control-plane in the node list | `primary` → `kubeadm init` |
| Other control-planes | `secondary` → `kubeadm join --control-plane` |
| Workers | `worker` → `kubeadm join` |

### 3.7 Node prepare — `prepare-k8s-node.sh`

Runs once (unless incomplete), logs to `/var/log/kubeops-prepare.log`.

| Step | Detail |
|------|--------|
| Packages | `rpm-ostree install` **cri-o**, **cri-tools**, **conntrack-tools** (pinned Fedora baseurl mirrors; timeout + mirror failover; reboot after layer) |
| Binaries | Mirror first (Bearer auth) with **SHA-256 verify**, else HTTPS `dl.k8s.io` |
| CNI plugins | `cni-plugins-linux-amd64-v1.6.0.tgz` → `/opt/cni/bin` (checksummed) |
| crictl | `v1.31.1` tarball if missing (checksummed) |
| Storage | `/etc/containers/storage.conf` (overlay) |
| CRI-O | `plugin_dirs=/opt/cni/bin`; systemd cgroup; pause `registry.k8s.io/pause:3.10` |
| Policy | Distro `policy.json` only — **never** `insecureAcceptAnything` fallback |
| kubelet unit | systemd unit + kubeadm drop-in |
| Hardening | **CRI-O `WatchdogSec=0`** (watchdog trips before CNI exists) |
| CNI race guard | Remove CRI-O default `100-crio-bridge` (`cni0` / `10.85.0.0/16`) + systemd `ExecStartPre` so Flannel/Calico can own `cni0` |
| Downloads | Curl with retries (5 attempts × URL, plus curl `--retry`) |
| Marker | `/var/lib/k8s-node-prepared` |

### 3.8 Node bootstrap — `bootstrap-cluster.sh`

Logs to `/var/log/kubeops-bootstrap.log`.

| Capability | Detail |
|------------|--------|
| Wait | Prepare marker + CRI-O socket / crictl |
| Primary | `kubeadm init` with `--upload-certs`, finite `--token-ttl` (default 24h), advertise IP, pod CIDR, CRI-O |
| Retries | Init/join up to **5** attempts with `kubeadm reset` between failures |
| Flexvolume | Remap controller-manager hostPath → `/var/lib/kubelet/volumeplugins` (FCOS-safe) |
| CNI race guard | `clear_crio_default_cni0` before init/join/CNI/CoreDNS (tears down `10.85` `cni0` only) |
| CNI | Apply into **`kubeops-cni`** + default-deny NetworkPolicy |
| DNS | Relocate CoreDNS only after new Deployment Ready; preserve `kube-dns` ClusterIP in **`kubeops-dns`** |
| Publish | Authenticated `PUT` join-info (token, cert key, **required** CA hash, endpoint) |
| Secondaries / workers | Poll authenticated join-info; join **requires** `ca_cert_hash` (no unsafe CA skip) |
| Marker | `/var/lib/k8s-bootstrapped` |

**Join-info payload fields:** `control_plane_endpoint`, `token`, `certificate_key`, `ca_cert_hash` (required), `k8s_version`, `published_at`. Host file `installer/output/.join-info.json` mode `0600`.

### 3.9 Host artifact mirror — `mirror.py`

Prefetch directory: `installer/artifacts/`

| Artifact | Version / location |
|----------|-------------------|
| `kubeadm` / `kubelet` / `kubectl` | `{k8s_version}/` from `dl.k8s.io` |
| CNI plugins | `v1.6.0` |
| crictl | `v1.31.1` |
| Calico manifest | `calico-v3.29.1.yaml` |
| Flannel manifest | `kube-flannel-v0.26.1.yml` |

Served at `http://<serve-host>:8787/artifacts/...` (auth required). Writes `checksums.json` for SHA-256 pin/verify on guests. Nodes prefer this mirror over the public internet.

### 3.10 Host scripts

| Script | Purpose |
|--------|---------|
| `scripts/00-host-cleanup.sh` | Strip host Kubernetes/containerd so the machine is hypervisor-only |
| `scripts/prerequisites.sh` | Multi-OS bootstrap: packages (Ubuntu or Fedora/RHEL), Go, clone platform, `k8snet`, `install-installer.sh` |
| `scripts/01-host-kvm-setup.sh` | Disk for libvirt images, KVM packages, pool, `k8snet`, install Butane (Ubuntu/debian) |
| `scripts/02-create-vms.sh` | Example `virt-install` ISO path for legacy Ignition HTTP |
| `scripts/03-bootstrap-cluster.sh` | **Legacy** SSH-driven kubeadm (superseded by zero-touch Ignition bootstrap) |
| `scripts/04-setup-haproxy-vip.sh` | Install HAProxy + API VIP `192.168.200.5:6443` → CP `.100/.110/.120` (apt/dnf; SELinux-aware) |
| `scripts/05-setup-installer-service.sh` | Full installer bootstrap (same as `install-installer.sh`) |
| `scripts/06-install-coreos-installer.sh` | Install host `coreos-installer` (required for ISO Creation) |
| `scripts/07-fetch-fcos-iso.sh` | Download FCOS live ISO → `/var/lib/libvirt/images/fedora-coreos-live.iso` |
| `install-installer.sh` | Repo-root wrapper for §3.2 one-shot |

With auto-bootstrap Ignition, **prefer GUI generate + systemd installer**; `03-bootstrap-cluster.sh` is not required for the zero-touch path. See **§3.2** for `kubeops-install` details.

### 3.11 Supporting assets

| Asset | Detail |
|-------|--------|
| `k8snet.xml` | Libvirt NAT network definition |
| `ssh/id_ed25519(.pub)` | Lab SSH key (private gitignored) |
| `butane/` · `ignition/` | Older hand-written configs |
| `bin/*.sh` | Same scripts as packaged under `kubeops_installer/` |

---

## 4. Feature catalog

| Feature | Status | Notes |
|---------|--------|-------|
| Web Ignition wizard | Yes | CNI, pod CIDR, k8s version, serve host, VIP, auto-bootstrap, nodes, SSH/password |
| CLI generate / serve / artifacts / zip | Yes | Parity with GUI for automation |
| Hostname FQDN support | Yes | Validated DNS labels with dots |
| IP-vs-hostname guard | Yes | Rejects putting an IP in the hostname field |
| Auto-bootstrap on/off | Yes | Off = prepare stack only |
| Single control-plane | Yes | Endpoint defaults to node IP:6443 |
| Multi control-plane HA | Yes | Requires `control_plane_endpoint` |
| Workers | Yes | Same Ignition pipeline |
| Calico (default) | Yes | Manifest v3.29.1; CIDR patched |
| Flannel | Yes | Manifest v0.26.1; CIDR patched |
| Host artifact mirror | Yes | Prefetch on generate / GUI start |
| Join-info API (authenticated) | Yes | Bearer / `?token=`; PUT from primary; GET by secondaries |
| Ignition HTTP for ISO | Yes | `/ign/<hostname>.ign?token=` |
| Artifact SHA-256 pin/verify | Yes | Embedded in Ignition; verified on download |
| CNI / DNS namespaces | Yes | `kubeops-cni` · `kubeops-dns` |
| Zip download | Yes | GUI + `kubeops-ignition zip` (excludes secret side-files) |
| CRI-O watchdog mitigation | Yes | `WatchdogSec=0` |
| Flexvolume path fix | Yes | FCOS writable volumeplugins dir |
| Download retries | Yes | Multi-URL, multi-attempt |
| kubeadm init/join retries | Yes | Reset + retry |
| Finite bootstrap token TTL | Yes | Default `24h` |
| Zincati masked | Yes | Stable lab OS during runs |
| Optional core password | Yes | SHA-512 via crypt |
| Host HAProxy VIP script | Yes | `scripts/04-setup-haproxy-vip.sh` (defaults `.100/.110/.120`) |
| Host installer systemd | Yes | `install-installer.sh` / `kubeops-install` · `Restart=always` on `:8787` |
| Host CLI `kubeops-install` | Yes | `install` · `uninstall` · `start` · `stop` · `status` · `version` |
| CP progress dashboard | Yes | Systemd-only `kubeops-telemetry.timer` → `/api/cluster/progress` |
| Legacy SSH bootstrap script | Yes | Optional; not needed for zero-touch |
| Host KVM setup scripts | Yes | Ubuntu-oriented lab bootstrap |

---

## 5. Zero-touch lifecycle

```text
┌─────────────┐    generate     ┌──────────────────┐
│ GUI or CLI  │ ──────────────► │ .ign + cluster.json│
└─────────────┘                 └────────┬─────────┘
                                         │
         keep installer :8787 up         │ ISO install
         (join-info + /artifacts)        ▼
                                ┌─────────────────┐
                                │ FCOS first boot │
                                └────────┬────────┘
                                         ▼
                         prepare-k8s-node.service
                         (CRI-O, kube*, CNI plugins)
                                         ▼
                         kubeops-bootstrap.service
                    ┌────────────────────┴────────────────────┐
                    ▼                                         ▼
              primary CP                               secondary / worker
         kubeadm init + CNI                          poll join-info
         PUT join-info                               kubeadm join
                    │                                         │
                    └──────────────────┬──────────────────────┘
                                       ▼
                              Ready nodes · VIP :6443
```

**Host prerequisites for HA zero-touch**

1. Libvirt `k8snet` (or equivalent) and DHCP/static IPs matching the generated node list.  
2. Installer as systemd service on the `serve-base` host/port for the whole bootstrap window (`sudo install-installer.sh`; token in `/etc/kubeops/installer.env`).  
3. Artifact mirror populated (automatic on generate / GUI start, or `kubeops-ignition artifacts`).  
4. **HAProxy (or other LB) on `control_plane_endpoint`** — see **§6** (`192.168.200.5:6443` → `.100/.110/.120`). Must be up **before** secondary joins.  
5. FCOS live ISO + optional rootfs HTTP for `coreos.live.rootfs_url`.

### Control-plane progress (dashboard)

After generate, the UI **Monitor Host** panel lists each CP as `pending`. The installer learns install started when the live ISO fetches `/ign/<host>.ign` (`ignition_fetched`). Guests then report via **systemd only** (no busybox static pod):

| Phase source | Mechanism |
|--------------|-----------|
| Prepare / bootstrap hooks | `report-progress.sh` → PUT with `source: guest-script` |
| Continuous agent | `kubeops-telemetry.timer` → `kubeops-telemetry-agent.sh` every ~15s |
| Post-bootstrap | Host `kubectl` via node advertise IP (not VIP) for Ready / API / etcd / CNI / platform conditions · `source: systemd` |

**Platform phase (Monitor Host):** only the **primary** waits for `/var/lib/kubeops-platform-installed` before `ready 100%`. **Secondaries** preload images (`/var/lib/kubeops-platform-images-loaded`) and go to `ready` when the node is Ready — they do not wait for the primary install marker (avoids stuck `platform 90%` / `platform:off`).

API (auth required): `GET|DELETE /api/cluster/progress`, `PUT|POST /api/cluster/nodes/{hostname}/progress`. Keep `:8787` up for the whole window (`sudo /usr/local/bin/kubeops-install status` / `sudo /usr/local/bin/kubeops-install restart` to verify).

---

## 6. HAProxy API VIP (copy-paste)

Multi control-plane kubeadm uses a shared **API endpoint**. On the KubeOps lab host that is also the libvirt gateway, run HAProxy on a secondary IP (**VIP**) on `virbr-k8s`.

| Setting | Lab default |
|---------|-------------|
| VIP | `192.168.200.5` |
| Frontend | `192.168.200.5:6443` (TCP) |
| Backends | `192.168.200.100/110/120:6443` (control01/02/03) |
| Bridge | `virbr-k8s` (libvirt `k8snet`) |
| Persist VIP | `kubeops-api-vip.service` (waits for bridge; HAProxy starts after VIP) |

### 6.1 One-shot script

```bash
sudo /root/kubeops-engine/scripts/04-setup-haproxy-vip.sh
# defaults: VIP .5 → backends .100 .110 .120
```

Optional overrides:

```bash
sudo env \
  KUBEOPS_API_VIP=192.168.200.5 \
  KUBEOPS_VIP_BRIDGE=virbr-k8s \
  KUBEOPS_CP1=192.168.200.100 \
  KUBEOPS_CP2=192.168.200.110 \
  KUBEOPS_CP3=192.168.200.120 \
  /root/kubeops-engine/scripts/04-setup-haproxy-vip.sh
```

### 6.2 Manual copy-paste (Ubuntu host)

```bash
# 1) Install HAProxy
sudo apt-get update -y
sudo apt-get install -y haproxy

# 2) Add API VIP on the lab bridge (idempotent)
BRIDGE=virbr-k8s
VIP=192.168.200.5
ip -4 addr show dev "$BRIDGE" | grep -q "inet ${VIP}/" \
  || sudo ip addr add "${VIP}/24" dev "$BRIDGE"

# 3) Persist VIP across reboot
sudo tee /etc/systemd/system/kubeops-api-vip.service >/dev/null <<'EOF'
[Unit]
Description=KubeOps Engine Kubernetes API VIP (192.168.200.5)
After=network-online.target libvirtd.service
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/sbin/ip addr add 192.168.200.5/24 dev virbr-k8s
ExecStop=/sbin/ip addr del 192.168.200.5/24 dev virbr-k8s
SuccessExitStatus=0 2

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now kubeops-api-vip.service

# 4) Write HAProxy config (TCP passthrough to kube-apiserver)
sudo tee /etc/haproxy/haproxy.cfg >/dev/null <<'EOF'
global
  log /dev/log local0
  maxconn 4000
  daemon

defaults
  log global
  mode tcp
  timeout connect 5s
  timeout client  50s
  timeout server  50s
  option dontlognull

frontend k8s-api
  bind 192.168.200.5:6443
  default_backend k8s-api-be

backend k8s-api-be
  balance roundrobin
  option tcp-check
  server cp1 192.168.200.100:6443 check fall 3 rise 2
  server cp2 192.168.200.110:6443 check fall 3 rise 2
  server cp3 192.168.200.120:6443 check fall 3 rise 2
EOF

# 5) Validate + start
sudo haproxy -c -f /etc/haproxy/haproxy.cfg
sudo systemctl enable haproxy
sudo systemctl restart haproxy
sudo systemctl --no-pager --full status haproxy
```

### 6.3 Verify

```bash
# VIP present on bridge
ip -4 addr show virbr-k8s | grep 192.168.200.5

# HAProxy listening
ss -lntp | grep 6443

# After primary control-plane is up (expect "ok"):
curl -sk https://192.168.200.5:6443/readyz
echo
```

Use **`192.168.200.5:6443`** as `--control-plane-endpoint` / GUI “Control-plane endpoint”. Secondaries join this VIP, not a single node IP.

---

## 7. Quick start (from scratch)

### 7.1 Host prep (once)

```bash
# Clone (or use an existing tree), then:
cd /root/kubeops-engine

# Preferred: multi-OS packages + Go + platform clone + k8snet + installer
sudo ./scripts/prerequisites.sh

# Optional: strip host Kubernetes so this machine is hypervisor-only
# sudo ./scripts/00-host-cleanup.sh

# Optional Debian/Ubuntu path if you prefer the older split scripts:
# sudo ./scripts/01-host-kvm-setup.sh          # KVM, pool, k8snet, Butane
# sudo ./install-installer.sh

sudo ./scripts/04-setup-haproxy-vip.sh       # VIP .5 + HAProxy → .100/.110/.120
```

### 7.2 Verify installer service

```bash
sudo /usr/local/bin/kubeops-install status
kubeops-install version
# GUI: http://192.168.200.1:8787/  (or http://127.0.0.1:8787/)
# Token: sudo grep KUBEOPS_API_TOKEN /etc/kubeops/installer.env
```

Day-2 control:

```bash
sudo /usr/local/bin/kubeops-install start
sudo /usr/local/bin/kubeops-install stop
sudo /usr/local/bin/kubeops-install restart
sudo /usr/local/bin/kubeops-install uninstall          # remove service (keeps env)
sudo /usr/local/bin/kubeops-install uninstall --purge  # also delete installer.env
sudo /usr/local/bin/kubeops-install status
journalctl -u kubeops-installer -f
```

### 7.3 Generate cluster (GUI or CLI)

**GUI (preferred):** open the installer URL → **Ignition configs** → Cluster name + nodes (see §2) → Generate → Monitor Host for progress.

**CLI example — HA (3 CP + worker):**

```bash
TOKEN=$(sudo grep '^KUBEOPS_API_TOKEN=' /etc/kubeops/installer.env | cut -d= -f2-)

kubeops-ignition generate \
  --cluster-name lab-ha \
  --ssh-key-file /root/kubeops-engine/ssh/id_ed25519.pub \
  --node control01.kubeops.com:control-plane:192.168.200.100 \
  --node control02.kubeops.com:control-plane:192.168.200.110 \
  --node control03.kubeops.com:control-plane:192.168.200.120 \
  --node worker01.kubeops.com:worker:192.168.200.130 \
  --cni calico \
  --control-plane-endpoint 192.168.200.5:6443 \
  --serve-base http://192.168.200.1:8787 \
  --api-token "$TOKEN" \
  --bootstrap-token-ttl 24h
# writes installer/output/YYYYMMDD-lab-ha/ + .zip (keeps last 3 runs)
```

**CLI example — SNO (single node):**

```bash
TOKEN=$(sudo grep '^KUBEOPS_API_TOKEN=' /etc/kubeops/installer.env | cut -d= -f2-)
# Use a host IP reachable from the VMware guest (often the Ubuntu host LAN IP)
SERVE=http://192.168.222.142:8787

kubeops-ignition generate \
  --cluster-name sno \
  --ssh-key-file /root/kubeops-engine/ssh/id_ed25519.pub \
  --node sno.kubeops.com:control-plane:192.168.222.144 \
  --cni flannel \
  --serve-base "$SERVE" \
  --api-token "$TOKEN"
```

With `kubeops-installer.service` already running you do **not** need a separate `kubeops-ignition serve`.

### 7.4 Prefetch artifacts only

```bash
kubeops-ignition artifacts --k8s-version v1.31.4
```

### 7.5 Install guests — path A (kernel Ignition URL)

From `install-hints.txt` (legacy / PXE-friendly):

```text
ignition.platform.id=metal
coreos.inst.install_dev=/dev/vda
coreos.inst.ignition_url=http://192.168.200.1:8787/ign/control01.kubeops.com.ign?token=<KUBEOPS_API_TOKEN>
```

(Plus console / `coreos.live.rootfs_url` as required by your live ISO. The `?token=` query is required when installer auth is enabled.)

### 7.6 Install guests — path B (Ignition-embedded ISO, recommended for VMware/Proxmox)

```bash
sudo ./scripts/06-install-coreos-installer.sh
kubeops-ignition iso status
kubeops-ignition iso list

# After generate (example run id from iso list / GUI)
kubeops-ignition iso build --run 20261128-sno          # dest=auto
# or GUI → ISO Creation → Build ISOs → Download

# Attach each node's .iso as the VM CD/DVD, boot once.
# Installer wipes the largest suitable disk, applies Ignition, reboots.
# Keep kubeops-installer.service running for artifacts + join-info.

# After reboot:
ssh -i /root/kubeops-engine/ssh/id_ed25519 core@192.168.222.144
sudo journalctl -u prepare-k8s-node -u kubeops-bootstrap -f
```

On libvirt, eject the install CD after the first install so the guest does not reinstall in a CD-first boot loop.

### 7.7 Access the cluster

```bash
export KUBECONFIG=/root/kubeops-engine/kube/config
kubectl get nodes -o wide
kubectl get pods -n kubeops-cni
kubectl get pods,svc -n kubeops-dns
curl -sk https://192.168.200.5:6443/readyz

# Progress API
TOKEN=$(sudo grep '^KUBEOPS_API_TOKEN=' /etc/kubeops/installer.env | cut -d= -f2-)
curl -sS -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8787/api/cluster/progress | jq

ssh -i /root/kubeops-engine/ssh/id_ed25519 core@192.168.200.100
# logs: sudo journalctl -u prepare-k8s-node -u kubeops-bootstrap -u kubeops-telemetry -f
#        sudo tail -f /var/log/kubeops-prepare.log /var/log/kubeops-bootstrap.log
```

---

## 8. GUI field reference

| UI field | Maps to |
|----------|---------|
| CNI | `cni` (`calico` / `flannel`) |
| Pod CIDR | `pod_cidr` (blank → CNI default) |
| Kubernetes version | `k8s_version` |
| Serve host | Builds `http://{host}:{port}` for Ignition + join-info + artifacts |
| Control-plane endpoint | VIP/LB `host:port` |
| Auto-bootstrap | On = init/join/CNI; Off = prepare only |
| Node name | Hostname or FQDN |
| Node IPv4 | Advertise / join address |
| Node role | control-plane / worker |
| SSH public key(s) | `core` authorized keys |
| Optional password | `core` password hash |

---

## 9. Environment variables

### 9.1 Host installer (`/etc/kubeops/installer.env`)

Written by `kubeops-install install` / `install-installer.sh` (`chmod 600`):

| Variable | Default | Purpose |
|----------|---------|---------|
| `KUBEOPS_PORT` | `8787` | Fixed listen port (avoids `_pick_port` drift under systemd) |
| `KUBEOPS_BIND` | `0.0.0.0` | Prefer lab NIC e.g. `192.168.200.1` in production |
| `KUBEOPS_API_TOKEN` | generated / reused | Bearer / `?token=` for join-info, artifacts, `/ign`, progress |
| `KUBEOPS_REQUIRE_AUTH` | `1` | Set `0` only for break-glass |

After editing the env file: `sudo systemctl restart kubeops-installer`.

### 9.2 Other host / guest variables

| Variable | Where | Purpose |
|----------|--------|---------|
| `KUBEOPS_K8S_VERSION` | Host process env | Default version for artifact warm-up |
| `KUBEOPS_SERVE_DIR` | CLI `serve` | Directory of `.ign` files |
| `KUBEOPS_API_VIP` | `04-setup-haproxy-vip.sh` | VIP address (default `192.168.200.5`) |
| `KUBEOPS_VIP_BRIDGE` | `04-setup-haproxy-vip.sh` | Bridge iface (default `virbr-k8s`) |
| `KUBEOPS_CP1`/`CP2`/`CP3` | `04-setup-haproxy-vip.sh` | Backend CP IPs (default `.100/.110/.120`) |
| `KUBEOPS_PROGRESS_SOURCE` | Guest `report-progress.sh` | Override progress `source` field |
| `KUBEOPS_PROGRESS_CONDITIONS` | Guest `report-progress.sh` | Optional JSON conditions object |
| `KUBEOPS_*` in `/etc/kubeops/cluster.env` | Guests | Full bootstrap contract |

Guest `cluster.env` keys include:  
`KUBEOPS_AUTO_BOOTSTRAP`, `KUBEOPS_ROLE`, `KUBEOPS_BOOTSTRAP`, `KUBEOPS_HOSTNAME`, `KUBEOPS_ADVERTISE_IP`, `KUBEOPS_CONTROL_PLANE_ENDPOINT`, `KUBEOPS_POD_CIDR`, `KUBEOPS_CNI`, `KUBEOPS_CNI_NAMESPACE`, `KUBEOPS_DNS_NAMESPACE`, `KUBEOPS_K8S_VERSION`, `KUBEOPS_JOIN_INFO_URL`, `KUBEOPS_PROGRESS_URL`, `KUBEOPS_API_TOKEN`, `KUBEOPS_BOOTSTRAP_TOKEN`, `KUBEOPS_CERTIFICATE_KEY`, `KUBEOPS_BOOTSTRAP_TOKEN_TTL`, `KUBEOPS_CRI_SOCKET`, `KUBEOPS_ARTIFACT_BASE`, `KUBEOPS_ARTIFACT_CHECKSUMS`.

---

## 10. Version matrix (bundled defaults)

| Component | Version |
|-----------|---------|
| Kubernetes (default) | v1.31.4 |
| CRI-O | From Fedora CoreOS repos via rpm-ostree |
| CNI plugins | v1.6.0 |
| crictl | v1.31.1 |
| Calico | v3.29.1 |
| Flannel | v0.26.1 |
| Butane (host helper) | v0.23.0 (installed by `prerequisites.sh` / `01-host-kvm-setup.sh` if missing) |
| Butane document | variant `fcos` · version `1.5.0` |
| Pause image | `registry.k8s.io/pause:3.10` |
| Python | ≥ 3.10 |
| Installer package | **1.2.8** (stable) |
| FastAPI app | **1.2.8** |

---

## 11. Operational markers & verification

| Marker / check | Meaning |
|----------------|---------|
| `sudo /usr/local/bin/kubeops-install status` | Host installer unit + HTTP health |
| `systemctl is-active kubeops-installer` | Installer service up |
| `systemctl is-active haproxy kubeops-api-vip` | VIP + LB up |
| `/var/lib/k8s-node-prepared` | Guest prepare succeeded |
| `/var/lib/k8s-bootstrapped` | Guest init or join succeeded |
| `systemctl is-active crio` | Guest CRI-O up |
| `systemctl is-active kubeops-telemetry.timer` | CP progress agent timer |
| `https://192.168.200.5:6443/readyz` | HA API VIP healthy |
| `kubectl get nodes` | All Ready |
| `GET /api/health` | Installer + artifacts + progress counts |
| `GET /api/cluster/progress` | Per-CP phase / percent / conditions |
| `GET /api/cluster/join-info` | Credentials published (404 until primary finishes) |

```bash
sudo /usr/local/bin/kubeops-install status
systemctl is-active haproxy kubeops-api-vip
ip -4 addr show virbr-k8s | grep 192.168.200.5
ss -lntp | grep -E '8787|6443'

virsh list --all
virsh net-dhcp-leases k8snet
kubectl get nodes -o wide
kubectl get pods -n kubeops-cni
kubectl get pods,svc -n kubeops-dns
curl -sk https://192.168.200.5:6443/readyz
curl -s http://127.0.0.1:8787/api/health | jq
TOKEN=$(sudo grep '^KUBEOPS_API_TOKEN=' /etc/kubeops/installer.env | cut -d= -f2-)
curl -sS -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8787/api/cluster/progress | jq
```

---

## 12. Host notes & known lab constraints

- **Hypervisor-only host:** `00-host-cleanup.sh` removes host kubelet/containerd so Kubernetes runs only in guests.  
- **AppArmor / Ignition:** For fw_cfg Ignition injection, QEMU may need `security_driver = "none"` in `/etc/libvirt/qemu.conf`. The ISO path uses HTTP Ignition URLs instead.  
- **HAProxy VIP:** Build with §6 / `scripts/04-setup-haproxy-vip.sh` **before** multi-CP joins; secondaries join the VIP, not a node IP. VIP unit waits for `virbr-k8s`; HAProxy starts after VIP (bind failure if VIP missing).  
- **Console from laptop:** VIP does **not** front `:30443`/`:32056`. Use host DNAT + `ClusterOIDC.spec.issuerURL` + `kube-system/kubeops-extra-public-ips` (see §15 laptop console). Insert FORWARD accepts **before** libvirt `LIBVIRT_FWI` REJECT.  
- **Lab IP / node changes:** Prefer **Generate Ignition** (syncs Lab network + applies DHCP/HAProxy). Or edit Lab network IPs (MACs stay fixed) → **Apply network** → Generate → Build ISOs → Deploy (same MACs). Use Deploy status **Stop** / **Start** / **Destroy** for VM lifecycle.  
- **Installer must stay up** until all nodes have joined — use `kubeops-install` / systemd (`Restart=always`), not a manual nohup session.  
- **Progress telemetry** is systemd-only on CPs (no busybox static pod / Docker Hub pull for telemetry).  
- **Flexvolume:** kube-controller-manager path remapped for FCOS immutability.  
- **conntrack-tools:** Layered via rpm-ostree for kube-proxy/kubeadm.  
- **Secrets:** Do not commit `installer/output/`, `.api-token`, `.cluster-secrets.json`, `.join-info.json`, `/etc/kubeops/installer.env`, `kube/config`, or private SSH keys (see `.gitignore`).

---

## 13. Security & secrets handling (production)

| Control | Behavior |
|---------|----------|
| API auth | Fail-closed `KUBEOPS_API_TOKEN` on join-info, `/artifacts`, `/ign`, downloads (Bearer or `?token=`) |
| Bind | Prefer `KUBEOPS_BIND=192.168.200.1` in `/etc/kubeops/installer.env` — do not expose `:8787` to untrusted nets |
| Host service | Run via `kubeops-installer.service` only; rotate token by editing env + `systemctl restart` |
| Bootstrap secrets | kubeadm token + certificate key only on **primary** Ignition; secondaries fetch via auth API |
| `cluster.json` | Redacted; secrets only in `.cluster-secrets.json` / `.api-token` (`0600`, not zipped) |
| Token TTL | Default `24h`; `ttl=0` rejected unless `KUBEOPS_ALLOW_TOKEN_TTL_ZERO=1` |
| Join CA | `ca_cert_hash` required; unsafe CA-skip removed |
| Artifacts | SHA-256 pinned in Ignition; verified before `chmod +x` |
| Image policy | Distro `policy.json` only (no `insecureAcceptAnything`) |
| Path containment | `/ign` and downloads resolve under serve/output roots |
| Join temp files | `/tmp/kubeops-join-info.json` mode `0600` |
| CNI NS | Privileged PSA required for Calico; default-deny NetworkPolicy applied |

Treat generate output, API token, and join-info as **cluster secrets** for the install window.

---

## 14. Requirements

| Layer | Requirement |
|-------|-------------|
| Host OS | Ubuntu (scripts use `apt`); KVM/libvirt capable |
| Host packages | qemu-kvm, libvirt, virtinst, curl, jq, python3 ≥ 3.10 (RHEL 9: `python3.12`), butane; **Go** (≥1.22) when Install KubeOps Platform is on |
| Guests | Fedora CoreOS (live ISO install) |
| Network | L3 reachability from VMs to installer host and VIP |
| Multi-CP HA | HAProxy (or similar) on `control_plane_endpoint` — see §6 |

---

## 15. License / project status

Stable release **1.2.8** — automated FCOS + kubeadm HA labs with production-oriented installer auth, artifact pinning, **systemd host installer**, **Ignition-embedded ISO Creation**, **KVM Deployer** (lab network + VM lifecycle), **platform version pick**, Monitor Host **kubeconfig download/save**, HAProxy VIP helpers, and **systemd-only** CP progress. The Ignition / customized-ISO zero-touch path is the primary supported workflow; legacy `scripts/03-bootstrap-cluster.sh` and static `butane/`/`ignition/` remain for reference.

### 1.2.8 highlights

- Install from a home checkout into a root-owned runtime under `/opt/kubeops-engine`. Verify HTTP health before reporting success.
- Benchmark Fedora release and update mirrors on the guest and bound cancellation time.
- Preserve the primary control plane across bootstrap retries and refresh the controller-manager manifest on CoreOS.

See [upgrade instructions and verification](docs/RELEASE-1.2.8.md).

### 1.2.7 highlights

- **Lab network ↔ Ignition** — Generate syncs node hostname/role/IP into Lab network (fixed MAC pool in background; UI shows only needed rows) and applies `k8snet` + HAProxy
- **Platform version select** — Cluster form picks kubeops-platform version (default **latest**); `GET /api/platform/versions`, `--platform-version`, packages into `artifacts/kubeops-platform/`
- **Monitor kubeconfig** — after all CP `node_ready:on`: **Download kubeconfig** + **Save to host** → `/root/<cluster-name>-config`
- **KVM Deploy status power** — **Stop** / **Start** / **Destroy** all cluster VMs (`POST /api/kvm/manage`)
- **Host check accordion** — eligibility badge always visible; detailed checks collapsed until expanded (auto-opens on failure)
- **Installer Go env** — systemd unit PATH includes `/usr/local/go/bin`; `HOME`/`GOPATH`/`GOMODCACHE` set for platform operator builds
- **KVM Deployer UI** — Lab network, host check, ISO-run VM sizing (+/−), deploy via libvirt, status → Monitor Host
- **CNI race guard** — drop CRI-O default `cni0`/`10.85.0.0/16` before Flannel/Calico
- **Platform on all CPs** — every CP preloads images; primary deploys after all expected CPs are Ready
- **Untaint toggle** — optional remove CP `NoSchedule` for workloads
- **`kubeops-install restart`** — reinstall package into venv, refresh unit, restart
- **`kubeops-install uninstall [--purge]`** — stop/disable and remove the systemd unit (optional purge of installer.env)

### Laptop console access (lab)

API VIP (`192.168.200.5:6443`) stays on the libvirt bridge. Console `:30443` and Dex `:32056` are NodePorts — from a LAN laptop, DNAT the hypervisor LAN IP (example `192.168.222.142`) to a Ready node and point OIDC at that front:

```bash
# Host: persist DNAT (see /etc/kubeops/console-portforward.sh + kubeops-console-portforward.service)
# Cluster: tell operators about the LAN front
kubectl -n kube-system create configmap kubeops-extra-public-ips \
  --from-literal=ips=192.168.222.142 --dry-run=client -o yaml | kubectl apply -f -
kubectl patch clusteroidc cluster --type=merge \
  -p '{"spec":{"issuerURL":"http://192.168.222.142:32056/dex"}}'
```

Browser: `https://<hypervisor-lan-ip>:30443/` → Dex → `kubeadmin` (private window if cookies conflict).
