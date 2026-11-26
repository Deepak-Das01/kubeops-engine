from __future__ import annotations

import urllib.request
from pathlib import Path

INSTALLER_ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = INSTALLER_ROOT / "artifacts"

CNI_VER = "v1.6.0"
CRICTL_VER = "v1.31.1"
CALICO_VER = "v3.29.1"
FLANNEL_VER = "v0.26.1"


def _download(url: str, dest: Path, *, force: bool = False) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 0 and not force:
        return dest
    tmp = dest.with_name(dest.name + ".partial")
    try:
        urllib.request.urlretrieve(url, tmp)
        tmp.replace(dest)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    dest.chmod(0o755 if dest.name in {"kubeadm", "kubelet", "kubectl"} else 0o644)
    return dest


def ensure_artifacts(k8s_version: str = "v1.31.4") -> Path:
    """Download kube/CNI/CNI-manifest artifacts into installer/artifacts (idempotent)."""
    if not k8s_version.startswith("v"):
        k8s_version = f"v{k8s_version}"
    ver_dir = ARTIFACTS_DIR / k8s_version
    ver_dir.mkdir(parents=True, exist_ok=True)

    for name in ("kubeadm", "kubelet", "kubectl"):
        _download(
            f"https://dl.k8s.io/release/{k8s_version}/bin/linux/amd64/{name}",
            ver_dir / name,
        )

    _download(
        f"https://github.com/containernetworking/plugins/releases/download/"
        f"{CNI_VER}/cni-plugins-linux-amd64-{CNI_VER}.tgz",
        ARTIFACTS_DIR / f"cni-plugins-linux-amd64-{CNI_VER}.tgz",
    )
    _download(
        f"https://github.com/kubernetes-sigs/cri-tools/releases/download/"
        f"{CRICTL_VER}/crictl-{CRICTL_VER}-linux-amd64.tar.gz",
        ARTIFACTS_DIR / f"crictl-{CRICTL_VER}-linux-amd64.tar.gz",
    )
    _download(
        f"https://raw.githubusercontent.com/projectcalico/calico/{CALICO_VER}/manifests/calico.yaml",
        ARTIFACTS_DIR / f"calico-{CALICO_VER}.yaml",
    )
    _download(
        f"https://github.com/flannel-io/flannel/releases/download/"
        f"{FLANNEL_VER}/kube-flannel.yml",
        ARTIFACTS_DIR / f"kube-flannel-{FLANNEL_VER}.yml",
    )
    return ARTIFACTS_DIR


def artifact_status(k8s_version: str = "v1.31.4") -> dict:
    if not k8s_version.startswith("v"):
        k8s_version = f"v{k8s_version}"
    needed = [
        ARTIFACTS_DIR / k8s_version / "kubeadm",
        ARTIFACTS_DIR / k8s_version / "kubelet",
        ARTIFACTS_DIR / k8s_version / "kubectl",
        ARTIFACTS_DIR / f"cni-plugins-linux-amd64-{CNI_VER}.tgz",
        ARTIFACTS_DIR / f"crictl-{CRICTL_VER}-linux-amd64.tar.gz",
        ARTIFACTS_DIR / f"calico-{CALICO_VER}.yaml",
    ]
    present = [str(p.relative_to(ARTIFACTS_DIR)) for p in needed if p.is_file()]
    missing = [str(p.relative_to(ARTIFACTS_DIR)) for p in needed if not p.is_file()]
    return {
        "dir": str(ARTIFACTS_DIR),
        "k8s_version": k8s_version,
        "ready": len(missing) == 0,
        "present": present,
        "missing": missing,
    }
