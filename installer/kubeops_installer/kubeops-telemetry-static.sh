#!/bin/sh
# Runs inside kubeops-telemetry static pod (busybox) with host root at /host.
# Pod name kubeops-telemetry in namespace kubeops-telemetry.
# Host curl is dynamically linked (unusable here); use busybox wget POST instead.
set -u

HOST=${HOST_ROOT:-/host}
ENV_FILE="${HOST}/etc/kubeops/cluster.env"
KUBECTL="${HOST}/usr/local/bin/kubectl"
export KUBECONFIG="${HOST}/etc/kubernetes/admin.conf"
export PATH="/bin:/usr/bin:${HOST}/usr/local/bin"

if [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
fi

if [ "${KUBEOPS_ROLE:-}" != "control-plane" ]; then
  sleep 3600
  exit 0
fi

host="${KUBEOPS_HOSTNAME:-unknown}"
cni_ns="${KUBEOPS_CNI_NAMESPACE:-kubeops-cni}"
token="${KUBEOPS_API_TOKEN:-}"
url="${KUBEOPS_PROGRESS_URL:-}"

if [ -z "$url" ] && [ -n "${KUBEOPS_JOIN_INFO_URL:-}" ]; then
  base="${KUBEOPS_JOIN_INFO_URL%/api/cluster/join-info}"
  url="${base}/api/cluster/nodes/${host}/progress"
fi

esc() { printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr '\n' ' '; }

post_progress() {
  phase="$1"
  percent="$2"
  detail="$3"
  kubelet_ok="$4"
  apiserver_ok="$5"
  etcd_ok="$6"
  cni_ok="$7"
  node_ready="$8"

  [ -n "$url" ] || return 0

  payload=$(cat <<EOF
{"hostname":"$(esc "$host")","role":"control-plane","bootstrap":"$(esc "${KUBEOPS_BOOTSTRAP:-}")","ip":"$(esc "${KUBEOPS_ADVERTISE_IP:-}")","phase":"$(esc "$phase")","percent":${percent},"detail":"$(esc "$detail")","markers":{"prepared":true,"bootstrapped":true},"conditions":{"kubelet":${kubelet_ok},"apiserver":${apiserver_ok},"etcd":${etcd_ok},"cni_pods":${cni_ok},"node_ready":${node_ready}},"source":"static-pod"}
EOF
)

  if [ -n "$token" ]; then
    wget -q -O /dev/null -T 8 \
      --header="Authorization: Bearer ${token}" \
      --header="Content-Type: application/json" \
      --post-data="$payload" \
      "$url" 2>/dev/null || true
  else
    wget -q -O /dev/null -T 8 \
      --header="Content-Type: application/json" \
      --post-data="$payload" \
      "$url" 2>/dev/null || true
  fi
}

while true; do
  kubelet_ok=false
  apiserver_ok=false
  etcd_ok=false
  cni_ok=false
  node_ready=false
  phase=init
  percent=70
  detail="Static pod online — waiting for API"

  if [ -x "$KUBECTL" ] && [ -f "$KUBECONFIG" ]; then
    if "$KUBECTL" get --raw=/readyz >/dev/null 2>&1; then
      apiserver_ok=true
      kubelet_ok=true
    fi
    etcd_line=$("$KUBECTL" get pods -n kube-system -l component=etcd --no-headers 2>/dev/null || true)
    case "$etcd_line" in
      *Running*) etcd_ok=true ;;
    esac
    cni_line=$("$KUBECTL" get pods -n "$cni_ns" --no-headers 2>/dev/null || true)
    case "$cni_line" in
      *Running*) cni_ok=true ;;
    esac
    ready=$("$KUBECTL" get node "$host" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)
    if [ "$ready" != "True" ]; then
      short=$(echo "$host" | cut -d. -f1)
      ready=$("$KUBECTL" get node "$short" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)
    fi
    if [ "$ready" = "True" ]; then
      node_ready=true
    fi
  fi

  if [ "$node_ready" = "true" ] && [ "$apiserver_ok" = "true" ]; then
    phase=ready
    percent=100
    detail="Node Ready — API healthy (static pod)"
  elif [ "$apiserver_ok" = "true" ] && [ "$cni_ok" = "false" ]; then
    phase=cni
    percent=80
    detail="API up — waiting for CNI pods in ${cni_ns}"
  elif [ "$apiserver_ok" = "true" ]; then
    phase=dns
    percent=90
    detail="API up — waiting for Node Ready"
  fi

  post_progress "$phase" "$percent" "$detail" \
    "$kubelet_ok" "$apiserver_ok" "$etcd_ok" "$cni_ok" "$node_ready"

  sleep 15
done
