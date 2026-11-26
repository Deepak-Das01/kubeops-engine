#!/bin/bash
# Phase 0: remove host-level Kubernetes so this machine is only the KVM hypervisor.
set -euo pipefail
systemctl disable --now kubelet containerd docker crio 2>/dev/null || true
command -v kubeadm >/dev/null && kubeadm reset -f || true
export DEBIAN_FRONTEND=noninteractive
apt-mark unhold kubeadm kubelet kubectl kubernetes-cni containerd 2>/dev/null || true
apt-get remove -y --purge kubeadm kubelet kubectl kubernetes-cni containerd containerd.io 2>/dev/null || true
rm -f /etc/apt/sources.list.d/*kubernetes* /etc/apt/sources.list.d/*k8s* 2>/dev/null || true
rm -rf /var/lib/containerd /var/lib/kubelet /var/lib/etcd /etc/kubernetes /etc/cni /opt/cni /run/flannel /var/lib/cni /etc/containerd
rm -rf /root/dashboard-ocp /root/go
apt-get autoremove -y
apt-get clean
journalctl --vacuum-size=50M || true
df -h /
echo "host cleanup complete"
