#!/bin/bash
# KubeOps Engine — host HAProxy + API VIP for multi control-plane HA
# Works on Ubuntu/Debian (apt) and Fedora/RHEL family (dnf/yum).
# Default lab: VIP 192.168.200.5:6443 → cp1/cp2/cp3 :6443 on virbr-k8s
set -euo pipefail

VIP="${KUBEOPS_API_VIP:-192.168.200.5}"
VIP_PREFIX="${KUBEOPS_API_VIP_PREFIX:-24}"
BRIDGE="${KUBEOPS_VIP_BRIDGE:-virbr-k8s}"
CP1="${KUBEOPS_CP1:-192.168.200.100}"
CP2="${KUBEOPS_CP2:-192.168.200.110}"
CP3="${KUBEOPS_CP3:-192.168.200.120}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "run as root" >&2
  exit 1
fi

install_haproxy() {
  if command -v haproxy >/dev/null 2>&1; then
    echo "haproxy already installed: $(command -v haproxy)"
    return 0
  fi
  if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -y
    apt-get install -y haproxy
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y haproxy
  elif command -v yum >/dev/null 2>&1; then
    yum install -y haproxy
  else
    echo "error: need apt-get, dnf, or yum to install haproxy" >&2
    exit 1
  fi
}

install_haproxy

if ! ip -4 addr show dev "$BRIDGE" 2>/dev/null | grep -q "inet ${VIP}/"; then
  ip addr add "${VIP}/${VIP_PREFIX}" dev "$BRIDGE"
  echo "added ${VIP}/${VIP_PREFIX} on ${BRIDGE}"
else
  echo "VIP ${VIP} already present on ${BRIDGE}"
fi

# Persist VIP across reboot (best-effort; libvirt may recreate the bridge)
mkdir -p /etc/systemd/system
cat >/etc/systemd/system/kubeops-api-vip.service <<EOF
[Unit]
Description=KubeOps Engine Kubernetes API VIP (${VIP})
After=network-online.target libvirtd.service
Wants=network-online.target
Requires=libvirtd.service
# Bridge appears after libvirt network start — wait before adding VIP
ExecStartPre=/bin/bash -c 'for i in \$(seq 1 60); do ip link show ${BRIDGE} >/dev/null 2>&1 && exit 0; sleep 1; done; echo "${BRIDGE} missing"; exit 1'

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/bash -c 'ip -4 addr show dev ${BRIDGE} | grep -q "inet ${VIP}/" || ip addr add ${VIP}/${VIP_PREFIX} dev ${BRIDGE}'
ExecStop=/bin/bash -c 'ip addr del ${VIP}/${VIP_PREFIX} dev ${BRIDGE} 2>/dev/null || true'
# Ignore failure if address already exists / already gone
SuccessExitStatus=0 2

[Install]
WantedBy=multi-user.target
EOF
mkdir -p /etc/systemd/system/haproxy.service.d
cat >/etc/systemd/system/haproxy.service.d/10-after-vip.conf <<'EOFDROPIN'
[Unit]
After=kubeops-api-vip.service
Wants=kubeops-api-vip.service
EOFDROPIN
systemctl daemon-reload
systemctl enable --now kubeops-api-vip.service || true

cat >/etc/haproxy/haproxy.cfg <<EOF
global
  log /dev/log local0
  maxconn 4000
  daemon

defaults
  log global
  mode tcp
  timeout connect 5s
  timeout client  50s
  timeout server  50s
  option dontlognull

frontend k8s-api
  bind ${VIP}:6443
  default_backend k8s-api-be

backend k8s-api-be
  balance roundrobin
  option tcp-check
  server cp1 ${CP1}:6443 check fall 3 rise 2
  server cp2 ${CP2}:6443 check fall 3 rise 2
  server cp3 ${CP3}:6443 check fall 3 rise 2
EOF

# RHEL/CentOS SELinux: allow HAProxy to bind/connect on non-http ports (kube-apiserver 6443)
if command -v getenforce >/dev/null 2>&1 && [[ "$(getenforce 2>/dev/null || true)" == "Enforcing" ]]; then
  if command -v setsebool >/dev/null 2>&1; then
    setsebool -P haproxy_connect_any 1 || true
  fi
  if command -v semanage >/dev/null 2>&1; then
    semanage port -a -t http_port_t -p tcp 6443 2>/dev/null \
      || semanage port -m -t http_port_t -p tcp 6443 2>/dev/null \
      || true
  fi
fi

haproxy -c -f /etc/haproxy/haproxy.cfg
systemctl enable haproxy
systemctl restart haproxy
systemctl --no-pager --full status haproxy | sed -n '1,15p'

echo
echo "HAProxy listening on ${VIP}:6443 → ${CP1},${CP2},${CP3}:6443"
echo "Verify after primary API is up:"
echo "  curl -sk https://${VIP}:6443/readyz"
echo "Use control-plane-endpoint=${VIP}:6443 in kubeops-ignition generate / GUI."
