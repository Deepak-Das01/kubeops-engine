#!/bin/bash
# Zero-touch kubeadm bootstrap after prepare-k8s-node.sh (KubeOps Engine)
set -euo pipefail

MARKER=/var/lib/k8s-bootstrapped
ENV_FILE=/etc/kubeops/cluster.env
LOG=/var/log/kubeops-bootstrap.log
FLEX_OLD=/usr/libexec/kubernetes/kubelet-plugins/volume/exec
FLEX_NEW=/var/lib/kubelet/volumeplugins
CRI_DEFAULT=unix:///var/run/crio/crio.sock

exec >>"$LOG" 2>&1
echo "=== kubeops bootstrap $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="

if [ -f "$MARKER" ]; then
  echo "already bootstrapped"
  exit 0
fi

if [ ! -f "$ENV_FILE" ]; then
  echo "missing $ENV_FILE — auto-bootstrap disabled"
  exit 0
fi

# shellcheck disable=SC1090
set -a
# shellcheck source=/dev/null
. "$ENV_FILE"
set +a

: "${KUBEOPS_AUTO_BOOTSTRAP:=1}"
: "${KUBEOPS_ROLE:=worker}"
: "${KUBEOPS_BOOTSTRAP:=secondary}"
: "${KUBEOPS_ADVERTISE_IP:=}"
: "${KUBEOPS_CONTROL_PLANE_ENDPOINT:=}"
: "${KUBEOPS_POD_CIDR:=192.168.0.0/16}"
: "${KUBEOPS_CNI:=calico}"
: "${KUBEOPS_CNI_NAMESPACE:=kubeops-cni}"
: "${KUBEOPS_DNS_NAMESPACE:=kubeops-dns}"
: "${KUBEOPS_K8S_VERSION:=v1.31.4}"
: "${KUBEOPS_JOIN_INFO_URL:=}"
: "${KUBEOPS_API_TOKEN:=}"
: "${KUBEOPS_BOOTSTRAP_TOKEN:=}"
: "${KUBEOPS_CERTIFICATE_KEY:=}"
: "${KUBEOPS_BOOTSTRAP_TOKEN_TTL:=24h}"
: "${KUBEOPS_CRI_SOCKET:=$CRI_DEFAULT}"
: "${KUBEOPS_ARTIFACT_BASE:=}"
: "${KUBEOPS_ARTIFACT_CHECKSUMS:=}"
: "${KUBEOPS_REQUIRE_JOIN_CA_HASH:=1}"
: "${KUBEOPS_CALICO_MANIFEST:=}"
: "${KUBEOPS_FLANNEL_MANIFEST:=}"

# Proper curl header array (do NOT word-split via $(...) — Bearer value has spaces)
AUTH_CURL=()
if [ -n "$KUBEOPS_API_TOKEN" ]; then
  AUTH_CURL=(-H "Authorization: Bearer ${KUBEOPS_API_TOKEN}")
fi

if [ -z "$KUBEOPS_CALICO_MANIFEST" ]; then
  if [ -n "$KUBEOPS_ARTIFACT_BASE" ]; then
    KUBEOPS_CALICO_MANIFEST="${KUBEOPS_ARTIFACT_BASE%/}/calico-v3.29.1.yaml"
  else
    KUBEOPS_CALICO_MANIFEST="https://raw.githubusercontent.com/projectcalico/calico/v3.29.1/manifests/calico.yaml"
  fi
fi
if [ -z "$KUBEOPS_FLANNEL_MANIFEST" ]; then
  if [ -n "$KUBEOPS_ARTIFACT_BASE" ]; then
    KUBEOPS_FLANNEL_MANIFEST="${KUBEOPS_ARTIFACT_BASE%/}/kube-flannel-v0.26.1.yml"
  else
    KUBEOPS_FLANNEL_MANIFEST="https://github.com/flannel-io/flannel/releases/download/v0.26.1/kube-flannel.yml"
  fi
fi

if [ "$KUBEOPS_AUTO_BOOTSTRAP" != "1" ]; then
  echo "KUBEOPS_AUTO_BOOTSTRAP!=1 — skipping"
  exit 0
fi

export PATH=/usr/local/bin:/usr/local/sbin:$PATH

kubeops_progress() {
  if [ -x /usr/local/bin/report-progress.sh ]; then
    /usr/local/bin/report-progress.sh "$@" || true
  fi
}

remove_legacy_telemetry_static_pod() {
  # Progress is systemd-only — purge any leftover static-pod manifests
  rm -f /etc/kubernetes/manifests/kubeops-telemetry.yaml \
        /etc/kubernetes/manifests/kubeops-progress.yaml 2>/dev/null || true
}

kubeops_progress preparing 48 "bootstrap waiting for prepare marker"

ensure_crio_watchdog_off() {
  mkdir -p /etc/systemd/system/crio.service.d
  cat > /etc/systemd/system/crio.service.d/10-nowatchdog.conf <<'EOF'
[Service]
WatchdogSec=0
EOF
}

# Durable guard: CRI-O package may reinstall 100-crio-bridge.conflist (cni0/10.85).
# That races Flannel/Calico which also use bridge name cni0 for the pod CIDR.
ensure_crio_no_default_cni0_unit() {
  mkdir -p /etc/systemd/system/crio.service.d
  cat > /etc/systemd/system/crio.service.d/20-no-default-cni0.conf <<'EOF'
[Service]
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

wait_crio() {
  ensure_crio_watchdog_off
  ensure_crio_no_default_cni0_unit
  systemctl daemon-reload || true
  local i
  for i in $(seq 1 180); do
    clear_crio_default_cni0
    if systemctl is-active --quiet crio && [ -S /var/run/crio/crio.sock ]; then
      if crictl version >/dev/null 2>&1; then
        return 0
      fi
      # socket present even if crictl briefly fails
      return 0
    fi
    echo "crio not ready — restart ($i)"
    systemctl restart crio || true
    sleep 3
  done
  echo "CRI-O not ready"
  return 1
}

wait_prepared() {
  local i
  for i in $(seq 1 180); do
    if [ -f /var/lib/k8s-node-prepared ] && command -v kubeadm >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  echo "node prepare not finished"
  return 1
}

detect_ip() {
  if [ -n "$KUBEOPS_ADVERTISE_IP" ]; then
    echo "$KUBEOPS_ADVERTISE_IP"
    return
  fi
  ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}' \
    || hostname -I | awk '{print $1}'
}

patch_flexvolume() {
  mkdir -p "$FLEX_NEW"
  local f=/etc/kubernetes/manifests/kube-controller-manager.yaml
  if [ -f "$f" ] && grep -q "$FLEX_OLD" "$f" 2>/dev/null; then
    # Keep the manifest on its original filesystem and refresh the static pod.
    sed -i "s#${FLEX_OLD}#${FLEX_NEW}#g" "$f"
    chmod 600 "$f"
    if command -v restorecon >/dev/null; then restorecon "$f"; fi
    systemctl restart kubelet
    echo "patched flexvolume path in controller-manager"
  fi
}

ca_cert_hash() {
  openssl x509 -pubkey -in /etc/kubernetes/pki/ca.crt 2>/dev/null \
    | openssl rsa -pubin -outform der 2>/dev/null \
    | openssl dgst -sha256 -hex 2>/dev/null \
    | awk '{print $2}'
}

publish_join_info() {
  local endpoint="$1" token="$2" cert_key="$3" ca_hash="$4"
  local payload
  payload=$(cat <<JSON
{"control_plane_endpoint":"${endpoint}","token":"${token}","certificate_key":"${cert_key}","ca_cert_hash":"sha256:${ca_hash}","k8s_version":"${KUBEOPS_K8S_VERSION}","published_at":"$(date -u +%Y-%m-%dT%H:%M:%SZ)"}
JSON
)
  mkdir -p /etc/kubernetes/kubeops
  printf '%s\n' "$payload" > /etc/kubernetes/kubeops/join-info.json
  chmod 600 /etc/kubernetes/kubeops/join-info.json

  if [ -n "$KUBEOPS_JOIN_INFO_URL" ]; then
    local i
    for i in $(seq 1 60); do
      if curl -fsS -X PUT -H 'Content-Type: application/json' \
        "${AUTH_CURL[@]}" \
        --data "$payload" "$KUBEOPS_JOIN_INFO_URL"; then
        echo "published join-info to $KUBEOPS_JOIN_INFO_URL"
        return 0
      fi
      echo "join-info publish retry $i..."
      sleep 5
    done
    echo "ERROR: failed to publish join-info"
    return 1
  fi
}

fetch_join_info() {
  local out=/tmp/kubeops-join-info.json
  if [ -z "$KUBEOPS_JOIN_INFO_URL" ]; then
    return 1
  fi
  if curl -fsS "${AUTH_CURL[@]}" "$KUBEOPS_JOIN_INFO_URL" -o "$out"; then
    chmod 600 "$out"
    cat "$out"
    return 0
  fi
  rm -f "$out"
  return 1
}

wait_join_info() {
  local i body
  for i in $(seq 1 360); do
    if body=$(fetch_join_info); then
      echo "$body"
      return 0
    fi
    # Production: no CA-skip fallback — only authenticated join-info with ca hash
    echo "waiting for authenticated join-info ($i)..."
    sleep 5
  done
  echo "timed out waiting for join-info"
  return 1
}

json_field() {
  local key="$1" file="$2"
  sed -n "s/.*\"${key}\"[[:space:]]*:[[:space:]]*\"\\([^\"]*\\)\".*/\\1/p" "$file" | head -1
}

curl_retry() {
  local dest="$1"; shift
  local url attempt
  for url in "$@"; do
    [ -n "$url" ] || continue
    for attempt in 1 2 3 4 5; do
      if curl -fL --connect-timeout 15 --max-time 300 --retry 2 \
        "${AUTH_CURL[@]}" -o "${dest}.partial" "$url"; then
        mv -f "${dest}.partial" "$dest"
        return 0
      fi
      rm -f "${dest}.partial"
      sleep $((attempt * 2))
    done
  done
  return 1
}

install_cni() {
  export KUBECONFIG=/etc/kubernetes/admin.conf
  local i
  local cni_ns="${KUBEOPS_CNI_NAMESPACE:-kubeops-cni}"
  # Ensure CRI-O default cni0/10.85 is gone before Flannel/Calico claim cni0
  clear_crio_default_cni0
  for i in $(seq 1 60); do
    if kubectl get --raw=/readyz >/dev/null 2>&1; then
      break
    fi
    sleep 3
  done

  # Dedicated CNI namespace (not kube-system). Privileged PSA is required for
  # Calico/Flannel node agents; tighten with default-deny NetworkPolicy below.
  kubectl apply -f - <<EOF
apiVersion: v1
kind: Namespace
metadata:
  name: ${cni_ns}
  labels:
    name: ${cni_ns}
    pod-security.kubernetes.io/enforce: privileged
    pod-security.kubernetes.io/audit: privileged
    pod-security.kubernetes.io/warn: privileged
    kubeops.engine/component: cni
EOF
  kubectl apply -f - <<EOF
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-ingress
  namespace: ${cni_ns}
spec:
  podSelector: {}
  policyTypes:
  - Ingress
EOF

  case "$KUBEOPS_CNI" in
    calico)
      curl_retry /tmp/calico.yaml "$KUBEOPS_CALICO_MANIFEST" \
        "https://raw.githubusercontent.com/projectcalico/calico/v3.29.1/manifests/calico.yaml"
      sed -i 's|# - name: CALICO_IPV4POOL_CIDR|- name: CALICO_IPV4POOL_CIDR|' /tmp/calico.yaml
      sed -i "s|#   value: \"192.168.0.0/16\"|  value: \"${KUBEOPS_POD_CIDR}\"|" /tmp/calico.yaml
      # Stock manifest targets kube-system — retarget to kubeops-cni
      sed -i "s#namespace: kube-system#namespace: ${cni_ns}#g" /tmp/calico.yaml
      kubectl apply -f /tmp/calico.yaml
      ;;
    flannel)
      curl_retry /tmp/kube-flannel.yml "$KUBEOPS_FLANNEL_MANIFEST" \
        "https://github.com/flannel-io/flannel/releases/download/v0.26.1/kube-flannel.yml"
      if [ "$KUBEOPS_POD_CIDR" != "10.244.0.0/16" ]; then
        sed -i "s#10.244.0.0/16#${KUBEOPS_POD_CIDR}#g" /tmp/kube-flannel.yml
      fi
      # Stock flannel uses kube-flannel — retarget to kubeops-cni
      sed -i "s#name: kube-flannel#name: ${cni_ns}#g" /tmp/kube-flannel.yml
      sed -i "s#namespace: kube-flannel#namespace: ${cni_ns}#g" /tmp/kube-flannel.yml
      kubectl apply -f /tmp/kube-flannel.yml
      ;;
    *)
      echo "unknown CNI: $KUBEOPS_CNI"
      return 1
      ;;
  esac
  echo "CNI ${KUBEOPS_CNI} applied in namespace ${cni_ns}"
}

# Rewrite namespaced fields and drop status/metadata noise for kubectl apply
_k8s_renamespace_yaml() {
  local to_ns="$1"
  awk -v to="$to_ns" '
    BEGIN { skip=0 }
    /^status:/ { skip=1; next }
    skip==1 {
      if ($0 ~ /^[^ \t]/) { skip=0 } else { next }
    }
    /^  managedFields:/ { skip=2; next }
    skip==2 {
      if ($0 ~ /^  [^ ]/ && $0 !~ /^  managedFields:/) { skip=0 }
      else if ($0 ~ /^[^ ]/) { skip=0 }
      else { next }
    }
    /^  resourceVersion:/ { next }
    /^  uid:/ { next }
    /^  creationTimestamp:/ { next }
    /^  generation:/ { next }
    /^  selfLink:/ { next }
    /^[[:space:]]*namespace:[[:space:]]*/ {
      sub(/namespace:[[:space:]]*.*/, "namespace: " to)
    }
    { print }
  '
}

relocate_coredns() {
  export KUBECONFIG=/etc/kubernetes/admin.conf
  local dns_ns="${KUBEOPS_DNS_NAMESPACE:-kubeops-dns}"
  local cluster_ip
  local i

  if ! kubectl get deploy coredns -n kube-system >/dev/null 2>&1; then
    echo "coredns not in kube-system — nothing to relocate"
    return 0
  fi

  echo "relocating CoreDNS kube-system → ${dns_ns}"
  kubectl apply -f - <<EOF
apiVersion: v1
kind: Namespace
metadata:
  name: ${dns_ns}
  labels:
    name: ${dns_ns}
    kubernetes.io/metadata.name: ${dns_ns}
EOF

  cluster_ip=$(kubectl get svc kube-dns -n kube-system -o jsonpath='{.spec.clusterIP}')
  echo "preserving kube-dns ClusterIP=${cluster_ip}"

  kubectl get sa coredns -n kube-system -o yaml \
    | _k8s_renamespace_yaml "$dns_ns" | kubectl apply -f -
  kubectl get cm coredns -n kube-system -o yaml \
    | _k8s_renamespace_yaml "$dns_ns" | kubectl apply -f -

  kubectl patch clusterrolebinding system:coredns --type=json \
    -p="[{\"op\":\"replace\",\"path\":\"/subjects/0/namespace\",\"value\":\"${dns_ns}\"}]"

  kubectl get deploy coredns -n kube-system -o yaml \
    | _k8s_renamespace_yaml "$dns_ns" | kubectl apply -f -

  # Wait for new Deployment to be available BEFORE cutting over the Service
  for i in $(seq 1 90); do
    ready=$(kubectl get deploy coredns -n "$dns_ns" -o jsonpath='{.status.availableReplicas}' 2>/dev/null || echo 0)
    if [ "${ready:-0}" -ge 1 ]; then
      break
    fi
    sleep 2
  done
  ready=$(kubectl get deploy coredns -n "$dns_ns" -o jsonpath='{.status.availableReplicas}' 2>/dev/null || echo 0)
  if [ "${ready:-0}" -lt 1 ]; then
    echo "ERROR: CoreDNS Deployment in ${dns_ns} not Ready — aborting Service cutover"
    return 1
  fi

  # Atomic-ish cutover: delete old Service then recreate with same ClusterIP
  kubectl get svc kube-dns -n kube-system -o yaml \
    | _k8s_renamespace_yaml "$dns_ns" > /tmp/kubeops-kube-dns-svc.yaml
  chmod 600 /tmp/kubeops-kube-dns-svc.yaml
  kubectl delete svc kube-dns -n kube-system --wait=true
  if ! kubectl apply -f /tmp/kubeops-kube-dns-svc.yaml; then
    kubectl apply -f - <<EOF
apiVersion: v1
kind: Service
metadata:
  name: kube-dns
  namespace: ${dns_ns}
  labels:
    k8s-app: kube-dns
    kubernetes.io/cluster-service: "true"
    kubernetes.io/name: "KubeDNS"
spec:
  clusterIP: ${cluster_ip}
  selector:
    k8s-app: kube-dns
  ports:
  - name: dns
    port: 53
    protocol: UDP
    targetPort: 53
  - name: dns-tcp
    port: 53
    protocol: TCP
    targetPort: 53
  - name: metrics
    port: 9153
    protocol: TCP
    targetPort: 9153
EOF
  fi

  if ! kubectl get svc kube-dns -n "$dns_ns" >/dev/null 2>&1; then
    echo "ERROR: kube-dns Service missing in ${dns_ns} after cutover"
    return 1
  fi

  kubectl delete deploy coredns -n kube-system --wait=false || true
  kubectl delete cm coredns -n kube-system --wait=false || true
  kubectl delete sa coredns -n kube-system --wait=false || true
  rm -f /tmp/kubeops-kube-dns-svc.yaml

  echo "CoreDNS relocated to namespace ${dns_ns} (ClusterIP ${cluster_ip})"
  return 0
}

pull_images() {
  wait_crio
  local attempt
  for attempt in 1 2 3 4 5; do
    if kubeadm config images pull \
      --kubernetes-version="$KUBEOPS_K8S_VERSION" \
      --cri-socket="$KUBEOPS_CRI_SOCKET"; then
      return 0
    fi
    echo "image pull failed ($attempt) — ensuring crio"
    wait_crio || true
    sleep $((attempt * 5))
  done
  echo "WARNING: image pull did not fully succeed; kubeadm may still work if cached"
  return 0
}

bootstrap_primary() {
  local ip endpoint
  ip=$(detect_ip)
  endpoint="${KUBEOPS_CONTROL_PLANE_ENDPOINT}"
  if [ -z "$endpoint" ]; then
    endpoint="${ip}:6443"
  fi
  echo "primary init advertise=${ip} endpoint=${endpoint}"
  kubeops_progress init 55 "primary kubeadm init starting"

  mkdir -p /var/lib/kubelet/volumeplugins /root/.kube
  clear_crio_default_cni0
  if [ -s /etc/kubernetes/admin.conf ] && [ -s /etc/kubernetes/manifests/kube-apiserver.yaml ]; then
    echo "Resuming primary bootstrap without resetting the existing control plane"
  elif [ -e /etc/kubernetes/admin.conf ] || [ -e /etc/kubernetes/manifests/kube-apiserver.yaml ] || [ -d /var/lib/etcd/member ]; then
    kubeops_progress failed 0 "Incomplete control plane detected, preserving existing data"
    return 1
  else
    pull_images

    local init_args=(
      init
      --kubernetes-version="$KUBEOPS_K8S_VERSION"
      --control-plane-endpoint="$endpoint"
      --apiserver-advertise-address="$ip"
      --pod-network-cidr="$KUBEOPS_POD_CIDR"
      --cri-socket="$KUBEOPS_CRI_SOCKET"
      --upload-certs
    )
    if [ -n "$KUBEOPS_BOOTSTRAP_TOKEN" ]; then
      init_args+=(--token="$KUBEOPS_BOOTSTRAP_TOKEN" --token-ttl="${KUBEOPS_BOOTSTRAP_TOKEN_TTL:-24h}")
    fi
    if [ -n "$KUBEOPS_CERTIFICATE_KEY" ]; then
      init_args+=(--certificate-key="$KUBEOPS_CERTIFICATE_KEY")
    fi

    wait_crio
    if ! kubeadm "${init_args[@]}"; then
      kubeops_progress failed 0 "kubeadm init failed, preserving existing data"
      return 1
    fi
  fi

  patch_flexvolume
  mkdir -p /var/lib/kubelet/volumeplugins

  mkdir -p /root/.kube
  cp /etc/kubernetes/admin.conf /root/.kube/config
  if [[ "$endpoint" == *:* ]]; then
    sed -i "s#server: https://.*:6443#server: https://${endpoint}#" /etc/kubernetes/admin.conf /root/.kube/config || true
  fi

  remove_legacy_telemetry_static_pod

  kubeops_progress cni 70 "installing CNI into kubeops-cni"
  install_cni
  clear_crio_default_cni0
  kubeops_progress dns 80 "relocating CoreDNS to kubeops-dns"
  relocate_coredns

  local token cert_key hash
  token="${KUBEOPS_BOOTSTRAP_TOKEN:-}"
  if [ -z "$token" ]; then
    token=$(kubeadm token create)
  fi
  cert_key="${KUBEOPS_CERTIFICATE_KEY:-}"
  if [ -z "$cert_key" ]; then
    cert_key=$(kubeadm init phase upload-certs --upload-certs 2>/dev/null | tail -1)
  else
    kubeadm init phase upload-certs --upload-certs --certificate-key "$cert_key" >/dev/null || true
  fi
  hash=$(ca_cert_hash)
  publish_join_info "$endpoint" "$token" "$cert_key" "$hash"
  kubeops_progress dns 90 "join-info published"
}

bootstrap_join() {
  local info_json info_file=/tmp/kubeops-join-info.json
  info_json=$(wait_join_info)
  printf '%s\n' "$info_json" > "$info_file"
  chmod 600 "$info_file"

  local endpoint token cert_key ca_hash ip attempt
  endpoint=$(json_field control_plane_endpoint "$info_file")
  token=$(json_field token "$info_file")
  cert_key=$(json_field certificate_key "$info_file")
  ca_hash=$(json_field ca_cert_hash "$info_file")
  ip=$(detect_ip)

  : "${endpoint:=$KUBEOPS_CONTROL_PLANE_ENDPOINT}"
  : "${token:=$KUBEOPS_BOOTSTRAP_TOKEN}"
  : "${cert_key:=$KUBEOPS_CERTIFICATE_KEY}"

  if [ -z "$endpoint" ] || [ -z "$token" ]; then
    echo "missing join endpoint/token"
    return 1
  fi

  mkdir -p /var/lib/kubelet/volumeplugins
  pull_images

  local join_args=(
    join "$endpoint"
    --token "$token"
    --cri-socket="$KUBEOPS_CRI_SOCKET"
    --apiserver-advertise-address="$ip"
  )

  if [ -z "$ca_hash" ]; then
    echo "ERROR: join-info missing ca_cert_hash (refusing unsafe CA skip)"
    return 1
  fi
  join_args+=(--discovery-token-ca-cert-hash "$ca_hash")

  if [ "$KUBEOPS_ROLE" = "control-plane" ]; then
    if [ -z "$cert_key" ]; then
      echo "control-plane join needs certificate_key from join-info"
      return 1
    fi
    join_args+=(--control-plane --certificate-key "$cert_key")
  fi

  echo "joining as ${KUBEOPS_ROLE} advertise=${ip} -> ${endpoint}"
  if [ "$KUBEOPS_ROLE" = "control-plane" ]; then
    kubeops_progress joining 55 "control-plane kubeadm join starting"
  fi
  clear_crio_default_cni0
  for attempt in 1 2 3 4 5; do
    wait_crio
    clear_crio_default_cni0
    if kubeadm "${join_args[@]}"; then
      break
    fi
    echo "kubeadm join failed ($attempt) — reset and retry"
    kubeops_progress joining $((55 + attempt)) "kubeadm join retry ${attempt}"
    kubeadm reset -f >/dev/null 2>&1 || true
    rm -rf /etc/cni/net.d/* 2>/dev/null || true
    clear_crio_default_cni0
    mkdir -p /var/lib/kubelet/volumeplugins
    sleep $((attempt * 5))
    if [ "$attempt" = "5" ]; then
      kubeops_progress failed 0 "kubeadm join exhausted retries"
      return 1
    fi
  done
  patch_flexvolume
  mkdir -p /var/lib/kubelet/volumeplugins
  if [ "$KUBEOPS_ROLE" = "control-plane" ]; then
    remove_legacy_telemetry_static_pod
    kubeops_progress dns 85 "control-plane join complete"
  fi
}

wait_prepared
kubeops_progress prepared 50 "prepare marker present — starting bootstrap"
wait_crio
clear_crio_default_cni0

case "$KUBEOPS_BOOTSTRAP" in
  primary)
    bootstrap_primary
    ;;
  secondary|worker)
    bootstrap_join
    ;;
  *)
    echo "unknown KUBEOPS_BOOTSTRAP=$KUBEOPS_BOOTSTRAP"
    exit 1
    ;;
esac

touch "$MARKER"
remove_legacy_telemetry_static_pod
if [ "${KUBEOPS_ROLE:-}" = "control-plane" ]; then
  if [ "${KUBEOPS_INSTALL_PLATFORM:-0}" = "1" ] || [ -f /etc/kubeops/install-platform ]; then
    # Hold under 100% so Monitor Host shows platform install as the final stretch
    kubeops_progress platform 88 "bootstrap complete — starting kubeops-platform"
    # Explicit start: path/WantedBy alone can miss if an earlier Requires=
    # dependency-failure cancelled the job before the marker existed.
    systemctl start kubeops-platform.service --no-block 2>/dev/null || true
  else
    kubeops_progress ready 95 "bootstrap complete — waiting for Node Ready"
  fi
fi
echo "bootstrap complete"
