#!/bin/bash
# Install CRI-O + kubeadm stack on Fedora CoreOS (KubeOps Engine)
set -euo pipefail
MARKER=/var/lib/k8s-node-prepared
LOG=/var/log/kubeops-prepare.log
mkdir -p "$(dirname "$LOG")"
exec >>"$LOG" 2>&1
echo "=== prepare $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="

# CRI-O ships 100-crio-bridge.conflist → bridge "cni0" on 10.85.0.0/16.
# Flannel/Calico also use bridge name cni0 for the pod CIDR. If anything
# (e.g. CoreDNS) attaches via the CRI-O bridge first, Flannel fails with:
#   failed to set bridge addr: "cni0" already has an IP address different from …
ensure_crio_no_default_cni0_unit() {
  mkdir -p /etc/systemd/system/crio.service.d
  cat > /etc/systemd/system/crio.service.d/20-no-default-cni0.conf <<'EOF'
[Service]
# Drop CRI-O's default CNI bridge before every start (package may reinstall it).
ExecStartPre=-/bin/rm -f /etc/cni/net.d/100-crio-bridge.conflist /etc/cni/net.d/11-crio-ipv4-bridge.conflist /etc/cni/net.d/87-podman-bridge.conflist
EOF
}

clear_crio_default_cni0() {
  ensure_crio_no_default_cni0_unit
  rm -f /etc/cni/net.d/100-crio-bridge.conflist \
        /etc/cni/net.d/11-crio-ipv4-bridge.conflist \
        /etc/cni/net.d/87-podman-bridge.conflist 2>/dev/null || true
  # Only tear down cni0 when it still holds CRI-O's default range — never a
  # healthy Flannel (10.244) / Calico pod-CIDR bridge.
  if ip -4 addr show cni0 2>/dev/null | grep -qE 'inet 10\.85\.'; then
    echo "removing CRI-O default cni0 (10.85.0.0/16) so cluster CNI can own the bridge"
    ip link set cni0 down 2>/dev/null || true
    ip link delete cni0 2>/dev/null || true
    rm -rf /var/lib/cni/networks/crio
  fi
}

# Stale marker after reboot without layered cri-o — force a real re-prepare
if [ -f "$MARKER" ] && ! rpm -q cri-o >/dev/null 2>&1; then
  echo "stale prepare marker without cri-o package — clearing"
  rm -f "$MARKER"
fi

if [ -f "$MARKER" ] && systemctl is-active --quiet crio; then
  # Keep CRI-O watchdog disabled across boots
  mkdir -p /etc/systemd/system/crio.service.d
  cat > /etc/systemd/system/crio.service.d/10-nowatchdog.conf <<'EOF'
[Service]
WatchdogSec=0
EOF
  ensure_crio_no_default_cni0_unit
  clear_crio_default_cni0
  systemctl daemon-reload || true
  systemctl enable --now crio kubelet || true
  clear_crio_default_cni0
  exit 0
fi

export PATH=/usr/local/bin:/usr/local/sbin:$PATH

# Optional cluster.env (artifact mirror, version overrides)
if [ -f /etc/kubeops/cluster.env ]; then
  # shellcheck disable=SC1091
  set -a
  # shellcheck source=/dev/null
  . /etc/kubeops/cluster.env
  set +a
fi

kubeops_progress() {
  if [ -x /usr/local/bin/report-progress.sh ]; then
    /usr/local/bin/report-progress.sh "$@" || true
  fi
}

kubeops_progress preparing 15 "prepare-k8s-node started"

K8S_VER="${KUBEOPS_K8S_VERSION:-v1.31.4}"
if [ -f /etc/kubeops/k8s-version ]; then
  K8S_VER="$(tr -d ' \n' </etc/kubeops/k8s-version)"
fi
CNI_VER=v1.6.0
CRICTL_VER=v1.31.1
ARTIFACT_BASE="${KUBEOPS_ARTIFACT_BASE:-}"
API_TOKEN="${KUBEOPS_API_TOKEN:-}"
ARTIFACT_CHECKSUMS="${KUBEOPS_ARTIFACT_CHECKSUMS:-}"

mkdir -p /usr/local/bin /etc/crio/crio.conf.d /etc/cni/net.d /opt/cni/bin \
  /var/lib/kubelet /etc/kubernetes /var/lib/kubelet/volumeplugins /tmp

cd /tmp

# Proper curl header array (do NOT word-split via $(...) — Bearer value has spaces)
AUTH_CURL=()
if [ -n "$API_TOKEN" ]; then
  AUTH_CURL=(-H "Authorization: Bearer ${API_TOKEN}")
fi

expected_sha256() {
  local key="$1"
  # checksums JSON: {"path":"hex",...} compact.
  # Use '|' delimiter — keys include '/' (e.g. v1.31.4/kubeadm).
  # Escape regex metacharacters in the key for a literal match.
  local esc
  esc=$(printf '%s' "$key" | sed 's/[.\\*^$+?(){}|[]]/\\&/g')
  printf '%s' "$ARTIFACT_CHECKSUMS" | sed -n "s|.*\"${esc}\"[[:space:]]*:[[:space:]]*\"\\([a-fA-F0-9]\\{64\\}\\)\".*|\\1|p" | head -1
}

verify_sha256() {
  local file="$1" key="$2"
  local want have
  want=$(expected_sha256 "$key")
  if [ -z "$want" ]; then
    echo "WARNING: no pinned checksum for $key — refusing mirror binary without checksum"
    return 1
  fi
  have=$(sha256sum "$file" | awk '{print $1}')
  if [ "$have" != "$want" ]; then
    echo "ERROR: checksum mismatch for $key (want $want got $have)"
    return 1
  fi
  echo "checksum ok $key"
  return 0
}

curl_retry() {
  # usage: curl_retry DEST URL [URL2...]
  local dest="$1"; shift
  local url
  local attempt
  for url in "$@"; do
    [ -n "$url" ] || continue
    for attempt in 1 2 3 4 5; do
      echo "download $dest <- $url (try $attempt)"
      if curl -fL --connect-timeout 15 --max-time 600 \
        --retry 3 --retry-delay 2 --retry-all-errors \
        "${AUTH_CURL[@]}" \
        -o "${dest}.partial" "$url"; then
        mv -f "${dest}.partial" "$dest"
        return 0
      fi
      rm -f "${dest}.partial"
      sleep $((attempt * 3))
    done
  done
  return 1
}

fetch_bin() {
  local name="$1"
  local dest="/usr/local/bin/$name"
  if [ -x "$dest" ]; then
    return 0
  fi
  local urls=()
  if [ -n "$ARTIFACT_BASE" ]; then
    urls+=("${ARTIFACT_BASE%/}/${K8S_VER}/${name}")
  fi
  # Upstream HTTPS fallback (signed channel via TLS) when mirror fails checksum/auth
  urls+=("https://dl.k8s.io/release/${K8S_VER}/bin/linux/amd64/${name}")
  curl_retry "$dest" "${urls[@]}"
  if [ -n "$ARTIFACT_CHECKSUMS" ]; then
    if ! verify_sha256 "$dest" "${K8S_VER}/${name}"; then
      rm -f "$dest"
      # retry from official HTTPS only
      curl_retry "$dest" "https://dl.k8s.io/release/${K8S_VER}/bin/linux/amd64/${name}"
      verify_sha256 "$dest" "${K8S_VER}/${name}"
    fi
  fi
  chmod +x "$dest"
}

# Pin Fedora rpm-md repos to fixed baseurls (avoid metalink → bad geographic
# mirrors hanging rpm-ostree forever). Restrict dnf reposdir so stock
# /usr/share/dnf5 metalink repos are not consulted.
pin_fedora_repos() {
  local mirror="${1:?mirror base required}"
  mkdir -p /etc/dnf /etc/yum.repos.d
  cat > /etc/dnf/dnf.conf <<'EOF'
# Managed by KubeOps Engine - use only /etc/yum.repos.d (pinned mirrors).
[main]
reposdir=/etc/yum.repos.d
EOF
  # ${mirror} expands now; \$releasever/\$basearch stay for dnf.
  cat > /etc/yum.repos.d/kubeops-fedora.repo <<EOF
[fedora]
name=Fedora \$releasever - \$basearch
baseurl=${mirror}/releases/\$releasever/Everything/\$basearch/os/
enabled=1
metadata_expire=7d
repo_gpgcheck=0
type=rpm
gpgcheck=1
gpgkey=file:///usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-\$releasever-\$basearch
skip_if_unavailable=False

[updates]
name=Fedora \$releasever - \$basearch - Updates
baseurl=${mirror}/updates/\$releasever/Everything/\$basearch/
enabled=1
metadata_expire=6h
repo_gpgcheck=0
type=rpm
gpgcheck=1
gpgkey=file:///usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-\$releasever-\$basearch
skip_if_unavailable=False

[updates-archive]
name=Fedora \$releasever - \$basearch - Updates Archive
baseurl=https://fedoraproject-updates-archive.fedoraproject.org/fedora/\$releasever/\$basearch/
enabled=1
metadata_expire=6h
repo_gpgcheck=0
type=rpm
gpgcheck=1
gpgkey=file:///usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-\$releasever-\$basearch
skip_if_unavailable=True
cost=10000

[fedora-cisco-openh264]
name=Fedora \$releasever openh264 (disabled by kubeops)
enabled=0
EOF
  echo "pinned Fedora repos to ${mirror}"
}

# Measure actual metadata transfers on the guest. Reject redirects here:
# a redirector can choose a different backend for every package.
probe_fedora_mirror() {
  local base=$1 release=$2 arch=$3 dir=$4 tree root path result code speed size
  local slowest=9999999999
  for tree in "releases/$release/Everything/$arch/os" "updates/$release/Everything/$arch"; do
    root="$base/$tree"
    code=$(curl -fsS --connect-timeout 3 --max-time 7 -o "$dir/index" \
      -w '%{http_code}' "$root/repodata/repomd.xml") || return 1
    [[ $code == 200 ]] || return 1
    path=$(sed -nE 's@.*href="(repodata/[a-zA-Z0-9._-]+-primary\.xml\.[a-z0-9]+)".*@\1@p' "$dir/index" | head -n1) || return 1
    [[ -n $path ]] || return 1
    result=$(curl -fsS --connect-timeout 3 --max-time 10 --range 0-524287 \
      --max-filesize 524288 -o /dev/null -w '%{http_code} %{speed_download} %{size_download}' \
      "$root/$path") || return 1
    read -r code speed size <<< "$result"
    [[ $code == 206 && $size == 524288 ]] || return 1
    speed=${speed%.*}
    [[ $speed =~ ^[0-9]+$ ]] || return 1
    if (( speed < slowest )); then slowest=$speed; fi
  done
  printf '%s %s\n' "$slowest" "$base"
}

rank_fedora_mirrors() (
  local release arch tmp m i=0 seen=""
  release=$(. /etc/os-release; printf '%s' "$VERSION_ID")
  arch=$(uname -m)
  tmp=$(mktemp -d) || exit 1
  trap 'rm -rf -- "$tmp"' EXIT
  for m in "$@"; do
    [[ $m == https://* ]] || continue
    case " $seen " in *" $m "*) continue ;; esac
    seen="$seen $m"
    i=$((i+1))
    mkdir "$tmp/$i"
    probe_fedora_mirror "$m" "$release" "$arch" "$tmp/$i" >"$tmp/$i/score" &
  done
  wait
  sort -nr "$tmp"/*/score
)

# Do not cancel another client's transaction before the first install.
rpm_ostree_layer_crio() {
  local timeout_sec="${KUBEOPS_OSTREE_TIMEOUT_SEC:-600}"
  local KUBEOPS_FEDORA_MIRROR_BASE="${KUBEOPS_FEDORA_MIRROR_BASE:-}"
  local m speed seen="" attempt=0 rc
  local -a candidates=(
    "${KUBEOPS_FEDORA_MIRROR_BASE%/}"
    "https://mirror.twds.com.tw/fedora/fedora/linux"
    "https://mirror.fcix.net/fedora/linux"
    "https://mirror.math.princeton.edu/pub/fedora/linux"
    "https://mirrors.kernel.org/fedora"
  ) mirrors=()
  kubeops_progress preparing 25 "Testing Fedora release and updates mirrors"
  while read -r speed m; do
    echo "Fedora mirror $m: $speed bytes/s (slower repository)"
    mirrors+=("$m")
  done < <(rank_fedora_mirrors "${candidates[@]}")
  # Keep a fallback for networks that block range requests or direct mirrors.
  mirrors+=("${candidates[0]}" "https://download.fedoraproject.org/pub/fedora/linux" "${candidates[@]:1}")
  for m in "${mirrors[@]}"; do
    [[ -n $m ]] || continue
    case " $seen " in *" $m "*) continue ;; esac
    seen="$seen $m"
    attempt=$((attempt + 1))
    pin_fedora_repos "$m"
    kubeops_progress preparing 25 "Installing CRI-O from $m (attempt $attempt)"
    echo "rpm-ostree install via $m (attempt $attempt, timeout ${timeout_sec}s)"
    rc=0
    timeout -k 15s "$timeout_sec" rpm-ostree install -y cri-o cri-tools conntrack-tools || rc=$?
    if (( rc == 0 )); then
      echo "rpm-ostree install succeeded via $m"
      return 0
    fi
    echo "rpm-ostree install failed/timed out (rc=$rc) via $m"
    if (( rc == 124 || rc == 137 )); then
      if ! timeout -k 5s 20s rpm-ostree cancel; then
        echo "Cancellation failed, checking for our pending CRI-O transaction"
        if timeout 10s rpm-ostree status | grep -F 'Transaction: install -y cri-o cri-tools conntrack-tools'; then
          timeout -k 5s 90s systemctl restart rpm-ostreed.service || echo "Daemon restart did not complete in time"
        fi
      fi
    fi
    sleep 5
  done
  kubeops_progress failed 0 "CRI-O installation failed after $attempt mirror attempts"
  return 1
}

# Layer CRI-O + conntrack from Fedora (native on FCOS).
# Prefer staged install + reboot so packages survive host/guest reboots
# (apply-live alone has been observed to vanish after unexpected reboot).
NEED_OSTREE=0
rpm -q cri-o >/dev/null 2>&1 || NEED_OSTREE=1
command -v conntrack >/dev/null 2>&1 || NEED_OSTREE=1
if [ "$NEED_OSTREE" = "1" ]; then
  echo "layering cri-o via rpm-ostree (will reboot)"
  kubeops_progress preparing 25 "rpm-ostree install cri-o (reboot upcoming)"
  rpm_ostree_layer_crio
  touch /var/lib/k8s-needs-reboot
fi

if [ -f /var/lib/k8s-needs-reboot ]; then
  rm -f /var/lib/k8s-needs-reboot
  kubeops_progress preparing 28 "rebooting after rpm-ostree layer"
  # Do not write MARKER yet — continue after reboot
  systemctl reboot
  exit 0
fi

kubeops_progress preparing 35 "fetching CNI plugins and kube binaries"

# CNI plugins
if [ ! -x /opt/cni/bin/loopback ]; then
  TGZ=/tmp/cni-plugins.tgz
  urls=()
  if [ -n "$ARTIFACT_BASE" ]; then
    urls+=("${ARTIFACT_BASE%/}/cni-plugins-linux-amd64-${CNI_VER}.tgz")
  fi
  urls+=("https://github.com/containernetworking/plugins/releases/download/${CNI_VER}/cni-plugins-linux-amd64-${CNI_VER}.tgz")
  curl_retry "$TGZ" "${urls[@]}"
  if [ -n "$ARTIFACT_CHECKSUMS" ]; then
    verify_sha256 "$TGZ" "cni-plugins-linux-amd64-${CNI_VER}.tgz" \
      || curl_retry "$TGZ" "https://github.com/containernetworking/plugins/releases/download/${CNI_VER}/cni-plugins-linux-amd64-${CNI_VER}.tgz"
    verify_sha256 "$TGZ" "cni-plugins-linux-amd64-${CNI_VER}.tgz"
  fi
  tar -C /opt/cni/bin -xzf "$TGZ"
  rm -f "$TGZ"
fi

# containers/storage required on FCOS
mkdir -p /etc/containers /var/lib/containers/storage /run/containers/storage
cat > /etc/containers/storage.conf <<'CFG'
[storage]
driver = "overlay"
runroot = "/run/containers/storage"
graphroot = "/var/lib/containers/storage"

[storage.options]
additionalimagestores = []

[storage.options.overlay]
mountopt = "nodev,metacopy=on"
CFG

# FCOS /usr is read-only — never let CRI-O default to /usr/libexec/cni
cat > /etc/crio/crio.conf.d/00-network.conf <<'EOF'
[crio.network]
plugin_dirs = [
	"/opt/cni/bin",
]
EOF

cat > /etc/crio/crio.conf.d/02-cgroup-manager.conf <<'EOF'
[crio.runtime]
conmon_cgroup = "pod"
cgroup_manager = "systemd"
EOF

cat > /etc/crio/crio.conf.d/10-pause.conf <<'EOF'
[crio.image]
pause_image = "registry.k8s.io/pause:3.10"
EOF

# Always ensure policy.json exists (FCOS often lacks /etc copy).
# Prefer distro policy; never fall back to insecureAcceptAnything.
if [ ! -f /etc/containers/policy.json ]; then
  if [ -f /usr/share/containers/policy.json ]; then
    cp -a /usr/share/containers/policy.json /etc/containers/policy.json
  elif [ -f /usr/etc/containers/policy.json ]; then
    cp -a /usr/etc/containers/policy.json /etc/containers/policy.json
  else
    echo "ERROR: no containers policy.json found on FCOS image"
    exit 1
  fi
fi

for b in kubeadm kubelet kubectl; do
  fetch_bin "$b"
done

cat > /etc/systemd/system/kubelet.service <<'UNIT'
[Unit]
Description=kubelet: The Kubernetes Node Agent
Documentation=https://kubernetes.io/docs/
Wants=network-online.target crio.service
After=network-online.target crio.service

[Service]
ExecStart=/usr/local/bin/kubelet
Restart=always
StartLimitInterval=0
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT

mkdir -p /etc/systemd/system/kubelet.service.d
cat > /etc/systemd/system/kubelet.service.d/10-kubeadm.conf <<'UNIT'
[Service]
Environment="KUBELET_KUBECONFIG_ARGS=--bootstrap-kubeconfig=/etc/kubernetes/bootstrap-kubelet.conf --kubeconfig=/etc/kubernetes/kubelet.conf"
Environment="KUBELET_CONFIG_ARGS=--config=/var/lib/kubelet/config.yaml"
EnvironmentFile=-/var/lib/kubelet/kubeadm-flags.env
EnvironmentFile=-/etc/sysconfig/kubelet
ExecStart=
ExecStart=/usr/local/bin/kubelet $KUBELET_KUBECONFIG_ARGS $KUBELET_CONFIG_ARGS $KUBELET_KUBEADM_ARGS
UNIT

cat > /etc/crictl.yaml <<'CFG'
runtime-endpoint: unix:///var/run/crio/crio.sock
image-endpoint: unix:///var/run/crio/crio.sock
timeout: 10
debug: false
CFG

if [ ! -x /usr/local/bin/crictl ] && ! command -v crictl >/dev/null 2>&1; then
  TGZ=/tmp/crictl.tgz
  urls=()
  if [ -n "$ARTIFACT_BASE" ]; then
    urls+=("${ARTIFACT_BASE%/}/crictl-${CRICTL_VER}-linux-amd64.tar.gz")
  fi
  urls+=("https://github.com/kubernetes-sigs/cri-tools/releases/download/${CRICTL_VER}/crictl-${CRICTL_VER}-linux-amd64.tar.gz")
  curl_retry "$TGZ" "${urls[@]}"
  if [ -n "$ARTIFACT_CHECKSUMS" ]; then
    if ! verify_sha256 "$TGZ" "crictl-${CRICTL_VER}-linux-amd64.tar.gz"; then
      rm -f "$TGZ"
      curl_retry "$TGZ" \
        "https://github.com/kubernetes-sigs/cri-tools/releases/download/${CRICTL_VER}/crictl-${CRICTL_VER}-linux-amd64.tar.gz"
      verify_sha256 "$TGZ" "crictl-${CRICTL_VER}-linux-amd64.tar.gz"
    fi
  fi
  tar -C /usr/local/bin -xzf "$TGZ"
  rm -f "$TGZ"
fi

modprobe overlay || true
modprobe br_netfilter || true
sysctl --system >/dev/null 2>&1 || true

# CRI-O watchdog trips before CNI is installed — disable it
mkdir -p /etc/systemd/system/crio.service.d
cat > /etc/systemd/system/crio.service.d/10-nowatchdog.conf <<'EOF'
[Service]
WatchdogSec=0
EOF
ensure_crio_no_default_cni0_unit
# Remove default bridge conf before the first start when possible
clear_crio_default_cni0

kubeops_progress preparing 40 "starting CRI-O and enabling kubelet"
systemctl daemon-reload
systemctl enable --now crio
systemctl enable kubelet

# Wait until socket is actually usable
for i in $(seq 1 60); do
  if systemctl is-active --quiet crio && [ -S /var/run/crio/crio.sock ]; then
    break
  fi
  systemctl restart crio || true
  sleep 2
done
systemctl is-active crio

# Package install / first start may have rewritten 100-crio-bridge.conflist
clear_crio_default_cni0

touch "$MARKER"
kubeops_progress prepared 45 "prepare-k8s-node complete (CRI-O ready)"
echo "prepare-k8s-node (cri-o) complete"
