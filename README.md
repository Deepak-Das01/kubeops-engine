# KubeOps Engine

Automated lightweight Kubernetes lab: **KVM host + Fedora CoreOS (live ISO) + CRI-O + kubeadm**.

Zero-touch path: after Ignition is applied, each node installs CRI-O/kubeadm, the first control-plane runs `kubeadm init` + CNI, and other masters/workers join automatically via the host join-info API.

| Node | IP | Role |
|------|-----|------|
| cp1 | 192.168.200.10 | control-plane (primary) |
| cp2 | 192.168.200.11 | control-plane |
| cp3 | 192.168.200.12 | control-plane |

- Network: libvirt NAT `k8snet` (`192.168.200.0/24`)
- API LB: HAProxy VIP `192.168.200.5:6443` (host)
- CRI: **CRI-O** · CNI: **Calico** (default) / Flannel · Kubernetes: v1.31.x

## Ignition GUI + CLI

```bash
cd /root/kubeops-engine/installer
source .venv/bin/activate

# GUI (keep this running — serves .ign AND /api/cluster/join-info)
python -m kubeops_installer
```

### CLI (HA auto-bootstrap example)

```bash
kubeops-ignition generate \
  --ssh-key-file /root/kubeops-engine/ssh/id_ed25519.pub \
  --node cp1:control-plane:192.168.200.10 \
  --node cp2:control-plane:192.168.200.11 \
  --node cp3:control-plane:192.168.200.12 \
  --cni calico \
  --control-plane-endpoint 192.168.200.5:6443 \
  --serve-base http://192.168.200.1:8787 \
  --out ./output/auto-ha

kubeops-ignition serve --dir ./output/auto-ha --port 8787 --bind 0.0.0.0
# coreos.inst.ignition_url=http://192.168.200.1:8787/ign/cp1.ign
```

| GUI field | CLI flag |
|-----------|----------|
| SSH public keys | `--ssh-key-file` / `--ssh-key` |
| Node IP + role | `--node hostname:role:ip` |
| Control-plane endpoint | `--control-plane-endpoint host:port` |
| Auto-bootstrap | `--auto-bootstrap` / `--no-auto-bootstrap` |
| CNI / Pod CIDR | `--cni` / `--pod-cidr` |

On first boot each node runs `prepare-k8s-node.service` then `kubeops-bootstrap.service` (init or join). Keep the installer API up so secondaries can `GET /api/cluster/join-info`.

## Layout

```text
/root/kubeops-engine/
  installer/       # Ignition GUI + kubeops-ignition CLI
  butane/          # legacy Butane sources
  ignition/        # legacy compiled .ign
  bin/             # prepare-k8s-node.sh (CRI-O + kubeadm)
  scripts/         # host cleanup, KVM setup, VM create, bootstrap
  ssh/             # SSH key for core@nodes
  kube/config      # admin kubeconfig (after bootstrap)
```

## Scripts

```bash
./scripts/00-host-cleanup.sh
./scripts/01-host-kvm-setup.sh
./scripts/02-create-vms.sh          # ISO install 3 VMs
./scripts/03-bootstrap-cluster.sh   # kubeadm + CNI
```

## Access

```bash
export KUBECONFIG=/root/kubeops-engine/kube/config
kubectl get nodes -o wide

ssh -i /root/kubeops-engine/ssh/id_ed25519 core@192.168.200.10
```

## Verify

```bash
virsh list --all
kubectl get nodes -o wide
kubectl get pods -A
```

## Host notes

- QEMU AppArmor disabled for Ignition (`security_driver = "none"` in `/etc/libvirt/qemu.conf`) when using fw_cfg; ISO path uses `coreos.inst.ignition_url`.
- FCOS controller-manager flexvolume hostPath remapped to `/var/lib/kubelet/volumeplugins`.
- `conntrack-tools` layered on FCOS via `rpm-ostree` for kube-proxy/kubeadm.
