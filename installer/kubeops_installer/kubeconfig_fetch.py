"""Fetch admin kubeconfig from the primary control-plane over SSH."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .generator import DEFAULT_OUTPUT
from .progress import (
    all_control_planes_node_ready,
    load_progress,
    primary_control_plane,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SSH_IDENTITY = _REPO_ROOT / "ssh" / "id_ed25519"
_CLUSTER_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


class KubeconfigError(Exception):
    """Raised when kubeconfig cannot be served yet or fetch fails."""


def ssh_identity() -> Path:
    """Resolve private key for fetching admin.conf from the primary CP.

    Order: ``KUBEOPS_SSH_IDENTITY`` → repo ``ssh/id_ed25519`` → host
    ``~/.ssh/id_ed25519`` → ``~/.ssh/id_rsa``. Returns the first path that
    exists as a file; if none exist, returns the preferred default so the
    caller can raise a clear error.
    """
    env = (os.environ.get("KUBEOPS_SSH_IDENTITY") or "").strip()
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env).expanduser())
    candidates.append(DEFAULT_SSH_IDENTITY)
    home = Path.home()
    candidates.extend(
        [
            home / ".ssh" / "id_ed25519",
            home / ".ssh" / "id_rsa",
        ]
    )
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in seen:
            continue
        seen.add(resolved)
        if path.is_file():
            return path
    return Path(env).expanduser() if env else DEFAULT_SSH_IDENTITY


def resolve_cluster_name() -> str:
    """Best-effort cluster name from the newest generate dir's cluster.json."""
    root = Path(DEFAULT_OUTPUT)
    if not root.is_dir():
        return "cluster"
    dirs = sorted(
        [d for d in root.iterdir() if d.is_dir()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for d in dirs:
        cj = d / "cluster.json"
        if not cj.is_file():
            continue
        try:
            name = json.loads(cj.read_text(encoding="utf-8")).get("cluster_name")
        except (OSError, json.JSONDecodeError, TypeError):
            continue
        if isinstance(name, str) and _CLUSTER_NAME_RE.fullmatch(name.strip()):
            return name.strip()
    return "cluster"


def host_kubeconfig_path(cluster_name: str | None = None) -> Path:
    name = (cluster_name or resolve_cluster_name()).strip()
    if not _CLUSTER_NAME_RE.fullmatch(name):
        raise KubeconfigError(f"invalid cluster_name for host path: {name!r}")
    return Path("/root") / f"{name}-config"


def save_kubeconfig_to_host(*, store: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fetch admin kubeconfig and write /root/<cluster-name>-config (mode 0600)."""
    text = fetch_admin_kubeconfig(store=store)
    cluster_name = resolve_cluster_name()
    path = host_kubeconfig_path(cluster_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)
    path.chmod(0o600)
    return {
        "ok": True,
        "cluster_name": cluster_name,
        "path": str(path),
        "bytes": len(text.encode("utf-8")),
    }


def fetch_admin_kubeconfig(*, store: dict[str, Any] | None = None) -> str:
    """Return admin.conf contents once all CPs report node_ready.

    SSHes to the primary advertise IP as core and reads
    /etc/kubernetes/admin.conf (already rewritten to the VIP/endpoint).
    """
    data = store or load_progress()
    if not all_control_planes_node_ready(data):
        raise KubeconfigError(
            "kubeconfig available after all control-plane nodes report node_ready:on"
        )
    primary = primary_control_plane(data)
    if not primary:
        raise KubeconfigError("no control-plane nodes in progress store")
    ip = str(primary.get("ip") or "").strip()
    if not ip:
        raise KubeconfigError("primary control-plane has no advertise IP yet")

    key = ssh_identity()
    if not key.is_file():
        raise KubeconfigError(
            f"SSH identity not found at {key} "
            "(set KUBEOPS_SSH_IDENTITY, place key at ssh/id_ed25519, "
            "or use the host default ~/.ssh/id_ed25519)"
        )

    cmd = [
        "ssh",
        "-i",
        str(key),
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "LogLevel=ERROR",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "BatchMode=yes",
        f"core@{ip}",
        "sudo cat /etc/kubernetes/admin.conf",
    ]
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=45,
        )
    except subprocess.TimeoutExpired as e:
        raise KubeconfigError(f"SSH to {ip} timed out fetching kubeconfig") from e
    except OSError as e:
        raise KubeconfigError(f"SSH failed: {e}") from e

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()[:300]
        raise KubeconfigError(
            f"SSH to {ip} failed (exit {proc.returncode})"
            + (f": {err}" if err else "")
        )

    text = (proc.stdout or "").strip()
    if not text or "apiVersion:" not in text or "clusters:" not in text:
        raise KubeconfigError("fetched file does not look like a kubeconfig")
    return text + "\n"
