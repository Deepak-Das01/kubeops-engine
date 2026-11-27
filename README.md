# KubeOps Engine

**Product version:** **1.0.7** (stable)  
**Product type:** Zero-touch Kubernetes lab platform for KVM + Fedora CoreOS (production-auth hardened)  
**Repository:** [Deepak-Das01/kubeops-engine](https://github.com/Deepak-Das01/kubeops-engine)

KubeOps Engine turns an Ubuntu KVM host into a self-bootstrapping Kubernetes lab. You generate Fedora CoreOS Ignition (GUI or CLI), install VMs from the FCOS live ISO, and leave the installer API running. Nodes then install **CRI-O**, **kubeadm**, and your chosen CNI, form the cluster, and join additional control-planes or workers — without SSH injection for the happy path.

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
| **Install method** | FCOS live ISO + `coreos.inst.ignition_url` |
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

Validated reference layout (libvirt NAT `k8snet`):

| Node | Hostname | IP | Role | MAC (DHCP reservation) |
|------|----------|-----|------|------------------------|
| Primary CP | `cp1` or `cp1.kubeops.com` | `192.168.200.10` | control-plane (primary / init) | `52:54:00:c1:00:01` |
| Secondary CP | `cp2` or `cp2.kubeops.com` | `192.168.200.11` | control-plane (join) | `52:54:00:c1:00:02` |
| Secondary CP | `cp3` or `cp3.kubeops.com` | `192.168.200.12` | control-plane (join) | `52:54:00:c1:00:03` |

| Host / service | Address | Purpose |
|----------------|---------|---------|
| KVM gateway | `192.168.200.1` | NAT gateway; typically runs installer + rootfs HTTP |
| Libvirt network | `k8snet` · `192.168.200.0/24` | DHCP + static host entries |
| DHCP pool | `192.168.200.100`–`200` | Dynamic leases (static hosts reserved above) |
| API VIP / LB | `192.168.200.5:6443` | **HAProxy** on host → CP `:6443` (see §6) |
| Ignition / join-info / artifacts | `http://192.168.200.1:8787` (or host LAN IP) | FastAPI installer (**auth required**) |
| FCOS rootfs (optional) | `http://192.168.200.1:8000/...` | Live ISO `coreos.live.rootfs_url` |

Workers are supported (`role: worker`); they use the same prepare/bootstrap path and join without `--control-plane`.

---

## 3. Product components

```text
kubeops-engine/
├── README.md                 # This product document
├── k8snet.xml                # Libvirt NAT network definition
├── installer/                # Product core: GUI + CLI + API + scripts embedded in Ignition
│   ├── pyproject.toml        # Package kubeops-installer 1.0.7 · entrypoint kubeops-ignition
│   ├── requirements.txt
│   ├── static/               # Web UI (index.html, app.js, styles.css)
│   ├── artifacts/            # Host mirror (downloaded; gitignored)
│   ├── output/               # Generated Ignition runs (gitignored)
│   └── kubeops_installer/
│       ├── models.py         # ClusterSpec / NodeSpec validation
│       ├── generator.py      # Butane render + butane compile + cluster.json
│       ├── mirror.py         # Prefetch kube/CNI artifacts + SHA-256
│       ├── security.py       # API Bearer / ?token= helpers
│       ├── progress.py       # CP progress store for dashboard
│       ├── app.py            # FastAPI GUI + join-info + /ign + /artifacts
│       ├── cli.py            # kubeops-ignition CLI
│       ├── prepare-k8s-node.sh
│       ├── bootstrap-cluster.sh
│       └── report-progress.sh / kubeops-telemetry-*.sh
├── bin/                      # Copies of prepare/bootstrap for host/legacy use
├── scripts/                  # Host helpers (cleanup → KVM → VMs → HAProxy VIP → legacy)
├── butane/ / ignition/       # Legacy static Butane/Ignition (pre-generator)
├── ssh/                      # Lab SSH key material (private key gitignored)
└── kube/config               # Admin kubeconfig after bootstrap (gitignored)
```

### 3.1 Ignition Installer (GUI + API)

| Item | Detail |
|------|--------|
| Package | `kubeops-installer` |
| Start | `python -m kubeops_installer` or `uvicorn` via CLI `serve` |
| Default bind | Prefer lab NIC via `KUBEOPS_BIND` (default `0.0.0.0`); port **8787** (`KUBEOPS_PORT`) |
| Auth | Fail-closed Bearer/`?token=` on join-info, artifacts, `/ign`, downloads (`KUBEOPS_API_TOKEN`) |
| UI | Brand: **KubeOps Engine** — cluster / nodes / access wizard |
| Stack | FastAPI · Uvicorn · Pydantic v2 · Butane binary on PATH |

**HTTP surface**

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| `GET` | `/` | no | Installer UI |
| `GET` | `/static/*` | no | UI assets |
| `GET` | `/api/health` | no | Health (no secrets): butane, join-info present, artifact readiness |
| `POST` | `/api/generate` | no* | Generate Butane/Ignition; returns `api_token` + `?token=` Ignition URLs |
| `GET` | `/api/download/{name}.zip` | **yes** | Download generated zip |
| `GET` | `/ign/{hostname}.ign` | **yes** (`?token=` for ISO) | Serve Ignition |
| `GET`/`PUT`/`DELETE` | `/api/cluster/join-info` | **yes** | Publish / poll / clear join credentials |
| `POST` | `/api/artifacts/ensure` | **yes** | Prefetch host artifact mirror |
| `GET` | `/artifacts/*` | **yes** | Checksummed kube/CNI mirror |

\*Generate stays open so the UI can bootstrap a token; bind the installer to a trusted lab NIC. Set `KUBEOPS_REQUIRE_AUTH=0` only for break-glass.

On GUI start and on generate (when auto-bootstrap is on), the product **prefetches** artifacts into `installer/artifacts/` and writes `checksums.json`.

### 3.2 CLI — `kubeops-ignition`

| Command | Purpose |
|---------|---------|
| `generate` | Build per-node `.bu` / `.ign`, `cluster.json`, `install-hints.txt`, `manifest.json` |
| `artifacts` | Download/update host mirror for a Kubernetes version |
| `serve` | HTTP-serve a generate output dir + join-info API + `/artifacts` |
| `zip` | Zip an existing output directory |

**`generate` flags**

| Flag | Default | Description |
|------|---------|-------------|
| `--node hostname:role[:ip]` | required (repeatable) | Node; role `control-plane` or `worker` |
| `--ssh-key` / `--ssh-key-file` | required (≥1 key) | SSH public key(s) for `core` |
| `--cni` | `calico` | `calico` \| `flannel` |
| `--pod-cidr` | CNI default | Pod network CIDR |
| `--k8s-version` | `v1.31.4` | Kubernetes version (`v` prefix optional) |
| `--password` / `--password-env` | none | Optional password for `core` (SHA-512 hash in Ignition) |
| `--out` | timestamp under `installer/output/` | Output directory |
| `--serve-base` | `http://HOST:8787` | Base URL written into install hints / derived join & artifact URLs |
| `--auto-bootstrap` | **on** | Embed zero-touch init/join |
| `--no-auto-bootstrap` | — | Prepare CRI-O/kubeadm only |
| `--control-plane-endpoint` | auto for single CP | VIP/LB `host:port` (required for multi-CP auto-bootstrap) |
| `--join-info-url` | `<serve-base>/api/cluster/join-info` | PUT/GET join credentials |
| `--artifact-base` | `<serve-base>/artifacts` | HTTP base for binaries/manifests |
| `--api-token` | env / generated | Bearer token for join-info + artifacts + `/ign` |
| `--bootstrap-token-ttl` | `24h` | kubeadm bootstrap token TTL (`0` blocked unless `KUBEOPS_ALLOW_TOKEN_TTL_ZERO=1`) |

### 3.3 Cluster / node data model

**NodeSpec**

| Field | Rules |
|-------|--------|
| `hostname` | DNS label or FQDN (`cp1`, `cp1.kubeops.com`); lowercase; unique; **not** an IP |
| `role` | `control-plane` \| `worker` |
| `ip` | Optional IPv4; **required** when `auto_bootstrap` is true |

**ClusterSpec**

| Field | Default / notes |
|-------|-----------------|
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

### 3.4 Generated artifacts (per run)

Each generate writes a directory such as `installer/output/fresh-20261126T185708Z/`:

| File | Contents |
|------|----------|
| `{hostname}.bu` | Butane 1.5.0 (FCOS) source |
| `{hostname}.ign` | Compiled Ignition JSON |
| `cluster.json` | Spec snapshot with **redacted** bootstrap secrets + security flags |
| `.cluster-secrets.json` | `0600` side file: api_token, bootstrap_token, certificate_key (not in zip) |
| `.api-token` | `0600` token for `serve` / host env |
| `install-hints.txt` | Kernel args with `?token=` Ignition URLs |
| `manifest.json` | File list |
| `{id}.zip` | Zip of public files (**excludes** `.api-token` / `.cluster-secrets.json`) |

Output dirs are gitignored. Never commit `.api-token` or `.cluster-secrets.json`.

### 3.5 What Ignition embeds on each node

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
| `prepare-k8s-node.service` | Oneshot; marker `/var/lib/k8s-node-prepared` |
| `kubeops-bootstrap.service` | Oneshot after prepare; marker `/var/lib/k8s-bootstrapped`; restart on failure |
| `zincati.service` | **Masked** (disable auto OS updates during lab life) |
| `core` user | SSH authorized keys; optional password hash |

**Bootstrap roles** (derived at generate time):

| Node | `KUBEOPS_BOOTSTRAP` |
|------|---------------------|
| First control-plane in the node list | `primary` → `kubeadm init` |
| Other control-planes | `secondary` → `kubeadm join --control-plane` |
| Workers | `worker` → `kubeadm join` |

### 3.6 Node prepare — `prepare-k8s-node.sh`

Runs once (unless incomplete), logs to `/var/log/kubeops-prepare.log`.

| Step | Detail |
|------|--------|
| Packages | `rpm-ostree install` **cri-o**, **cri-tools**, **conntrack-tools** (live apply or reboot if needed) |
| Binaries | Mirror first (Bearer auth) with **SHA-256 verify**, else HTTPS `dl.k8s.io` |
| CNI plugins | `cni-plugins-linux-amd64-v1.6.0.tgz` → `/opt/cni/bin` (checksummed) |
| crictl | `v1.31.1` tarball if missing (checksummed) |
| Storage | `/etc/containers/storage.conf` (overlay) |
| CRI-O | `plugin_dirs=/opt/cni/bin`; systemd cgroup; pause `registry.k8s.io/pause:3.10` |
| Policy | Distro `policy.json` only — **never** `insecureAcceptAnything` fallback |
| kubelet unit | systemd unit + kubeadm drop-in |
| Hardening | **CRI-O `WatchdogSec=0`** (watchdog trips before CNI exists) |
| Downloads | Curl with retries (5 attempts × URL, plus curl `--retry`) |
| Marker | `/var/lib/k8s-node-prepared` |

### 3.7 Node bootstrap — `bootstrap-cluster.sh`

Logs to `/var/log/kubeops-bootstrap.log`.

| Capability | Detail |
|------------|--------|
| Wait | Prepare marker + CRI-O socket / crictl |
| Primary | `kubeadm init` with `--upload-certs`, finite `--token-ttl` (default 24h), advertise IP, pod CIDR, CRI-O |
| Retries | Init/join up to **5** attempts with `kubeadm reset` between failures |
| Flexvolume | Remap controller-manager hostPath → `/var/lib/kubelet/volumeplugins` (FCOS-safe) |
| CNI | Apply into **`kubeops-cni`** + default-deny NetworkPolicy |
| DNS | Relocate CoreDNS only after new Deployment Ready; preserve `kube-dns` ClusterIP in **`kubeops-dns`** |
| Publish | Authenticated `PUT` join-info (token, cert key, **required** CA hash, endpoint) |
| Secondaries / workers | Poll authenticated join-info; join **requires** `ca_cert_hash` (no unsafe CA skip) |
| Marker | `/var/lib/k8s-bootstrapped` |

**Join-info payload fields:** `control_plane_endpoint`, `token`, `certificate_key`, `ca_cert_hash` (required), `k8s_version`, `published_at`. Host file `installer/output/.join-info.json` mode `0600`.

### 3.8 Host artifact mirror — `mirror.py`

Prefetch directory: `installer/artifacts/`

| Artifact | Version / location |
|----------|-------------------|
| `kubeadm` / `kubelet` / `kubectl` | `{k8s_version}/` from `dl.k8s.io` |
| CNI plugins | `v1.6.0` |
| crictl | `v1.31.1` |
| Calico manifest | `calico-v3.29.1.yaml` |
| Flannel manifest | `kube-flannel-v0.26.1.yml` |

Served at `http://<serve-host>:8787/artifacts/...` (auth required). Writes `checksums.json` for SHA-256 pin/verify on guests. Nodes prefer this mirror over the public internet.

### 3.9 Host scripts (optional / legacy)

| Script | Purpose |
|--------|---------|
| `scripts/00-host-cleanup.sh` | Strip host Kubernetes/containerd so the machine is hypervisor-only |
| `scripts/01-host-kvm-setup.sh` | Disk for libvirt images, KVM packages, pool, `k8snet`, install Butane |
| `scripts/02-create-vms.sh` | Example `virt-install` ISO path for legacy Ignition HTTP |
| `scripts/03-bootstrap-cluster.sh` | **Legacy** SSH-driven kubeadm (superseded by zero-touch Ignition bootstrap) |
| `scripts/04-setup-haproxy-vip.sh` | Install HAProxy + API VIP `192.168.200.5:6443` (copy-paste alternative in §6) |

With auto-bootstrap Ignition, **prefer GUI/CLI generate + keep `:8787` up**; `03-bootstrap-cluster.sh` is not required for the zero-touch path.

### 3.10 Supporting assets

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
| Host HAProxy VIP script | Yes | `scripts/04-setup-haproxy-vip.sh` |
| CP progress dashboard | Yes | Hybrid systemd + `kubeops-telemetry` static pod → `/api/cluster/progress` |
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
2. Installer listening on the `serve-base` host/port for the whole bootstrap window (`KUBEOPS_API_TOKEN` set).  
3. Artifact mirror populated (`kubeops-ignition artifacts` or GUI generate).  
4. **HAProxy (or other LB) on `control_plane_endpoint`** — see **§6** (`192.168.200.5:6443` → all CP `:6443`). Must be up **before** secondary joins.  
5. FCOS live ISO + optional rootfs HTTP for `coreos.live.rootfs_url`.

### Control-plane progress (dashboard)

After generate, the UI **Progress** panel lists each CP as `pending`. The installer learns install started when the live ISO fetches `/ign/<host>.ign` (`ignition_fetched`). Guests then report via:

1. **systemd** `kubeops-telemetry.timer` + prepare/bootstrap hooks (`report-progress.sh`)
2. **static pod** `kubeops-telemetry` in namespace `kubeops-telemetry` (`/etc/kubernetes/manifests/kubeops-telemetry.yaml`) after kubeadm

API (auth required): `GET|DELETE /api/cluster/progress`, `PUT /api/cluster/nodes/{hostname}/progress`. Keep `:8787` up for the whole window.

---

## 6. HAProxy API VIP (copy-paste)

Multi control-plane kubeadm uses a shared **API endpoint**. On the KubeOps lab host that is also the libvirt gateway, run HAProxy on a secondary IP (**VIP**) on `virbr-k8s`.

| Setting | Lab default |
|---------|-------------|
| VIP | `192.168.200.5` |
| Frontend | `192.168.200.5:6443` (TCP) |
| Backends | `192.168.200.10/11/12:6443` (cp1/cp2/cp3) |
| Bridge | `virbr-k8s` (libvirt `k8snet`) |

### 6.1 One-shot script

```bash
sudo /root/kubeops-engine/scripts/04-setup-haproxy-vip.sh
```

Optional overrides:

```bash
sudo env \
  KUBEOPS_API_VIP=192.168.200.5 \
  KUBEOPS_VIP_BRIDGE=virbr-k8s \
  KUBEOPS_CP1=192.168.200.10 \
  KUBEOPS_CP2=192.168.200.11 \
  KUBEOPS_CP3=192.168.200.12 \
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
  server cp1 192.168.200.10:6443 check fall 3 rise 2
  server cp2 192.168.200.11:6443 check fall 3 rise 2
  server cp3 192.168.200.12:6443 check fall 3 rise 2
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

## 7. Quick start

### 7.1 Installer

```bash
cd /root/kubeops-engine/installer
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# Prefetch HA VIP first for multi-CP (see §6)
sudo /root/kubeops-engine/scripts/04-setup-haproxy-vip.sh

# GUI + API (preferred for zero-touch — leave running)
# Prefer binding to the lab NIC in production: export KUBEOPS_BIND=192.168.200.1
python -m kubeops_installer
# → http://0.0.0.0:8787/  (auth enabled; token printed / written on generate)
```

### 7.2 CLI generate (3-CP HA example)

```bash
source /root/kubeops-engine/installer/.venv/bin/activate

kubeops-ignition generate \
  --ssh-key-file /root/kubeops-engine/ssh/id_ed25519.pub \
  --node cp1:control-plane:192.168.200.10 \
  --node cp2:control-plane:192.168.200.11 \
  --node cp3:control-plane:192.168.200.12 \
  --cni calico \
  --control-plane-endpoint 192.168.200.5:6443 \
  --serve-base http://192.168.200.1:8787 \
  --bootstrap-token-ttl 24h \
  --out ./output/my-ha

# Serve Ignition + join-info + artifacts (loads .api-token automatically)
kubeops-ignition serve --dir ./output/my-ha --port 8787 --bind 0.0.0.0
# or: export KUBEOPS_API_TOKEN=$(cat ./output/my-ha/.api-token)
```

### 7.3 Prefetch artifacts only

```bash
kubeops-ignition artifacts --k8s-version v1.31.4
```

### 7.4 ISO kernel arguments (from `install-hints.txt`)

```text
ignition.platform.id=metal
coreos.inst.install_dev=/dev/vda
coreos.inst.ignition_url=http://192.168.200.1:8787/ign/cp1.ign?token=<KUBEOPS_API_TOKEN>
```

(Plus console / `coreos.live.rootfs_url` as required by your live ISO setup. The `?token=` query is required when installer auth is enabled.)

### 7.5 Access the cluster

```bash
# From primary after bootstrap, or:
export KUBECONFIG=/root/kubeops-engine/kube/config
kubectl get nodes -o wide
kubectl get pods -n kubeops-cni
kubectl get pods,svc -n kubeops-dns
curl -sk https://192.168.200.5:6443/readyz

ssh -i /root/kubeops-engine/ssh/id_ed25519 core@192.168.200.10
# logs: sudo journalctl -u prepare-k8s-node -u kubeops-bootstrap -f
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

| Variable | Where | Purpose |
|----------|--------|---------|
| `KUBEOPS_PORT` | Host installer | Force listen port (default `8787`) |
| `KUBEOPS_BIND` | Host installer | Bind address (prefer lab NIC, e.g. `192.168.200.1`) |
| `KUBEOPS_API_TOKEN` | Host installer / guests | Bearer / `?token=` for join-info, artifacts, `/ign` |
| `KUBEOPS_REQUIRE_AUTH` | Host installer | Set `0` only for break-glass (auth off) |
| `KUBEOPS_K8S_VERSION` | Host installer start | Default version for artifact warm-up |
| `KUBEOPS_SERVE_DIR` | CLI `serve` | Directory of `.ign` files |
| `KUBEOPS_API_VIP` | `04-setup-haproxy-vip.sh` | VIP address (default `192.168.200.5`) |
| `KUBEOPS_VIP_BRIDGE` | `04-setup-haproxy-vip.sh` | Bridge iface (default `virbr-k8s`) |
| `KUBEOPS_CP1`/`CP2`/`CP3` | `04-setup-haproxy-vip.sh` | Backend CP IPs |
| `KUBEOPS_*` in `/etc/kubeops/cluster.env` | Guests | Full bootstrap contract |

Guest `cluster.env` keys include:  
`KUBEOPS_AUTO_BOOTSTRAP`, `KUBEOPS_ROLE`, `KUBEOPS_BOOTSTRAP`, `KUBEOPS_HOSTNAME`, `KUBEOPS_ADVERTISE_IP`, `KUBEOPS_CONTROL_PLANE_ENDPOINT`, `KUBEOPS_POD_CIDR`, `KUBEOPS_CNI`, `KUBEOPS_K8S_VERSION`, `KUBEOPS_JOIN_INFO_URL`, `KUBEOPS_API_TOKEN`, `KUBEOPS_BOOTSTRAP_TOKEN`, `KUBEOPS_CERTIFICATE_KEY`, `KUBEOPS_BOOTSTRAP_TOKEN_TTL`, `KUBEOPS_CRI_SOCKET`, `KUBEOPS_ARTIFACT_BASE`, `KUBEOPS_ARTIFACT_CHECKSUMS`.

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
| Butane (host helper) | v0.23.0 (installed by `01-host-kvm-setup.sh` if missing) |
| Butane document | variant `fcos` · version `1.5.0` |
| Pause image | `registry.k8s.io/pause:3.10` |
| Python | ≥ 3.10 |
| Installer package | **1.0.7** (stable) |
| FastAPI app | **1.0.7** |

---

## 11. Operational markers & verification

| Marker / check | Meaning |
|----------------|---------|
| `/var/lib/k8s-node-prepared` | Prepare succeeded |
| `/var/lib/k8s-bootstrapped` | Init or join succeeded |
| `systemctl is-active crio` | CRI-O up |
| `https://192.168.200.5:6443/readyz` | HA API VIP healthy |
| `kubectl get nodes` | All Ready |
| `GET /api/health` | Installer + artifacts + join-info status |
| `GET /api/cluster/join-info` | Credentials published (404 until primary finishes) |

```bash
virsh list --all
virsh net-dhcp-leases k8snet
kubectl get nodes -o wide
kubectl get pods -n kubeops-cni
kubectl get pods,svc -n kubeops-dns
curl -sk https://192.168.200.5:6443/readyz
curl -s http://192.168.200.1:8787/api/health | jq
```

---

## 12. Host notes & known lab constraints

- **Hypervisor-only host:** `00-host-cleanup.sh` removes host kubelet/containerd so Kubernetes runs only in guests.  
- **AppArmor / Ignition:** For fw_cfg Ignition injection, QEMU may need `security_driver = "none"` in `/etc/libvirt/qemu.conf`. The ISO path uses HTTP Ignition URLs instead.  
- **HAProxy VIP:** Build with §6 / `scripts/04-setup-haproxy-vip.sh` **before** multi-CP joins; secondaries join the VIP, not a node IP.  
- **Installer must stay up** until all nodes have joined (auth join-info + `/artifacts`).  
- **Flexvolume:** kube-controller-manager path remapped for FCOS immutability.  
- **conntrack-tools:** Layered via rpm-ostree for kube-proxy/kubeadm.  
- **Secrets:** Do not commit `installer/output/`, `.api-token`, `.cluster-secrets.json`, `.join-info.json`, `kube/config`, or private SSH keys (see `.gitignore`).

---

## 13. Security & secrets handling (production)

| Control | Behavior |
|---------|----------|
| API auth | Fail-closed `KUBEOPS_API_TOKEN` on join-info, `/artifacts`, `/ign`, downloads (Bearer or `?token=`) |
| Bind | Set `KUBEOPS_BIND` to the lab bridge IP — do not expose `:8787` to untrusted nets |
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
| Host packages | qemu-kvm, libvirt, virtinst, curl, jq, python3 ≥ 3.10, butane |
| Guests | Fedora CoreOS (live ISO install) |
| Network | L3 reachability from VMs to installer host and VIP |
| Multi-CP HA | HAProxy (or similar) on `control_plane_endpoint` — see §6 |

---

## 15. License / project status

Stable release **1.0.7** — automated FCOS + kubeadm HA labs with production-oriented installer auth, artifact pinning, and **kubeops-telemetry** control-plane progress on the installer dashboard. The Ignition zero-touch path is the primary supported workflow; legacy `scripts/03-bootstrap-cluster.sh` and static `butane/`/`ignition/` remain for reference.
