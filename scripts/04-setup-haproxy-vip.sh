#!/bin/bash
# KubeOps Engine — host HAProxy + API VIP for multi control-plane HA
# Default lab: VIP 192.168.200.5:6443 → cp1/cp2/cp3 :6443 on virbr-k8s
set -euo pipefail

VIP="${KUBEOPS_API_VIP:-192.168.200.5}"
VIP_PREFIX="${KUBEOPS_API_VIP_PREFIX:-24}"
BRIDGE="${KUBEOPS_VIP_BRIDGE:-virbr-k8s}"
CP1="${KUBEOPS_CP1:-192.168.200.10}"
CP2="${KUBEOPS_CP2:-192.168.200.11}"
CP3="${KUBEOPS_CP3:-192.168.200.12}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "run as root" >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y haproxy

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

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/sbin/ip addr add ${VIP}/${VIP_PREFIX} dev ${BRIDGE}
ExecStop=/sbin/ip addr del ${VIP}/${VIP_PREFIX} dev ${BRIDGE}
# Ignore failure if address already exists / already gone
SuccessExitStatus=0 2

[Install]
WantedBy=multi-user.target
EOF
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

haproxy -c -f /etc/haproxy/haproxy.cfg
systemctl enable haproxy
systemctl restart haproxy
systemctl --no-pager --full status haproxy | sed -n '1,15p'

echo
echo "HAProxy listening on ${VIP}:6443 → ${CP1},${CP2},${CP3}:6443"
echo "Verify after primary API is up:"
echo "  curl -sk https://${VIP}:6443/readyz"
echo "Use control-plane-endpoint=${VIP}:6443 in kubeops-ignition generate / GUI."
