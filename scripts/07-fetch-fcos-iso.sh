#!/bin/bash
# Download Fedora CoreOS live ISO into the libvirt images dir and symlink
# fedora-coreos-live.iso (used by ISO Creation / KVM Deployer).
set -euo pipefail

IMAGES="${KUBEOPS_LIBVIRT_IMAGES:-/var/lib/libvirt/images}"
STREAM="${KUBEOPS_FCOS_STREAM:-stable}"
ARCH="${KUBEOPS_FCOS_ARCH:-x86_64}"
LINK_NAME="${IMAGES}/fedora-coreos-live.iso"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "run as root: sudo $0" >&2
  exit 1
fi

mkdir -p "$IMAGES"

if [[ -L "$LINK_NAME" || -f "$LINK_NAME" ]]; then
  echo "already present: $LINK_NAME -> $(readlink -f "$LINK_NAME" 2>/dev/null || echo file)"
  ls -lh "$LINK_NAME"
  exit 0
fi

if ! command -v coreos-installer >/dev/null 2>&1; then
  ROOT="$(cd "$(dirname "$0")/.." && pwd)"
  bash "${ROOT}/scripts/06-install-coreos-installer.sh"
fi

echo "==> downloading FCOS ${STREAM} live ISO (${ARCH}) into ${IMAGES}"
# metal + iso = live install ISO suitable for coreos-installer iso customize
coreos-installer download \
  -s "$STREAM" \
  -a "$ARCH" \
  -p metal \
  -f iso \
  -C "$IMAGES" \
  --decompress

shopt -s nullglob
isos=("$IMAGES"/fedora-coreos-*-live-iso-"${ARCH}".iso "$IMAGES"/fedora-coreos-*-live*."${ARCH}".iso)
if [[ ${#isos[@]} -eq 0 ]]; then
  isos=("$IMAGES"/fedora-coreos-*.iso)
fi
if [[ ${#isos[@]} -eq 0 ]]; then
  echo "error: download finished but no fedora-coreos*.iso found under ${IMAGES}" >&2
  ls -la "$IMAGES" >&2 || true
  exit 1
fi

# Prefer the newest matching ISO
newest="$(ls -t "${isos[@]}" | head -1)"
ln -sfn "$(basename "$newest")" "$LINK_NAME"
echo "linked ${LINK_NAME} -> $(basename "$newest")"
ls -lh "$LINK_NAME"
