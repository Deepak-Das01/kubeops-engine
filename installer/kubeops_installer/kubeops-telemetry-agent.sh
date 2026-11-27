#!/bin/bash
# Gap-filler progress agent for control-plane nodes (systemd).
# Polls markers / unit state and reports when prepare/bootstrap hooks miss a beat.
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

# Once telemetry static pod manifest exists and bootstrapped, idle quietly
if [ -f /var/lib/k8s-bootstrapped ] && [ -f /etc/kubernetes/manifests/kubeops-telemetry.yaml ]; then
  exit 0
fi

if systemctl is-failed --quiet prepare-k8s-node.service 2>/dev/null; then
  "$REPORT" failed 0 "prepare-k8s-node.service failed"
  exit 0
fi
if systemctl is-failed --quiet kubeops-bootstrap.service 2>/dev/null; then
  "$REPORT" failed 0 "kubeops-bootstrap.service failed"
  exit 0
fi

if [ -f /var/lib/k8s-bootstrapped ]; then
  "$REPORT" dns 85 "Bootstrap marker present"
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
