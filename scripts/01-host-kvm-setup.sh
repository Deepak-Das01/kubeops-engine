#!/bin/bash
# Phase 1-3: disk, KVM packages, storage pool, k8snet
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

if ! mountpoint -q /var/lib/libvirt/images || ! findmnt -n -o SOURCE /var/lib/libvirt/images | grep -q sdb; then
  wipefs -a /dev/sdb || true
  parted -s /dev/sdb mklabel gpt mkpart primary xfs 1MiB 100%
  udevadm settle
  sleep 1
  mkfs.xfs -f -L libvirtimg /dev/sdb1
  mkdir -p /var/lib/libvirt/images
  UUID=$(blkid -s UUID -o value /dev/sdb1)
  sed -i '/\/var\/lib\/libvirt\/images/d' /etc/fstab
  echo "UUID=${UUID} /var/lib/libvirt/images xfs defaults,nofail 0 2" >> /etc/fstab
  mount /var/lib/libvirt/images
fi

apt-get update -qq
apt-get install -y qemu-kvm libvirt-daemon-system libvirt-clients bridge-utils virtinst \
  genisoimage cloud-image-utils curl jq parted xfsprogs iptables cpu-checker qemu-utils

systemctl enable --now libvirtd

virsh pool-define-as default dir --target /var/lib/libvirt/images 2>/dev/null || true
virsh pool-build default 2>/dev/null || true
virsh pool-start default 2>/dev/null || true
virsh pool-autostart default

BASE="$(cd "$(dirname "$0")/.." && pwd)"
virsh net-define "$BASE/k8snet.xml" 2>/dev/null || true
virsh net-start k8snet 2>/dev/null || true
virsh net-autostart k8snet

if ! command -v butane >/dev/null; then
  curl -fsSL -o /usr/local/bin/butane \
    https://github.com/coreos/butane/releases/download/v0.23.0/butane-x86_64-unknown-linux-gnu
  chmod +x /usr/local/bin/butane
fi

echo "kvm setup complete"
df -h /var/lib/libvirt/images
virsh net-list --all
