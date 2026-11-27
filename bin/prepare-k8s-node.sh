#!/bin/bash
# Install CRI-O + kubeadm stack on Fedora CoreOS (KubeOps Engine)
set -euo pipefail
MARKER=/var/lib/k8s-node-prepared
LOG=/var/log/kubeops-prepare.log
mkdir -p "$(dirname "$LOG")"
exec >>"$LOG" 2>&1
echo "=== prepare $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="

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
  systemctl daemon-reload || true
  systemctl enable --now crio kubelet || true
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

K8S_VER="${KUBEOPS_K8S_VERSION:-v1.31.4}"
if [ -f /etc/kubeops/k8s-version ]; then
  K8S_VER="$(tr -d ' \n' </etc/kubeops/k8s-version)"
fi
CNI_VER=v1.6.0
CRICTL_VER=v1.31.1
ARTIFACT_BASE="${KUBEOPS_ARTIFACT_BASE:-}"

mkdir -p /usr/local/bin /etc/crio/crio.conf.d /etc/cni/net.d /opt/cni/bin \
  /var/lib/kubelet /etc/kubernetes /var/lib/kubelet/volumeplugins /tmp

cd /tmp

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
  urls+=("https://dl.k8s.io/release/${K8S_VER}/bin/linux/amd64/${name}")
  curl_retry "$dest" "${urls[@]}"
  chmod +x "$dest"
}

# Layer CRI-O + conntrack from Fedora (native on FCOS).
# Prefer staged install + reboot so packages survive host/guest reboots
# (apply-live alone has been observed to vanish after unexpected reboot).
NEED_OSTREE=0
rpm -q cri-o >/dev/null 2>&1 || NEED_OSTREE=1
command -v conntrack >/dev/null 2>&1 || NEED_OSTREE=1
if [ "$NEED_OSTREE" = "1" ]; then
  echo "layering cri-o via rpm-ostree (will reboot)"
  rpm-ostree install -y cri-o cri-tools conntrack-tools
  touch /var/lib/k8s-needs-reboot
fi

if [ -f /var/lib/k8s-needs-reboot ]; then
  rm -f /var/lib/k8s-needs-reboot
  # Do not write MARKER yet — continue after reboot
  systemctl reboot
  exit 0
fi

# CNI plugins
if [ ! -x /opt/cni/bin/loopback ]; then
  TGZ=/tmp/cni-plugins.tgz
  urls=()
  if [ -n "$ARTIFACT_BASE" ]; then
    urls+=("${ARTIFACT_BASE%/}/cni-plugins-linux-amd64-${CNI_VER}.tgz")
  fi
  urls+=("https://github.com/containernetworking/plugins/releases/download/${CNI_VER}/cni-plugins-linux-amd64-${CNI_VER}.tgz")
  curl_retry "$TGZ" "${urls[@]}"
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

# Always ensure policy.json exists (FCOS often lacks /etc copy)
if [ ! -f /etc/containers/policy.json ]; then
  if [ -f /usr/share/containers/policy.json ]; then
    cp -a /usr/share/containers/policy.json /etc/containers/policy.json
  elif [ -f /usr/etc/containers/policy.json ]; then
    cp -a /usr/etc/containers/policy.json /etc/containers/policy.json
  else
    cat > /etc/containers/policy.json <<'JSON'
{
    "default": [{"type": "insecureAcceptAnything"}],
    "transports": {"docker-daemon": {"": [{"type": "insecureAcceptAnything"}]}}
}
JSON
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

touch "$MARKER"
echo "prepare-k8s-node (cri-o) complete"
