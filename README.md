# KubeOps Engine

**Product version:** installer `0.1.0` · API `0.3.0`  
**Product type:** Zero-touch Kubernetes lab platform for KVM + Fedora CoreOS  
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
| Primary CP | `cp1.kubeops.com` | `192.168.200.10` | control-plane (primary / init) | `52:54:00:c1:00:01` |
| Secondary CP | `cp2.kubeops.com` | `192.168.200.11` | control-plane (join) | `52:54:00:c1:00:02` |
| Secondary CP | `cp3.kubeops.com` | `192.168.200.12` | control-plane (join) | `52:54:00:c1:00:03` |

| Host / service | Address | Purpose |
|----------------|---------|---------|
| KVM gateway | `192.168.200.1` | NAT gateway; typically runs installer + rootfs HTTP |
| Libvirt network | `k8snet` · `192.168.200.0/24` | DHCP + static host entries |
| DHCP pool | `192.168.200.100`–`200` | Dynamic leases (static hosts reserved above) |
| API VIP / LB | `192.168.200.5:6443` | HAProxy (or equivalent) → CP `:6443` |
| Ignition / join-info / artifacts | `http://192.168.200.1:8787` | FastAPI installer |
| FCOS rootfs (optional) | `http://192.168.200.1:8000/...` | Live ISO `coreos.live.rootfs_url` |

Workers are supported (`role: worker`); they use the same prepare/bootstrap path and join without `--control-plane`.

---

## 3. Product components

```text
kubeops-engine/
├── README.md                 # This product document
├── k8snet.xml                # Libvirt NAT network definition
├── installer/                # Product core: GUI + CLI + API + scripts embedded in Ignition
│   ├── pyproject.toml        # Package kubeops-installer 0.1.0 · entrypoint kubeops-ignition
│   ├── requirements.txt
│   ├── static/               # Web UI (index.html, app.js, styles.css)
│   ├── artifacts/            # Host mirror (downloaded; gitignored)
│   ├── output/               # Generated Ignition runs (gitignored)
│   └── kubeops_installer/
│       ├── models.py         # ClusterSpec / NodeSpec validation
│       ├── generator.py      # Butane render + butane compile + cluster.json
│       ├── mirror.py         # Prefetch kube/CNI artifacts
│       ├── app.py            # FastAPI GUI + join-info + /ign + /artifacts
│       ├── cli.py            # kubeops-ignition CLI
│       ├── prepare-k8s-node.sh
│       └── bootstrap-cluster.sh
├── bin/                      # Copies of prepare/bootstrap for host/legacy use
├── scripts/                  # Host lifecycle helpers (cleanup → KVM → VMs → legacy bootstrap)
├── butane/ / ignition/       # Legacy static Butane/Ignition (pre-generator)
├── ssh/                      # Lab SSH key material (private key gitignored)
└── kube/config               # Admin kubeconfig after bootstrap (gitignored)
```

### 3.1 Ignition Installer (GUI + API)

| Item | Detail |
|------|--------|
| Package | `kubeops-installer` |
| Start | `python -m kubeops_installer` or `uvicorn` via CLI `serve` |
| Default bind | `0.0.0.0`, port **8787** (or next free in `8787`–`8836`; override `KUBEOPS_PORT`) |
| UI | Brand: **KubeOps Engine** — cluster / nodes / access wizard |
| Stack | FastAPI · Uvicorn · Pydantic v2 · Butane binary on PATH |

**HTTP surface**

| Method | Path | Purpose |
|--------|------|---------|
| `GET` | `/` | Installer UI |
| `GET` | `/static/*` | UI assets |
| `GET` | `/api/health` | Health: butane present, latest output, join-info, artifact status |
| `POST` | `/api/generate` | Validate spec → generate Butane/Ignition → zip → return URLs |
| `GET` | `/api/download/{name}.zip` | Download generated zip |
| `GET` | `/ign/{hostname}.ign` | Serve Ignition for ISO `coreos.inst.ignition_url` |
| `GET`/`PUT`/`DELETE` | `/api/cluster/join-info` | Publish / poll / clear join credentials |
| `POST` | `/api/artifacts/ensure?k8s_version=` | Prefetch host artifact mirror |
| `GET` | `/artifacts/*` | Static mirror of kube binaries + CNI manifests |

On GUI start and on generate (when auto-bootstrap is on), the product **prefetches** artifacts into `installer/artifacts/`.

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

### 3.4 Generated artifacts (per run)

Each generate writes a directory such as `installer/output/fresh-20261126T185708Z/`:

| File | Contents |
|------|----------|
| `{hostname}.bu` | Butane 1.5.0 (FCOS) source |
| `{hostname}.ign` | Compiled Ignition JSON |
| `cluster.json` | Spec snapshot + bootstrap token + certificate key + timestamps |
| `install-hints.txt` | Kernel args / URLs / operational reminders |
| `manifest.json` | File list |
| `{id}.zip` | Zip of the above (GUI generate) |

**Secrets in `cluster.json` (treat as sensitive):** `bootstrap_token`, `certificate_key`. Output dirs are gitignored.

### 3.5 What Ignition embeds on each node

| Path / unit | Purpose |
|-------------|---------|
| `/etc/hostname` | Node hostname / FQDN |
| `/etc/sysctl.d/99-kubernetes.conf` | `ip_forward`, bridge-nf-call-* |
| `/etc/modules-load.d/k8s.conf` | `overlay`, `br_netfilter` |
| `/etc/kubeops/role` | `control-plane` or `worker` |
| `/etc/kubeops/cni`, `pod-cidr`, `k8s-version` | Cluster choices |
| `/etc/kubeops/cluster.env` | Full bootstrap env (token, endpoint, artifact base, …) mode `0600` |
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
| Binaries | `kubeadm`, `kubelet`, `kubectl` from **artifact mirror first**, then `dl.k8s.io` |
| CNI plugins | `cni-plugins-linux-amd64-v1.6.0.tgz` → `/opt/cni/bin` |
| crictl | `v1.31.1` tarball if missing |
| Storage | `/etc/containers/storage.conf` (overlay) |
| CRI-O | systemd cgroup manager; pause `registry.k8s.io/pause:3.10` |
| Policy | Ensure `/etc/containers/policy.json` |
| kubelet unit | systemd unit + kubeadm drop-in |
| Hardening | **CRI-O `WatchdogSec=0`** (watchdog trips before CNI exists) |
| Downloads | Curl with retries (5 attempts × URL, plus curl `--retry`) |
| Marker | `/var/lib/k8s-node-prepared` |

### 3.7 Node bootstrap — `bootstrap-cluster.sh`

Logs to `/var/log/kubeops-bootstrap.log`.

| Capability | Detail |
|------------|--------|
| Wait | Prepare marker + CRI-O socket / crictl |
| Primary | `kubeadm config images pull` → `kubeadm init` with `--upload-certs`, fixed token/cert-key, advertise IP, pod CIDR, CRI-O socket |
| Retries | Init/join up to **5** attempts with `kubeadm reset` between failures |
| Flexvolume | Remap controller-manager hostPath from `/usr/libexec/.../volume/exec` → `/var/lib/kubelet/volumeplugins` (FCOS-safe) |
| CNI | Apply Calico or Flannel into **`kubeops-cni`**; patch pod CIDR |
| DNS | Relocate CoreDNS + `kube-dns` Service into **`kubeops-dns`** |
| Publish | `PUT` join-info JSON to installer API (token, cert key, CA hash, endpoint) |
| Secondaries / workers | Poll join-info (or fall back to VIP + embedded token when API ready); `kubeadm join` |
| Marker | `/var/lib/k8s-bootstrapped` |

**Join-info payload fields:** `control_plane_endpoint`, `token`, `certificate_key`, `ca_cert_hash`, `k8s_version`, `published_at`. Stored on host as `installer/output/.join-info.json` (mode `0600`, gitignored).

### 3.8 Host artifact mirror — `mirror.py`

Prefetch directory: `installer/artifacts/`

| Artifact | Version / location |
|----------|-------------------|
| `kubeadm` / `kubelet` / `kubectl` | `{k8s_version}/` from `dl.k8s.io` |
| CNI plugins | `v1.6.0` |
| crictl | `v1.31.1` |
| Calico manifest | `calico-v3.29.1.yaml` |
| Flannel manifest | `kube-flannel-v0.26.1.yml` |

Served at `http://<serve-host>:8787/artifacts/...`. Nodes prefer this over the public internet.

### 3.9 Host scripts (optional / legacy)

| Script | Purpose |
|--------|---------|
| `scripts/00-host-cleanup.sh` | Strip host Kubernetes/containerd so the machine is hypervisor-only |
| `scripts/01-host-kvm-setup.sh` | Disk for libvirt images, KVM packages, pool, `k8snet`, install Butane |
| `scripts/02-create-vms.sh` | Example `virt-install` ISO path for legacy `cp1`/`w1`/`w2` Ignition HTTP |
| `scripts/03-bootstrap-cluster.sh` | **Legacy** SSH-driven kubeadm (superseded by zero-touch Ignition bootstrap) |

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
| Join-info API | Yes | PUT from primary; GET by secondaries |
| Ignition HTTP for ISO | Yes | `/ign/<hostname>.ign` |
| Zip download | Yes | GUI + `kubeops-ignition zip` |
| CRI-O watchdog mitigation | Yes | `WatchdogSec=0` |
| Flexvolume path fix | Yes | FCOS writable volumeplugins dir |
| Download retries | Yes | Multi-URL, multi-attempt |
| kubeadm init/join retries | Yes | Reset + retry |
| Zincati masked | Yes | Stable lab OS during runs |
| Optional core password | Yes | SHA-512 via crypt |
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
2. Installer listening on the `serve-base` host/port for the whole bootstrap window.  
3. Artifact mirror populated (`kubeops-ignition artifacts` or GUI generate).  
4. HAProxy (or other LB) on `control_plane_endpoint` (e.g. `192.168.200.5:6443`) forwarding to all CP nodes.  
5. FCOS live ISO + optional rootfs HTTP for `coreos.live.rootfs_url`.

---

## 6. Quick start

### 6.1 Installer

```bash
cd /root/kubeops-engine/installer
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# GUI + API (preferred for zero-touch — leave running)
python -m kubeops_installer
# → http://0.0.0.0:8787/
```

### 6.2 CLI generate (3-CP HA example)

```bash
source /root/kubeops-engine/installer/.venv/bin/activate

kubeops-ignition generate \
  --ssh-key-file /root/kubeops-engine/ssh/id_ed25519.pub \
  --node cp1.kubeops.com:control-plane:192.168.200.10 \
  --node cp2.kubeops.com:control-plane:192.168.200.11 \
  --node cp3.kubeops.com:control-plane:192.168.200.12 \
  --cni calico \
  --control-plane-endpoint 192.168.200.5:6443 \
  --serve-base http://192.168.200.1:8787 \
  --out ./output/my-ha

kubeops-ignition serve --dir ./output/my-ha --port 8787 --bind 0.0.0.0
```

### 6.3 Prefetch artifacts only

```bash
kubeops-ignition artifacts --k8s-version v1.31.4
```

### 6.4 ISO kernel arguments (from `install-hints.txt`)

```text
ignition.platform.id=metal
coreos.inst.install_dev=/dev/vda
coreos.inst.ignition_url=http://192.168.200.1:8787/ign/cp1.kubeops.com.ign
```

(Plus console / `coreos.live.rootfs_url` as required by your live ISO setup.)

### 6.5 Access the cluster

```bash
export KUBECONFIG=/root/kubeops-engine/kube/config   # copy from primary if needed
kubectl get nodes -o wide
kubectl get pods -A

ssh -i /root/kubeops-engine/ssh/id_ed25519 core@192.168.200.10
# logs: sudo journalctl -u prepare-k8s-node -u kubeops-bootstrap -f
#        sudo tail -f /var/log/kubeops-prepare.log /var/log/kubeops-bootstrap.log
```

---

## 7. GUI field reference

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

## 8. Environment variables

| Variable | Where | Purpose |
|----------|--------|---------|
| `KUBEOPS_PORT` | Host installer | Force listen port |
| `KUBEOPS_K8S_VERSION` | Host installer start | Default version for artifact warm-up |
| `KUBEOPS_SERVE_DIR` | CLI `serve` | Directory of `.ign` files |
| `KUBEOPS_*` in `/etc/kubeops/cluster.env` | Guests | Full bootstrap contract (role, endpoint, token, artifact base, …) |

Guest `cluster.env` keys include:  
`KUBEOPS_AUTO_BOOTSTRAP`, `KUBEOPS_ROLE`, `KUBEOPS_BOOTSTRAP`, `KUBEOPS_HOSTNAME`, `KUBEOPS_ADVERTISE_IP`, `KUBEOPS_CONTROL_PLANE_ENDPOINT`, `KUBEOPS_POD_CIDR`, `KUBEOPS_CNI`, `KUBEOPS_K8S_VERSION`, `KUBEOPS_JOIN_INFO_URL`, `KUBEOPS_BOOTSTRAP_TOKEN`, `KUBEOPS_CERTIFICATE_KEY`, `KUBEOPS_CRI_SOCKET`, `KUBEOPS_ARTIFACT_BASE`.

---

## 9. Version matrix (bundled defaults)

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
| Installer package | 0.1.0 |
| FastAPI app | 0.3.0 |

---

## 10. Operational markers & verification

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
kubectl get pods -A
curl -s http://192.168.200.1:8787/api/health | jq
```

---

## 11. Host notes & known lab constraints

- **Hypervisor-only host:** `00-host-cleanup.sh` removes host kubelet/containerd so Kubernetes runs only in guests.  
- **AppArmor / Ignition:** For fw_cfg Ignition injection, QEMU may need `security_driver = "none"` in `/etc/libvirt/qemu.conf`. The ISO path uses HTTP Ignition URLs instead.  
- **HAProxy VIP:** Multi-CP auto-bootstrap expects the control-plane endpoint reachable **before/during** secondary joins (secondaries join the VIP).  
- **Installer must stay up** until all nodes have joined (join-info + `/artifacts`).  
- **Flexvolume:** kube-controller-manager path remapped for FCOS immutability.  
- **conntrack-tools:** Layered via rpm-ostree for kube-proxy/kubeadm.  
- **Secrets:** Do not commit `installer/output/`, `.join-info.json`, `kube/config`, or private SSH keys (see `.gitignore`).

---

## 12. Security & secrets handling

| Item | Handling |
|------|----------|
| Bootstrap token / certificate key | Generated per `generate`; written into Ignition `cluster.env` and `cluster.json` |
| Join-info file | Host `0600`; deleted on new GUI generate when auto-bootstrap |
| SSH private keys | Expected under `ssh/`; gitignored |
| Admin kubeconfig | `kube/config` gitignored |
| Artifact mirror | Local lab convenience; bind appropriately on shared networks |

Treat generate output and join-info as **cluster secrets** for the lifetime of the lab.

---

## 13. Requirements

| Layer | Requirement |
|-------|-------------|
| Host OS | Ubuntu (scripts use `apt`); KVM/libvirt capable |
| Host packages | qemu-kvm, libvirt, virtinst, curl, jq, python3 ≥ 3.10, butane |
| Guests | Fedora CoreOS (live ISO install) |
| Network | L3 reachability from VMs to installer host and VIP |
| Optional | HAProxy (or similar) for multi-CP endpoint |

---

## 14. License / project status

Lab / engineering product for automated FCOS + kubeadm clusters. Package version `0.1.0`. Contributions and layout evolve with the Ignition zero-touch path as the primary supported workflow; legacy `scripts/03-bootstrap-cluster.sh` and static `butane/`/`ignition/` remain for reference and older flows.
`)
