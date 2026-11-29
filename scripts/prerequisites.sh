#!/bin/bash
# KubeOps Engine — multi-OS host prerequisites (Ubuntu/Debian + Fedora/RHEL family).
# Installs KVM/libvirt tools, Go, clones platform repo, defines k8snet, runs installer.
#
# Usage:
#   sudo ./scripts/prerequisites.sh
#   sudo KUBEOPS_LIBVIRT_DISK=sdb ./scripts/prerequisites.sh   # optional extra disk for VM images (Debian path)
#   sudo SKIP_INSTALLER=1 ./scripts/prerequisites.sh
#
set -euo pipefail

GO_VERSION="${GO_VERSION:-1.22.12}"
ENGINE_DIR="${KUBEOPS_ENGINE_ROOT:-/root/kubeops-engine}"
PLATFORM_DIR="${KUBEOPS_PLATFORM_ROOT:-/root/kubeops-platform}"
ENGINE_REPO="${KUBEOPS_ENGINE_REPO:-https://github.com/Deepak-Das01/kubeops-engine.git}"
PLATFORM_REPO="${KUBEOPS_PLATFORM_REPO:-https://github.com/Deepak-Das01/kubeops-platform.git}"
LIBVIRT_DISK="${KUBEOPS_LIBVIRT_DISK:-}" # empty = skip destructive disk prep (safe default on unknown hosts)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_FROM_ENGINE="$(cd "$SCRIPT_DIR/.." && pwd)"

log() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

require_root() {
  if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
    die "run as root: sudo $0"
  fi
}

detect_os_family() {
  if [[ -f /etc/os-release ]]; then
    # shellcheck disable=SC1091
    source /etc/os-release
    case "${ID:-}" in
      ubuntu | debian | linuxmint | pop)
        echo debian
        return
        ;;
      fedora | rhel | centos | rocky | alma | almalinux | ol | amzn)
        echo fedora
        return
        ;;
    esac
    if [[ "${ID_LIKE:-}" == *debian* ]]; then
      echo debian
      return
    fi
    if [[ "${ID_LIKE:-}" == *rhel* ]] || [[ "${ID_LIKE:-}" == *fedora* ]] || [[ "${ID_LIKE:-}" == *centos* ]]; then
      echo fedora
      return
    fi
  fi
  die "unsupported OS (need Ubuntu/Debian or Fedora/RHEL family)"
}

install_packages_debian() {
  export DEBIAN_FRONTEND=noninteractive
  log "apt: installing base packages"
  apt-get update -qq
  apt-get install -y \
    git python3 python3-venv python3-pip \
    qemu-kvm libvirt-daemon-system libvirt-clients bridge-utils virtinst \
    qemu-utils curl jq haproxy cpu-checker \
    genisoimage cloud-image-utils parted xfsprogs iptables
}

install_packages_fedora() {
  log "dnf/yum: installing base packages"
  if command -v dnf >/dev/null 2>&1; then
    PKG=dnf
  elif command -v yum >/dev/null 2>&1; then
    PKG=yum
  else
    die "dnf or yum required"
  fi
  # RHEL/Rocky/Alma 9: no bridge-utils (use iproute bridge); genisoimage often absent (xorriso/mkisofs).
  # Do not append || true on the required set — a missing name must fail loudly.
  $PKG install -y \
    git python3 python3-pip \
    qemu-kvm qemu-img \
    libvirt libvirt-client libvirt-daemon libvirt-daemon-kvm \
    libvirt-daemon-config-network libvirt-daemon-driver-qemu \
    virt-install \
    curl jq haproxy parted xfsprogs iproute
  # kubeops-installer requires Python >= 3.10; RHEL 9 default is 3.9
  if $PKG install -y python3.12 2>/dev/null; then
    $PKG install -y python3.12-pip 2>/dev/null || true
  elif $PKG install -y python3.11 2>/dev/null; then
    $PKG install -y python3.11-pip 2>/dev/null || true
  else
    warn "python3.12/3.11 not found in repos — installer venv needs Python >= 3.10"
  fi
  # Optional / name-varies by distro release
  $PKG install -y edk2-ovmf 2>/dev/null || warn "edk2-ovmf not installed (UEFI firmware)"
  $PKG install -y genisoimage 2>/dev/null \
    || $PKG install -y mkisofs 2>/dev/null \
    || $PKG install -y xorriso 2>/dev/null \
    || warn "ISO tools (genisoimage/mkisofs/xorriso) not installed"
}

maybe_prepare_libvirt_disk() {
  [[ -n "$LIBVIRT_DISK" ]] || return 0
  local dev="/dev/${LIBVIRT_DISK}"
  [[ -b "$dev" ]] || die "block device missing: $dev (set KUBEOPS_LIBVIRT_DISK= or leave empty)"
  if mountpoint -q /var/lib/libvirt/images; then
    log "libvirt images mount already present — skipping disk prep"
    return 0
  fi
  log "preparing $dev for /var/lib/libvirt/images (destructive)"
  wipefs -a "$dev" || true
  parted -s "$dev" mklabel gpt mkpart primary xfs 1MiB 100%
  udevadm settle
  sleep 1
  mkfs.xfs -f -L libvirtimg "${dev}1"
  mkdir -p /var/lib/libvirt/images
  local uuid
  uuid="$(blkid -s UUID -o value "${dev}1")"
  sed -i '\|/var/lib/libvirt/images|d' /etc/fstab
  echo "UUID=${uuid} /var/lib/libvirt/images xfs defaults,nofail 0 2" >> /etc/fstab
  mount /var/lib/libvirt/images
}

setup_libvirt() {
  log "enabling libvirt daemon"
  if [[ -f /usr/lib/systemd/system/libvirtd.service ]] \
    || [[ -f /lib/systemd/system/libvirtd.service ]]; then
    systemctl enable --now libvirtd
  elif [[ -f /usr/lib/systemd/system/virtqemud.service ]] \
    || [[ -f /lib/systemd/system/virtqemud.service ]]; then
    # Modular libvirt (some RHEL 9+ installs)
    systemctl enable --now virtqemud.socket virtqemud.service 2>/dev/null || true
    systemctl enable --now virtnetworkd.socket virtnetworkd.service 2>/dev/null || true
    systemctl enable --now virtstoraged.socket virtstoraged.service 2>/dev/null || true
    systemctl enable --now virtnodedevd.socket virtnodedevd.service 2>/dev/null || true
  else
    die "libvirtd.service not found — install libvirt packages failed or repos incomplete"
  fi

  command -v virsh >/dev/null 2>&1 || die "virsh missing after libvirt install"

  mkdir -p /var/lib/libvirt/images
  virsh pool-define-as default dir --target /var/lib/libvirt/images 2>/dev/null || true
  virsh pool-build default 2>/dev/null || true
  virsh pool-start default 2>/dev/null || true
  virsh pool-autostart default 2>/dev/null || true
}

setup_k8snet() {
  local engine_root="$1"
  log "defining libvirt network k8snet"
  virsh net-define "${engine_root}/k8snet.xml" 2>/dev/null || true
  virsh net-start k8snet 2>/dev/null || true
  virsh net-autostart k8snet 2>/dev/null || true
}

install_butane() {
  if command -v butane >/dev/null 2>&1; then
    return 0
  fi
  log "installing butane binary"
  curl -fsSL -o /usr/local/bin/butane \
    https://github.com/coreos/butane/releases/download/v0.23.0/butane-x86_64-unknown-linux-gnu
  chmod +x /usr/local/bin/butane
}

install_go() {
  if command -v go >/dev/null 2>&1; then
    log "go already installed: $(go version)"
    return 0
  fi
  local arch tarball
  arch="$(uname -m)"
  case "$arch" in
    x86_64) arch=amd64 ;;
    aarch64) arch=arm64 ;;
    *) die "unsupported arch for go tarball: $arch" ;;
  esac
  tarball="go${GO_VERSION}.linux-${arch}.tar.gz"
  log "installing Go ${GO_VERSION} to /usr/local/go"
  curl -fsSL "https://go.dev/dl/${tarball}" | tar -C /usr/local -xzf -
  cat >/etc/profile.d/kubeops-go.sh <<'EOF'
export PATH=/usr/local/go/bin:$PATH
EOF
  chmod 644 /etc/profile.d/kubeops-go.sh
  export PATH="/usr/local/go/bin:$PATH"
}

clone_platform() {
  if [[ -d "$PLATFORM_DIR/.git" ]]; then
    log "kubeops-platform already present at $PLATFORM_DIR"
    return 0
  fi
  log "cloning kubeops-platform → $PLATFORM_DIR"
  git clone "$PLATFORM_REPO" "$PLATFORM_DIR"
}

ensure_engine_tree() {
  if [[ -d "$RUN_FROM_ENGINE/.git" ]] && [[ -f "$RUN_FROM_ENGINE/install-installer.sh" ]]; then
    ENGINE_DIR="$RUN_FROM_ENGINE"
    log "using existing kubeops-engine at $ENGINE_DIR"
  elif [[ -d "$ENGINE_DIR/.git" ]]; then
    log "kubeops-engine already present at $ENGINE_DIR"
  else
    log "cloning kubeops-engine → $ENGINE_DIR"
    git clone "$ENGINE_REPO" "$ENGINE_DIR"
  fi
  # Keep bootstrap scripts current on re-runs (skip with KUBEOPS_ENGINE_PULL=0)
  if [[ "${KUBEOPS_ENGINE_PULL:-1}" == "1" ]] && [[ -d "$ENGINE_DIR/.git" ]]; then
    log "git pull --ff-only in $ENGINE_DIR"
    git -C "$ENGINE_DIR" pull --ff-only || warn "git pull failed — continuing with existing tree"
  fi
}

run_installer_bootstrap() {
  if [[ "${SKIP_INSTALLER:-0}" == "1" ]]; then
    warn "SKIP_INSTALLER=1 — not running install-installer.sh"
    return 0
  fi
  log "running install-installer.sh"
  bash "${ENGINE_DIR}/install-installer.sh"
}

print_summary() {
  log "done — verify:"
  echo "  kubeops-install version"
  echo "  kubeops-install status"
  echo "  virsh net-list --all"
  echo "  GUI: http://$(hostname -I 2>/dev/null | awk '{print $1}'):8787/"
  if [[ -f /etc/kubeops/installer.env ]]; then
    echo "  token: /etc/kubeops/installer.env"
  fi
  if [[ -d "$ENGINE_DIR/.git" ]]; then
    echo "  engine: $(git -C "$ENGINE_DIR" log -1 --oneline 2>/dev/null || true)"
  fi
}

main() {
  require_root
  local family
  family="$(detect_os_family)"
  log "detected OS family: $family"

  case "$family" in
    debian)
      install_packages_debian
      # Full disk prep only when explicitly requested (01-host-kvm-setup default was sdb)
      if [[ -z "$LIBVIRT_DISK" ]]; then
        warn "KUBEOPS_LIBVIRT_DISK unset — skipping extra disk format (safe). Set KUBEOPS_LIBVIRT_DISK=sdb to mirror 01-host-kvm-setup.sh"
      else
        maybe_prepare_libvirt_disk
      fi
      ;;
    fedora)
      install_packages_fedora
      if [[ -n "$LIBVIRT_DISK" ]]; then
        maybe_prepare_libvirt_disk
      fi
      ;;
  esac

  setup_libvirt
  install_butane
  install_go

  clone_platform
  ensure_engine_tree

  setup_k8snet "$ENGINE_DIR"

  if [[ "${SKIP_HAPROXY_VIP:-0}" != "1" ]]; then
    log "configuring HAProxy API VIP (skip with SKIP_HAPROXY_VIP=1)"
    bash "${ENGINE_DIR}/scripts/04-setup-haproxy-vip.sh" || warn "04-setup-haproxy-vip.sh failed"
  fi
  if [[ "${SKIP_COREOS_INSTALLER:-0}" != "1" ]]; then
    log "ensuring coreos-installer (skip with SKIP_COREOS_INSTALLER=1)"
    bash "${ENGINE_DIR}/scripts/06-install-coreos-installer.sh" || warn "06-install-coreos-installer.sh failed"
  fi
  if [[ "${SKIP_FCOS_ISO:-0}" != "1" ]]; then
    log "ensuring FCOS live ISO (skip with SKIP_FCOS_ISO=1)"
    bash "${ENGINE_DIR}/scripts/07-fetch-fcos-iso.sh" || warn "07-fetch-fcos-iso.sh failed"
  fi

  run_installer_bootstrap
  print_summary
}

main "$@"