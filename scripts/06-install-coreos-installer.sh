#!/bin/bash
# Install coreos-installer on the KubeOps host (needed for ISO Creation).
# Prefer cargo on Ubuntu; Fedora can use dnf install coreos-installer.
set -euo pipefail

if command -v coreos-installer >/dev/null 2>&1; then
  coreos-installer --version
  exit 0
fi

if command -v dnf >/dev/null 2>&1; then
  dnf install -y coreos-installer
  coreos-installer --version
  exit 0
fi

export PATH="${HOME}/.cargo/bin:${PATH}"
if ! command -v cargo >/dev/null 2>&1; then
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
  # shellcheck disable=SC1091
  source "${HOME}/.cargo/env"
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y pkg-config libssl-dev libzstd-dev build-essential

cargo install coreos-installer --locked
install -m 0755 "${HOME}/.cargo/bin/coreos-installer" /usr/local/bin/coreos-installer
coreos-installer --version
echo "Set KUBEOPS_COREOS_INSTALLER=/usr/local/bin/coreos-installer if needed."
