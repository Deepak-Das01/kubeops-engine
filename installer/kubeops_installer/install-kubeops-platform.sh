#!/bin/bash
# Zero-touch kubeops-platform install (Ignition).
#
# - Every control-plane with /etc/kubeops/install-platform preloads images.
# - Primary waits until ALL expected control-planes are Ready, then applies
#   operators so pods can schedule across the full CP set.
set -euo pipefail

MARKER=/var/lib/kubeops-platform-installed
IMAGES_MARKER=/var/lib/kubeops-platform-images-loaded
ENV_FILE=/etc/kubeops/cluster.env
FLAG=/etc/kubeops/install-platform
LOG=/var/log/kubeops-platform.log
ROOT_DIR=/var/lib/kubeops/platform
BUNDLE_REL=kubeops-platform/kubeops-platform-bundle.tgz
BUNDLE_TGZ=/var/tmp/kubeops-platform-bundle.tgz

exec >>"$LOG" 2>&1
echo "=== kubeops-platform $(date -u +%Y-%m-%dT%H:%M:%SZ) host=$(hostname -f 2>/dev/null || hostname) ==="

if [ ! -f "$FLAG" ]; then
  echo "install-platform flag absent — skipping"
  exit 0
fi

if [ -f "$ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
fi

: "${KUBEOPS_ARTIFACT_BASE:=}"
: "${KUBEOPS_API_TOKEN:=}"
: "${KUBEOPS_BOOTSTRAP:=secondary}"
: "${KUBEOPS_ROLE:=worker}"
: "${KUBEOPS_PLATFORM_AUTH_MODE:=oidc}"
: "${KUBEOPS_EXPECTED_CONTROL_PLANES:=1}"
: "${KUBEOPS_CP_HOSTNAMES:=}"
: "${KUBEOPS_UNTAINT_CONTROL_PLANES:=0}"

if [ "${KUBEOPS_ROLE:-}" != "control-plane" ]; then
  echo "not a control-plane — skipping"
  exit 0
fi

export PATH=/usr/local/bin:/usr/local/sbin:$PATH
export KUBECONFIG=/etc/kubernetes/admin.conf

kubeops_progress() {
  if [ -x /usr/local/bin/report-progress.sh ]; then
    /usr/local/bin/report-progress.sh "$@" || true
  fi
}

# Same guard as prepare/bootstrap: podman/CRI-O must not recreate cni0 on 10.85
# while Flannel/Calico own that bridge name for the pod CIDR.
clear_crio_default_cni0() {
  mkdir -p /etc/systemd/system/crio.service.d
  cat > /etc/systemd/system/crio.service.d/20-no-default-cni0.conf <<'EOF'
[Service]
ExecStartPre=-/bin/rm -f /etc/cni/net.d/100-crio-bridge.conflist /etc/cni/net.d/11-crio-ipv4-bridge.conflist /etc/cni/net.d/87-podman-bridge.conflist
EOF
  rm -f /etc/cni/net.d/100-crio-bridge.conflist \
        /etc/cni/net.d/11-crio-ipv4-bridge.conflist \
        /etc/cni/net.d/87-podman-bridge.conflist 2>/dev/null || true
  if ip -4 addr show cni0 2>/dev/null | grep -qE 'inet 10\.85\.'; then
    echo "removing CRI-O default cni0 (10.85.0.0/16) so cluster CNI can own the bridge"
    ip link set cni0 down 2>/dev/null || true
    ip link delete cni0 2>/dev/null || true
    rm -rf /var/lib/cni/networks/crio
  fi
}

AUTH_CURL=()
if [ -n "${KUBEOPS_API_TOKEN:-}" ]; then
  AUTH_CURL=(-H "Authorization: Bearer ${KUBEOPS_API_TOKEN}")
fi

ensure_shortname_registries() {
  mkdir -p /etc/containers/registries.conf.d
  cat >/etc/containers/registries.conf.d/999-kubeops-unqualified.conf <<'EOF'
unqualified-search-registries = ["localhost", "docker.io"]
short-name-mode = "permissive"
EOF
}

fetch_bundle() {
  local dest="$1" url base tries=1
  mkdir -p "$(dirname "$dest")"
  if [ -z "$KUBEOPS_ARTIFACT_BASE" ]; then
    echo "ERROR: KUBEOPS_ARTIFACT_BASE unset"
    return 1
  fi
  base="${KUBEOPS_ARTIFACT_BASE%/}"
  url="${base}/${BUNDLE_REL}"
  echo "fetching $url"
  while [ "$tries" -le 40 ]; do
    if curl -fsSL "${AUTH_CURL[@]}" -o "$dest.partial" "$url"; then
      mv -f "$dest.partial" "$dest"
      return 0
    fi
    echo "bundle fetch retry $tries..."
    tries=$((tries + 1))
    sleep 10
  done
  return 1
}

import_tar() {
  local tar="$1"
  if command -v podman >/dev/null 2>&1; then
    podman load -i "$tar" && return 0
  fi
  if command -v ctr >/dev/null 2>&1; then
    ctr -n k8s.io images import "$tar" && return 0
  fi
  echo "WARNING: cannot import $tar (need podman or ctr)"
  return 1
}

pull_img() {
  local ref="$1"
  if command -v podman >/dev/null 2>&1; then
    podman pull "$ref" && return 0
  fi
  if command -v crictl >/dev/null 2>&1; then
    crictl pull "$ref" && return 0
  fi
  echo "WARNING: cannot pull $ref"
  return 1
}

extract_bundle() {
  ensure_shortname_registries
  mkdir -p "$ROOT_DIR"
  if [ ! -f "$BUNDLE_TGZ" ]; then
    fetch_bundle "$BUNDLE_TGZ"
  fi
  rm -rf "$ROOT_DIR/kubeops-platform"
  tar -xzf "$BUNDLE_TGZ" -C "$ROOT_DIR"
  PLATFORM="$ROOT_DIR/kubeops-platform"
  [ -d "$PLATFORM" ] || return 1
  VERSION="$(tr -d '[:space:]' <"$PLATFORM/VERSION" 2>/dev/null || echo 1.3.0)"
  export PLATFORM VERSION
}

load_platform_images() {
  # Load operator + workload images onto THIS node (for later pod scheduling).
  clear_crio_default_cni0
  if [ -f "$IMAGES_MARKER" ]; then
    echo "platform images already loaded on this node"
    return 0
  fi
  extract_bundle || return 1
  local IMG_DIR="$PLATFORM/artifacts/images"
  if [ -d "$IMG_DIR" ]; then
    shopt -s nullglob
    for tar in "$IMG_DIR"/kubeops-*-"${VERSION}"-amd64.tar; do
      echo "import $(basename "$tar")"
      import_tar "$tar" || true
    done
    shopt -u nullglob
  fi
  for ref in \
    docker.io/library/nginx:1.27-alpine \
    docker.io/kubernetesui/dashboard:v2.7.0 \
    docker.io/kubernetesui/metrics-scraper:v1.0.8 \
    registry.k8s.io/metrics-server/metrics-server:v0.7.2 \
    quay.io/oauth2-proxy/oauth2-proxy:v7.7.1
  do
    echo "ensure image $ref"
    pull_img "$ref" || true
  done
  # Help short-name lookups used by some manifests
  if command -v podman >/dev/null 2>&1; then
    podman tag "docker.io/library/nginx:1.27-alpine" "nginx:1.27-alpine" 2>/dev/null || true
    podman tag "docker.io/kubernetesui/dashboard:v2.7.0" "kubernetesui/dashboard:v2.7.0" 2>/dev/null || true
    podman tag "docker.io/kubernetesui/metrics-scraper:v1.0.8" "kubernetesui/metrics-scraper:v1.0.8" 2>/dev/null || true
  fi
  touch "$IMAGES_MARKER"
  chmod 644 "$IMAGES_MARKER"
  echo "platform images loaded"
}

wait_api() {
  local i
  for i in $(seq 1 120); do
    if [ -f /etc/kubernetes/admin.conf ] && kubectl get --raw=/readyz >/dev/null 2>&1; then
      return 0
    fi
    echo "waiting for API ($i)..."
    sleep 10
  done
  echo "API not ready"
  return 1
}

count_ready_control_planes() {
  # Ready nodes with control-plane role label
  kubectl get nodes --no-headers 2>/dev/null | awk '
    $2=="Ready" && $3 ~ /control-plane/ { c++ }
    END { print c+0 }
  '
}

all_named_cps_ready() {
  # If hostnames listed, require each Ready; else rely on count only.
  local hostnames="${KUBEOPS_CP_HOSTNAMES:-}" h short status
  if [ -z "$hostnames" ]; then
    return 0
  fi
  IFS=',' read -r -a hosts <<<"$hostnames"
  for h in "${hosts[@]}"; do
    h=$(echo "$h" | tr -d '[:space:]')
    [ -n "$h" ] || continue
    status=$(kubectl get node "$h" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)
    if [ "$status" != "True" ]; then
      short=$(echo "$h" | cut -d. -f1)
      status=$(kubectl get node "$short" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)
    fi
    if [ "$status" != "True" ]; then
      echo "CP not Ready yet: $h"
      return 1
    fi
  done
  return 0
}

wait_all_control_planes_ready() {
  local need="${KUBEOPS_EXPECTED_CONTROL_PLANES:-1}"
  local i ready
  case "$need" in
    ''|*[!0-9]*) need=1 ;;
  esac
  if [ "$need" -lt 1 ]; then
    need=1
  fi
  echo "waiting for ${need} Ready control-plane node(s) before platform deploy"
  for i in $(seq 1 180); do
    ready=$(count_ready_control_planes)
    echo "Ready control-planes: ${ready}/${need} (attempt $i)"
    if [ "${ready:-0}" -ge "$need" ] && all_named_cps_ready; then
      echo "all expected control-planes are Ready"
      return 0
    fi
    kubeops_progress platform 91 "kubeops-platform: waiting for all CPs Ready (${ready}/${need})"
    sleep 10
  done
  echo "ERROR: timed out waiting for ${need} Ready control-planes"
  kubeops_progress failed 0 "kubeops-platform: timed out waiting for all CPs Ready"
  return 1
}

untaint_control_planes_for_workloads() {
  # Optional (Cluster UI toggle): remove CP NoSchedule so workloads can land on CPs.
  if [ "${KUBEOPS_UNTAINT_CONTROL_PLANES:-0}" != "1" ]; then
    echo "untaint_control_planes=off — keeping control-plane NoSchedule taints"
    return 0
  fi
  local n
  echo "untaint_control_planes=on — removing control-plane NoSchedule taints"
  for n in $(kubectl get nodes -l node-role.kubernetes.io/control-plane -o jsonpath='{.items[*].metadata.name}' 2>/dev/null); do
    kubectl taint node "$n" node-role.kubernetes.io/control-plane:NoSchedule- >/dev/null 2>&1 || true
  done
}

patch_operator_tolerations_and_images() {
  local ver="$1"
  local ns dep img
  # Prefer localhost/ refs (matches podman load on FCOS/CRI-O)
  kubectl -n "$CONSOLE_NS" set image "deploy/kubeops-console" "manager=localhost/kubeops-console:${ver}" >/dev/null 2>&1 || true
  kubectl -n "$AUTH_NS" set image "deploy/kubeops-authentication" "manager=localhost/kubeops-authentication:${ver}" >/dev/null 2>&1 || true
  if [ -f "$PLATFORM/operator/config/addons/controllers.list" ]; then
    while read -r id cmd img deploy component ns || [ -n "${id:-}" ]; do
      [ -z "${id:-}" ] && continue
      case "$id" in \#*) continue ;; esac
      ns="${ns:-$ADDON_NS}"
      kubectl -n "$ns" set image "deploy/${deploy}" "manager=localhost/${img}:${ver}" >/dev/null 2>&1 || true
    done <"$PLATFORM/operator/config/addons/controllers.list"
  fi
  for ns_dep in \
    "${CONSOLE_NS}/kubeops-console" \
    "${AUTH_NS}/kubeops-authentication"
  do
    ns=${ns_dep%/*}
    dep=${ns_dep#*/}
    kubectl -n "$ns" patch deploy "$dep" --type=strategic -p '{"spec":{"template":{"spec":{"tolerations":[{"key":"node-role.kubernetes.io/control-plane","operator":"Exists","effect":"NoSchedule"}]}}}}' >/dev/null 2>&1 || true
  done
  if [ -f "$PLATFORM/operator/config/addons/controllers.list" ]; then
    while read -r id cmd img deploy component ns || [ -n "${id:-}" ]; do
      [ -z "${id:-}" ] && continue
      case "$id" in \#*) continue ;; esac
      ns="${ns:-$ADDON_NS}"
      kubectl -n "$ns" patch deploy "$deploy" --type=strategic -p '{"spec":{"template":{"spec":{"tolerations":[{"key":"node-role.kubernetes.io/control-plane","operator":"Exists","effect":"NoSchedule"}]}}}}' >/dev/null 2>&1 || true
    done <"$PLATFORM/operator/config/addons/controllers.list"
  fi
}

# ── All CPs: preload images early (does not require full cluster) ───────────
# Secondaries exit after preload; primary continues to gated deploy.
clear_crio_default_cni0
if [ ! -f "$IMAGES_MARKER" ]; then
  if [ "$KUBEOPS_BOOTSTRAP" = "primary" ]; then
    kubeops_progress platform 90 "kubeops-platform: preloading images on primary"
  fi
  # Wait until this node has finished bootstrap so CRI-O is up
  for _ in $(seq 1 60); do
    [ -f /var/lib/k8s-bootstrapped ] && break
    sleep 10
  done
  load_platform_images || echo "WARNING: image preload incomplete on $(hostname)"
fi

if [ "$KUBEOPS_BOOTSTRAP" != "primary" ]; then
  echo "secondary/worker CP: image preload done — primary will deploy after all CPs Ready"
  exit 0
fi

if [ -f "$MARKER" ]; then
  echo "already installed"
  exit 0
fi

# ── Primary only: wait for full CP set, then deploy ─────────────────────────
clear_crio_default_cni0
kubeops_progress platform 90 "kubeops-platform: waiting for API"
wait_api
kubeops_progress platform 91 "kubeops-platform: waiting for all control-planes Ready"
wait_all_control_planes_ready

# Give secondaries a moment to finish image preload after Ready
sleep 15
load_platform_images || true
clear_crio_default_cni0

untaint_control_planes_for_workloads

command -v kubectl >/dev/null || { echo "kubectl missing"; exit 1; }
extract_bundle || { kubeops_progress failed 0 "kubeops-platform: bundle extract failed"; exit 1; }

CONSOLE_NS=kubeops-console
AUTH_NS=kubeops-authentication
ADDON_NS=kubeops-addon-controller
WAIT_TIMEOUT="${WAIT_TIMEOUT:-600}"

kubeops_progress platform 96 "kubeops-platform: applying operators (all CPs Ready)"
kubectl apply -f "$PLATFORM/operator/config/crd/"
kubectl delete ns kube-dashboard-system kubernetes-dashboard kube-oidc --ignore-not-found=true --wait=false >/dev/null 2>&1 || true
kubectl delete clusterrolebinding console-operator oidc-operator kubeops-console kubeops-authentication --ignore-not-found=true >/dev/null 2>&1 || true
kubectl apply -f "$PLATFORM/operator/config/rbac/role.yaml"
kubectl apply -f "$PLATFORM/operator/config/rbac/addon-namespace.yaml"
if [ -d "$PLATFORM/operator/config/rbac/addons" ]; then
  kubectl apply -f "$PLATFORM/operator/config/rbac/addons/"
fi
if [ -d "$PLATFORM/operator/config/manager/addons" ]; then
  kubectl apply -f "$PLATFORM/operator/config/manager/addons/"
fi
kubectl apply -f "$PLATFORM/operator/config/manager/operators.yaml"

patch_operator_tolerations_and_images "$VERSION"

kubectl -n "$CONSOLE_NS" rollout status "deploy/kubeops-console" --timeout="${WAIT_TIMEOUT}s" || true
kubectl -n "$AUTH_NS" rollout status "deploy/kubeops-authentication" --timeout="${WAIT_TIMEOUT}s" || true

kubectl apply -f "$PLATFORM/operator/config/samples/operators.yaml"

AUTH_MODE="${KUBEOPS_PLATFORM_AUTH_MODE:-oidc}"
if [ "$AUTH_MODE" = "oidc" ]; then
  kubectl apply -f "$PLATFORM/operator/config/samples/clusteroidc.yaml"
  for i in $(seq 1 40); do
    if kubectl -n "$CONSOLE_NS" get secret oauth2-proxy-oidc >/dev/null 2>&1; then
      break
    fi
    sleep 5
  done
  kubectl apply -f "$PLATFORM/operator/config/samples/kubedashboard_oidc.yaml"
else
  kubectl apply -f "$PLATFORM/operator/config/samples/kubedashboard_secret.yaml"
fi

# Best-effort: fix short image names on console workloads after operator creates them
for i in $(seq 1 30); do
  if kubectl -n "$CONSOLE_NS" get deploy kube-dashboard >/dev/null 2>&1; then
    kubectl -n "$CONSOLE_NS" set image deploy/kube-dashboard \
      proxy=docker.io/library/nginx:1.27-alpine \
      dashboard=docker.io/kubernetesui/dashboard:v2.7.0 \
      oauth2-proxy=quay.io/oauth2-proxy/oauth2-proxy:v7.7.1 >/dev/null 2>&1 || true
    break
  fi
  sleep 5
done
if kubectl -n "$CONSOLE_NS" get deploy dashboard-metrics-scraper >/dev/null 2>&1; then
  cn=$(kubectl -n "$CONSOLE_NS" get deploy dashboard-metrics-scraper -o jsonpath='{.spec.template.spec.containers[0].name}')
  kubectl -n "$CONSOLE_NS" set image "deploy/dashboard-metrics-scraper" \
    "${cn}=docker.io/kubernetesui/metrics-scraper:v1.0.8" >/dev/null 2>&1 || true
fi

kubeops_progress platform 98 "kubeops-platform: waiting for KubeDashboard Ready"
for i in $(seq 1 60); do
  phase=$(kubectl get kubedashboard kube-dashboard -o jsonpath='{.status.phase}' 2>/dev/null || true)
  if [ "$phase" = "Ready" ]; then
    break
  fi
  sleep 5
done

NODE_IP=$(kubectl get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}' 2>/dev/null || true)
URL=$(kubectl get kubedashboard kube-dashboard -o jsonpath='{.status.url}' 2>/dev/null || true)
[ -z "$URL" ] && [ -n "$NODE_IP" ] && URL="https://${NODE_IP}:30443/"

touch "$MARKER"
chmod 644 "$MARKER"
export KUBEOPS_PROGRESS_CONDITIONS='{"platform":true}'
kubeops_progress ready 100 "kubeops-platform installed after all CPs Ready${URL:+ — $URL}"
echo "kubeops-platform install complete"
echo "console: ${URL:-unknown}"
echo "kubeadmin password: kubectl -n ${AUTH_NS} get secret kubeadmin-oidc-bootstrap -o jsonpath='{.data.password}' | base64 -d; echo"
