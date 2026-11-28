#!/bin/bash
# Best-effort progress report to KubeOps Engine installer (control-plane only).
# Usage: report-progress.sh <phase> <percent> <detail...>
# Optional env:
#   KUBEOPS_PROGRESS_SOURCE      — payload source (default: guest-script)
#   KUBEOPS_PROGRESS_CONDITIONS  — JSON object for conditions, e.g. {"kubelet":true,...}
# Never fails the caller (exit 0 always).
set -u

phase="${1:-}"
percent="${2:-0}"
shift 2 2>/dev/null || true
detail="${*:-}"

if [ -z "$phase" ]; then
  exit 0
fi

# shellcheck disable=SC1091
if [ -f /etc/kubeops/cluster.env ]; then
  set -a
  # shellcheck source=/dev/null
  . /etc/kubeops/cluster.env
  set +a
fi

# CP-only telemetry
if [ "${KUBEOPS_ROLE:-}" != "control-plane" ]; then
  exit 0
fi

host="${KUBEOPS_HOSTNAME:-$(hostname -s 2>/dev/null || hostname || echo unknown)}"
token="${KUBEOPS_API_TOKEN:-}"
url="${KUBEOPS_PROGRESS_URL:-}"
source_name="${KUBEOPS_PROGRESS_SOURCE:-guest-script}"
conditions_json="${KUBEOPS_PROGRESS_CONDITIONS:-}"

if [ -z "$url" ] && [ -n "${KUBEOPS_JOIN_INFO_URL:-}" ]; then
  # .../api/cluster/join-info → .../api/cluster/nodes/<host>/progress
  base="${KUBEOPS_JOIN_INFO_URL%/api/cluster/join-info}"
  url="${base}/api/cluster/nodes/${host}/progress"
fi

if [ -z "$url" ]; then
  exit 0
fi

prepared=false
bootstrapped=false
platform_installed=false
[ -f /var/lib/k8s-node-prepared ] && prepared=true
[ -f /var/lib/k8s-bootstrapped ] && bootstrapped=true
[ -f /var/lib/kubeops-platform-installed ] && platform_installed=true

# Escape JSON strings lightly
json_escape() {
  printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr '\n' ' '
}

conditions_field=""
if [ -n "$conditions_json" ]; then
  conditions_field=",
  \"conditions\": ${conditions_json}"
fi

payload=$(cat <<EOF
{
  "hostname": "$(json_escape "$host")",
  "role": "control-plane",
  "bootstrap": "$(json_escape "${KUBEOPS_BOOTSTRAP:-}")",
  "ip": "$(json_escape "${KUBEOPS_ADVERTISE_IP:-}")",
  "phase": "$(json_escape "$phase")",
  "percent": ${percent:-0},
  "detail": "$(json_escape "$detail")",
  "markers": {"prepared": ${prepared}, "bootstrapped": ${bootstrapped}, "platform_installed": ${platform_installed}},
  "source": "$(json_escape "$source_name")"${conditions_field}
}
EOF
)

hdr=()
if [ -n "$token" ]; then
  hdr=(-H "Authorization: Bearer ${token}")
fi

curl -fsS --connect-timeout 3 --max-time 8 -X PUT \
  -H "Content-Type: application/json" \
  "${hdr[@]}" \
  -d "$payload" \
  "$url" >/dev/null 2>&1 || true

exit 0
