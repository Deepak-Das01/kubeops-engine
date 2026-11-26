#!/bin/bash
# Create 3 FCOS VMs by installing from the live ISO (coreos.inst.*)
set -euo pipefail
BASE="$(cd "$(dirname "$0")/.." && pwd)"
IMAGES=/var/lib/libvirt/images
ISO="$IMAGES/fedora-coreos-live.iso"
ROOTFS_URL=$(cat "$BASE/rootfs.url")
HTTP_PORT=8000
HTTP_IP=192.168.200.1

if [ ! -e "$ISO" ]; then
  echo "missing $ISO" >&2
  exit 1
fi

mkdir -p "$IMAGES/ignition-http"
cp -f "$BASE"/ignition/*.ign "$IMAGES/ignition-http/"
chmod 644 "$IMAGES/ignition-http"/*.ign

if [ -f /tmp/fcos-ign-http.pid ]; then
  kill "$(cat /tmp/fcos-ign-http.pid)" 2>/dev/null || true
  rm -f /tmp/fcos-ign-http.pid
fi
( cd "$IMAGES/ignition-http" && python3 -m http.server "$HTTP_PORT" --bind "$HTTP_IP" ) >/tmp/fcos-ign-http.log 2>&1 &
echo $! > /tmp/fcos-ign-http.pid
sleep 1
curl -fsS "http://${HTTP_IP}:${HTTP_PORT}/cp1.ign" >/dev/null
echo "Ignition HTTP ready at http://${HTTP_IP}:${HTTP_PORT}/"

declare -A MACS=(
  [cp1]=52:54:00:c1:00:01
  [w1]=52:54:00:c1:00:02
  [w2]=52:54:00:c1:00:03
)

for name in cp1 w1 w2; do
  if virsh dominfo "$name" >/dev/null 2>&1; then
    virsh destroy "$name" 2>/dev/null || true
    virsh undefine "$name" --nvram 2>/dev/null || true
    virsh undefine "$name" 2>/dev/null || true
  fi
  rm -f "$IMAGES/${name}.qcow2"
  qemu-img create -f qcow2 "$IMAGES/${name}.qcow2" 20G

  IGN_URL="http://${HTTP_IP}:${HTTP_PORT}/${name}.ign"
  EXTRA="console=ttyS0,115200n8 ignition.platform.id=metal"
  EXTRA+=" coreos.live.rootfs_url=${ROOTFS_URL}"
  EXTRA+=" coreos.inst.install_dev=/dev/vda"
  EXTRA+=" coreos.inst.ignition_url=${IGN_URL}"

  virt-install \
    --name "$name" \
    --memory 4096 \
    --vcpus 4 \
    --cpu host-passthrough \
    --disk "path=$IMAGES/${name}.qcow2,format=qcow2,bus=virtio" \
    --network "network=k8snet,mac=${MACS[$name]},model=virtio" \
    --graphics none \
    --console pty,target_type=serial \
    --noautoconsole \
    --os-variant fedora41 \
    --location "${ISO},kernel=images/pxeboot/vmlinuz,initrd=images/pxeboot/initrd.img" \
    --extra-args "$EXTRA"

  echo "started ISO install for $name"
done

virsh list --all
echo "VMs created (ISO install in progress; wait for first reboot + SSH)"

# coreos-installer leaves domains shut off; boot installed disks
sleep 5
for name in cp1 w1 w2; do
  for i in $(seq 1 60); do
    state=$(virsh domstate "$name" 2>/dev/null || true)
    if [ "$state" = "shut off" ]; then
      virsh start "$name"
      echo "started $name from disk"
      break
    fi
    if [ "$state" = "running" ] && [ "$i" -gt 30 ]; then
      # still in installer? leave it
      break
    fi
    sleep 10
  done
done
virsh list --all
