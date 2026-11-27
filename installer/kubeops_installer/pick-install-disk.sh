#!/usr/bin/bash
# KubeOps Engine — pre-install disk picker for coreos-installer iso customize.
# Selects the largest non-removable disk (>= MIN_BYTES) and writes
# /etc/coreos/installer.d/00-kubeops-dest.yaml so install can proceed without
# a baked-in --dest-device (works across KVM / VMware / Proxmox disk names).
set -euo pipefail

MIN_BYTES="${KUBEOPS_ISO_MIN_BYTES:-21474836480}" # 20 GiB
OUT_DIR=/etc/coreos/installer.d
OUT_FILE="${OUT_DIR}/00-kubeops-dest.yaml"

mkdir -p "${OUT_DIR}"

log() { echo "kubeops-pick-disk: $*" >&2; }

# Devices already mounted from the live environment (avoid wiping boot media if
# someone attached the ISO as a disk). Collect parent disk names.
is_live_medium() {
  local name="$1"
  local src
  while read -r src; do
    [[ -z "${src}" || "${src}" == "none" ]] && continue
    # /dev/sr0, /dev/loop0, /dev/sda1 → parent disk
    local base
    base="$(basename "${src}")"
    base="${base%%[0-9]*}"
    base="${base%p}" # nvme0n1p1 → nvme0n1 (rough)
    if [[ "${base}" == "${name}" || "${src}" == "/dev/${name}" ]]; then
      return 0
    fi
    # nvme-style: name is nvme0n1, partition nvme0n1p1
    if [[ "${src}" == /dev/${name}p* ]]; then
      return 0
    fi
  done < <(findmnt -n -o SOURCE -t iso9660 2>/dev/null || true; findmnt -n -o SOURCE / 2>/dev/null || true)
  return 1
}

best=""
best_size=0

while read -r name type size rm ro; do
  [[ "${type}" == "disk" ]] || continue
  [[ "${rm}" == "0" ]] || continue
  [[ "${ro}" == "0" ]] || continue
  case "${name}" in
    loop*|ram*|fd*|sr*|md*|dm-*) continue ;;
  esac
  # Skip obviously tiny devices
  if [[ "${size}" -lt "${MIN_BYTES}" ]]; then
    continue
  fi
  if is_live_medium "${name}"; then
    log "skip live/boot medium ${name}"
    continue
  fi
  if [[ "${size}" -gt "${best_size}" ]]; then
    best="${name}"
    best_size="${size}"
  fi
done < <(lsblk -dn -b -o NAME,TYPE,SIZE,RM,RO 2>/dev/null)

if [[ -z "${best}" ]]; then
  log "ERROR: no suitable disk found (need non-removable disk >= ${MIN_BYTES} bytes)"
  lsblk -o NAME,TYPE,SIZE,RM,RO,MODEL,TRAN >&2 || true
  exit 1
fi

dest="/dev/${best}"
# Prefer stable by-path/by-id if present (optional nicety; keep /dev/NAME as fallback)
if [[ -e "/dev/disk/by-path" ]]; then
  for link in /dev/disk/by-path/*; do
    [[ -e "${link}" ]] || continue
    if [[ "$(readlink -f "${link}")" == "$(readlink -f "${dest}")" ]]; then
      # keep simple /dev/NAME — by-path can be long; dest-device accepts either
      break
    fi
  done
fi

log "selected ${dest} size=${best_size}"
printf 'dest-device: %s\n' "${dest}" >"${OUT_FILE}"
chmod 0644 "${OUT_FILE}"
log "wrote ${OUT_FILE}"
