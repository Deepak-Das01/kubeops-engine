#!/bin/bash
# Control-plane progress agent (systemd oneshot via kubeops-telemetry.timer).
# Pre-bootstrap: marker / unit heuristics.
# Post-bootstrap: host kubectl probes for Ready / API / etcd / CNI.
set -u

# shellcheck disable=SC1091
if [ -f /etc/kubeops/cluster.env ]; then
  set -a
  # shellcheck source=/dev/null
  . /etc/kubeops/cluster.env
  set +a
fi

if [ "${KUBEOPS_ROLE:-}" != "control-plane" ]; then
  exit 0
fi

REPORT=/usr/local/bin/report-progress.sh
[ -x "$REPORT" ] || exit 0

export KUBEOPS_PROGRESS_SOURCE=systemd

if systemctl is-failed --quiet prepare-k8s-node.service 2>/dev/null; then
  "$REPORT" failed 0 "prepare-k8s-node.service failed"
  exit 0
fi
if systemctl is-failed --quiet kubeops-bootstrap.service 2>/dev/null; then
  "$REPORT" failed 0 "kubeops-bootstrap.service failed"
  exit 0
fi
if systemctl is-failed --quiet kubeops-platform.service 2>/dev/null; then
  "$REPORT" failed 0 "kubeops-platform.service failed"
  exit 0
fi

# Post-bootstrap: probe cluster health with host kubectl
if [ -f /var/lib/k8s-bootstrapped ]; then
  KUBECTL="${KUBECTL:-/usr/local/bin/kubectl}"
  admin_conf="${KUBECONFIG:-/etc/kubernetes/admin.conf}"
  host="${KUBEOPS_HOSTNAME:-$(hostname -f 2>/dev/null || hostname || echo unknown)}"
  cni_ns="${KUBEOPS_CNI_NAMESPACE:-kubeops-cni}"

  # Platform progress:
  # - Primary deploys operators and writes /var/lib/kubeops-platform-installed
  # - Secondaries only preload images (images-loaded marker); they must NOT wait
  #   forever for the install marker (that caused Monitor stuck at platform 90%).
  want_platform=false
  platform_ok=false
  bootstrap_role="${KUBEOPS_BOOTSTRAP:-secondary}"
  if [ "$bootstrap_role" = "primary" ]; then
    if [ -f /etc/kubeops/install-platform ] || [ "${KUBEOPS_INSTALL_PLATFORM:-0}" = "1" ]; then
      want_platform=true
    fi
    if [ -f /var/lib/kubeops-platform-installed ]; then
      platform_ok=true
    fi
  else
    # Secondary CP: local platform work is preload-only (when Ignition injected it).
    if [ -f /etc/kubeops/install-platform ]; then
      want_platform=true
      if [ -f /var/lib/kubeops-platform-images-loaded ] \
        || [ -f /var/lib/kubeops-platform-installed ]; then
        platform_ok=true
      fi
    else
      # Env may say INSTALL_PLATFORM=1 but this node has no unit/flag (older Ignition).
      # Do not hold Ready — deploy is primary-only.
      want_platform=false
      platform_ok=false
    fi
  fi

  kubelet_ok=false
  apiserver_ok=false
  etcd_ok=false
  cni_ok=false
  node_ready=false
  phase=init
  percent=70
  detail="Bootstrap done — waiting for API"

  # Probe via this node's advertise IP so telemetry does not depend on VIP/HAProxy
  # (127.0.0.1 fails x509 — cert SANs are VIP + advertise IPs only)
  probe_ip="${KUBEOPS_ADVERTISE_IP:-}"
  if [ -z "$probe_ip" ]; then
    probe_ip=$(hostname -I 2>/dev/null | awk '{print $1}')
  fi
  tmpkc=""
  if [ -x "$KUBECTL" ] && [ -f "$admin_conf" ] && [ -n "$probe_ip" ]; then
    tmpkc=$(mktemp)
    sed "s#server: https://.*:6443#server: https://${probe_ip}:6443#" "$admin_conf" > "$tmpkc"
    chmod 600 "$tmpkc"
    export KUBECONFIG="$tmpkc"
    KC=("$KUBECTL" --request-timeout=5s)
    if "${KC[@]}" get --raw=/readyz >/dev/null 2>&1; then
      apiserver_ok=true
      kubelet_ok=true
    fi
    etcd_line=$("${KC[@]}" get pods -n kube-system -l component=etcd --no-headers 2>/dev/null || true)
    case "$etcd_line" in
      *Running*) etcd_ok=true ;;
    esac
    cni_line=$("${KC[@]}" get pods -n "$cni_ns" --no-headers 2>/dev/null || true)
    case "$cni_line" in
      *Running*) cni_ok=true ;;
    esac
    ready=$("${KC[@]}" get node "$host" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)
    if [ "$ready" != "True" ]; then
      short=$(echo "$host" | cut -d. -f1)
      ready=$("${KC[@]}" get node "$short" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)
    fi
    if [ "$ready" = "True" ]; then
      node_ready=true
    fi
    rm -f "$tmpkc"
  fi

  if [ "$node_ready" = "true" ] && [ "$apiserver_ok" = "true" ]; then
    if [ "$want_platform" = "true" ] && [ "$platform_ok" != "true" ]; then
      phase=platform
      percent=90
      if [ "$bootstrap_role" = "primary" ]; then
        detail="Node Ready — installing kubeops-platform"
      else
        detail="Node Ready — preloading kubeops-platform images"
      fi
      if systemctl is-active --quiet kubeops-platform.service 2>/dev/null; then
        percent=92
        detail="kubeops-platform.service running"
      fi
    else
      phase=ready
      percent=100
      if [ "$bootstrap_role" = "primary" ] && [ "$want_platform" = "true" ]; then
        detail="Node Ready — kubeops-platform installed"
      elif [ "$want_platform" = "true" ]; then
        detail="Node Ready — platform images preloaded"
      else
        detail="Node Ready — API healthy (systemd)"
      fi
    fi
  elif [ "$apiserver_ok" = "true" ] && [ "$cni_ok" = "false" ]; then
    phase=cni
    percent=80
    detail="API up — waiting for CNI pods in ${cni_ns}"
  elif [ "$apiserver_ok" = "true" ]; then
    phase=dns
    percent=88
    detail="API up — waiting for Node Ready"
  else
    phase=dns
    percent=85
    detail="Bootstrap marker present — API not ready yet"
  fi

  export KUBEOPS_PROGRESS_CONDITIONS="{\"kubelet\":${kubelet_ok},\"apiserver\":${apiserver_ok},\"etcd\":${etcd_ok},\"cni_pods\":${cni_ok},\"node_ready\":${node_ready},\"platform\":${platform_ok}}"
  "$REPORT" "$phase" "$percent" "$detail"
  exit 0
fi

# Platform unit may still be running after bootstrap marker exists (handled above).
# Also surface active platform install before bootstrap marker race.
if systemctl is-active --quiet kubeops-platform.service 2>/dev/null; then
  "$REPORT" platform 93 "kubeops-platform.service running"
  exit 0
fi

if systemctl is-active --quiet kubeops-bootstrap.service 2>/dev/null; then
  case "${KUBEOPS_BOOTSTRAP:-}" in
    primary) "$REPORT" init 55 "kubeops-bootstrap.service running (primary)" ;;
    *) "$REPORT" joining 55 "kubeops-bootstrap.service running (join)" ;;
  esac
  exit 0
fi

if [ -f /var/lib/k8s-node-prepared ]; then
  "$REPORT" prepared 45 "Node prepared — waiting for bootstrap"
  exit 0
fi

if systemctl is-active --quiet prepare-k8s-node.service 2>/dev/null \
  || systemctl is-failed --quiet prepare-k8s-node.service 2>/dev/null; then
  "$REPORT" preparing 20 "prepare-k8s-node.service active"
  exit 0
fi

# Only early boot heartbeat when prepare has not started yet
"$REPORT" booting 8 "FCOS multi-user — progress agent online"
exit 0
