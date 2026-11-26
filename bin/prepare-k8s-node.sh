#!/bin/bash
# Install CRI-O + kubeadm stack on Fedora CoreOS
set -euo pipefail
MARKER=/var/lib/k8s-node-prepared
if [ -f "$MARKER" ] && systemctl is-active --quiet crio; then
  systemctl enable --now crio kubelet || true
  exit 0
fi

export PATH=/usr/local/bin:/usr/local/sbin:$PATH
K8S_VER=v1.31.4
CNI_VER=v1.6.0
CRICTL_VER=v1.31.1

mkdir -p /usr/local/bin /etc/crio/crio.conf.d /etc/cni/net.d /opt/cni/bin \
  /var/lib/kubelet /etc/kubernetes /var/lib/kubelet/volumeplugins /tmp

cd /tmp

# Layer CRI-O + conntrack from Fedora (native on FCOS)
NEED_OSTREE=0
rpm -q cri-o >/dev/null 2>&1 || NEED_OSTREE=1
command -v conntrack >/dev/null 2>&1 || NEED_OSTREE=1
if [ "$NEED_OSTREE" = "1" ]; then
  # Match Kubernetes minor when possible
  rpm-ostree install -y --apply-live cri-o cri-tools conntrack-tools \
    || { rpm-ostree install -y cri-o cri-tools conntrack-tools; touch /var/lib/k8s-needs-reboot; }
fi

# If ostree requires reboot, exit; oneshot will re-run after reboot via a helper
if [ -f /var/lib/k8s-needs-reboot ]; then
  rm -f /var/lib/k8s-needs-reboot
  systemctl reboot
  exit 0
fi

# CNI plugins (Flannel needs them on host path too)
if [ ! -x /opt/cni/bin/loopback ]; then
  curl -fL -o cni.tgz \
    "https://github.com/containernetworking/plugins/releases/download/${CNI_VER}/cni-plugins-linux-amd64-${CNI_VER}.tgz"
  tar -C /opt/cni/bin -xzf cni.tgz
  rm -f cni.tgz
fi


# containers/storage required on FCOS (runroot must be set)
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

# CRI-O: systemd cgroup manager (kubeadm requirement)
cat > /etc/crio/crio.conf.d/02-cgroup-manager.conf <<'EOF'
[crio.runtime]
conmon_cgroup = "pod"
cgroup_manager = "systemd"
EOF

# Pause image aligned with kubeadm 1.31
cat > /etc/crio/crio.conf.d/10-pause.conf <<'EOF'
[crio.image]
pause_image = "registry.k8s.io/pause:3.10"
EOF

# kube binaries
for b in kubeadm kubelet kubectl; do
  if [ ! -x /usr/local/bin/$b ]; then
    curl -fL -o /usr/local/bin/$b "https://dl.k8s.io/release/${K8S_VER}/bin/linux/amd64/$b"
    chmod +x /usr/local/bin/$b
  fi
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

# Point crictl at CRI-O
cat > /etc/crictl.yaml <<'CFG'
runtime-endpoint: unix:///var/run/crio/crio.sock
image-endpoint: unix:///var/run/crio/crio.sock
timeout: 10
debug: false
CFG

if [ ! -x /usr/local/bin/crictl ] && ! command -v crictl >/dev/null 2>&1; then
  curl -fL -o crictl.tgz \
    "https://github.com/kubernetes-sigs/cri-tools/releases/download/${CRICTL_VER}/crictl-${CRICTL_VER}-linux-amd64.tar.gz"
  tar -C /usr/local/bin -xzf crictl.tgz
  rm -f crictl.tgz
fi

modprobe overlay || true
modprobe br_netfilter || true
sysctl --system >/dev/null 2>&1 || true


# image pull policy for CRI-O/containers stack on FCOS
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

# CRI-O watchdog trips before CNI is installed (NetworkPluginNotReady) — disable it
mkdir -p /etc/systemd/system/crio.service.d
cat > /etc/systemd/system/crio.service.d/10-nowatchdog.conf <<'EOF'
[Service]
WatchdogSec=0
EOF

systemctl daemon-reload
systemctl enable --now crio
systemctl enable kubelet
systemctl is-active crio

touch "$MARKER"
echo "prepare-k8s-node (cri-o) complete"
