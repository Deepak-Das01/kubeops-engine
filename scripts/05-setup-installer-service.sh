#!/bin/bash
# One-shot: venv + pip install -e . + PATH links + systemd service on :8787
# Usage: sudo /root/kubeops-engine/scripts/05-setup-installer-service.sh
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "run as root: sudo $0" >&2
  exit 1
fi

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
INSTALLER_DIR="${ROOT}/installer"
VENV="${INSTALLER_DIR}/.venv"
VENV_PY="${VENV}/bin/python"
VENV_PIP="${VENV}/bin/pip"

if ! command -v python3 >/dev/null 2>&1; then
  echo "error: python3 is required" >&2
  exit 1
fi

echo "==> creating/updating venv at ${VENV}"
python3 -m venv "${VENV}"
"${VENV_PIP}" install -U pip setuptools wheel
"${VENV_PIP}" install -e "${INSTALLER_DIR}"

echo "==> linking CLIs into /usr/local/bin"
ln -sfn "${VENV}/bin/kubeops-install" /usr/local/bin/kubeops-install
ln -sfn "${VENV}/bin/kubeops-ignition" /usr/local/bin/kubeops-ignition

echo "==> installing systemd service (kubeops-install install)"
# Prefer stable token if already exported
export KUBEOPS_API_TOKEN="${KUBEOPS_API_TOKEN:-}"
/usr/local/bin/kubeops-install install

echo
echo "==> done"
echo "  kubeops-install status"
echo "  kubeops-install version"
echo "  GUI: http://127.0.0.1:8787/   (token in /etc/kubeops/installer.env)"
echo "  logs: journalctl -u kubeops-installer -f"
