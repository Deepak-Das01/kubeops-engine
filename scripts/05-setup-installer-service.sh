#!/bin/bash
# One-shot: venv + pip install -e . + PATH links + systemd service on :8787
# Usage: sudo /root/kubeops-engine/scripts/05-setup-installer-service.sh
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "run as root: sudo $0" >&2
  exit 1
fi

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# systemd cannot follow user_home_t venv symlinks on enforcing hosts.
# Only stage application files. Keep secrets, artifacts and outputs in place.
RUNTIME=/opt/kubeops-engine
if [[ "$(realpath "$ROOT")" != "$RUNTIME" ]]; then
  echo "==> staging installer in $RUNTIME"
  for dir in "$RUNTIME" "$RUNTIME/installer" "$RUNTIME/installer/kubeops_installer" "$RUNTIME/installer/static"; do
    if [[ -L "$dir" || ( -e "$dir" && "$(stat -c %u "$dir")" != 0 ) ]]; then
      echo "error: require a root-owned directory at $dir (no symlinks)" >&2
      exit 1
    fi
    install -d -m 0755 "$dir"
  done
  install -m 0644 "$ROOT"/{VERSION,README.md} "$RUNTIME/"
  install -m 0644 "$ROOT"/installer/{requirements.txt,pyproject.toml} "$RUNTIME/installer/"
  install -m 0644 "$ROOT"/installer/kubeops_installer/*.py "$RUNTIME/installer/kubeops_installer/"
  install -m 0755 "$ROOT"/installer/kubeops_installer/*.sh "$RUNTIME/installer/kubeops_installer/"
  install -m 0644 "$ROOT"/installer/static/*.{js,html,css} "$RUNTIME/installer/static/"
fi
INSTALLER_DIR="$RUNTIME/installer"
VENV="${INSTALLER_DIR}/.venv"
VENV_PY="${VENV}/bin/python"
VENV_PIP="${VENV}/bin/pip"

# kubeops-installer requires-python >= 3.10 (RHEL 9 system python3 is often 3.9)
pick_python() {
  local cand
  for cand in python3.12 python3.11 python3.10 python3; do
    if command -v "${cand}" >/dev/null 2>&1 \
      && "${cand}" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
      echo "${cand}"
      return 0
    fi
  done
  return 1
}

PYTHON_BIN="$(pick_python || true)"
if [[ -z "${PYTHON_BIN}" ]]; then
  echo "error: need Python >= 3.10 (on RHEL 9: dnf install -y python3.12)" >&2
  exit 1
fi

echo "==> creating/updating venv at ${VENV} (with ${PYTHON_BIN}: $(${PYTHON_BIN} --version 2>&1))"
# Recreate when missing or when existing venv is too old (e.g. leftover 3.9 on RHEL)
need_recreate=0
if [[ ! -x "${VENV_PY}" ]]; then
  need_recreate=1
elif ! "${VENV_PY}" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "==> existing venv Python is < 3.10 — recreating"
  need_recreate=1
fi
if [[ "${need_recreate}" -eq 1 ]]; then
  rm -rf "${VENV}"
  "${PYTHON_BIN}" -m venv "${VENV}"
fi
"${VENV_PIP}" install -U pip setuptools wheel
"${VENV_PIP}" install -e "${INSTALLER_DIR}"

if command -v restorecon >/dev/null; then
  restorecon "$RUNTIME" "$INSTALLER_DIR"
  restorecon -R "$VENV" "$INSTALLER_DIR/kubeops_installer" "$INSTALLER_DIR/static"
fi

echo "==> linking CLIs into /usr/local/bin"
ln -sfn "${VENV}/bin/kubeops-install" /usr/local/bin/kubeops-install
ln -sfn "${VENV}/bin/kubeops-ignition" /usr/local/bin/kubeops-ignition

echo "==> installing systemd service (kubeops-install install)"
# Prefer stable token if already exported
export KUBEOPS_API_TOKEN="${KUBEOPS_API_TOKEN:-}"
/usr/local/bin/kubeops-install install

echo
echo "==> done"
echo "  sudo /usr/local/bin/kubeops-install status"
echo "  kubeops-install version"
echo "  GUI: http://127.0.0.1:8787/   (token in /etc/kubeops/installer.env)"
echo "  logs: journalctl -u kubeops-installer -f"
