from __future__ import annotations

import hashlib
import json
import urllib.request
from pathlib import Path

INSTALLER_ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = INSTALLER_ROOT / "artifacts"

CNI_VER = "v1.6.0"
CRICTL_VER = "v1.31.1"
CALICO_VER = "v3.29.1"
FLANNEL_VER = "v0.26.1"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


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


def _write_checksums(entries: dict[str, str], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"sha256": entries}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    path.chmod(0o644)


def ensure_artifacts(k8s_version: str = "v1.31.4") -> Path:
    """Download kube/CNI artifacts and write SHA-256 checksums (idempotent)."""
    if not k8s_version.startswith("v"):
        k8s_version = f"v{k8s_version}"
    ver_dir = ARTIFACTS_DIR / k8s_version
    ver_dir.mkdir(parents=True, exist_ok=True)

    checksums: dict[str, str] = {}

    for name in ("kubeadm", "kubelet", "kubectl"):
        dest = ver_dir / name
        # Official checksum list from dl.k8s.io
        sums_url = f"https://dl.k8s.io/release/{k8s_version}/bin/linux/amd64/{name}.sha256"
        _download(
            f"https://dl.k8s.io/release/{k8s_version}/bin/linux/amd64/{name}",
            dest,
        )
        try:
            expected = urllib.request.urlopen(sums_url, timeout=30).read().decode().strip().split()[0]
            actual = _sha256_file(dest)
            if not hmac_safe_eq(expected, actual):
                dest.unlink(missing_ok=True)
                raise RuntimeError(f"checksum mismatch for {name}: expected {expected} got {actual}")
            checksums[f"{k8s_version}/{name}"] = actual
        except Exception as e:  # noqa: BLE001
            # Fall back to local hash if upstream .sha256 unavailable
            checksums[f"{k8s_version}/{name}"] = _sha256_file(dest)
            if "checksum mismatch" in str(e):
                raise

    cni_name = f"cni-plugins-linux-amd64-{CNI_VER}.tgz"
    cni_path = ARTIFACTS_DIR / cni_name
    _download(
        f"https://github.com/containernetworking/plugins/releases/download/"
        f"{CNI_VER}/cni-plugins-linux-amd64-{CNI_VER}.tgz",
        cni_path,
    )
    checksums[cni_name] = _sha256_file(cni_path)

    crictl_name = f"crictl-{CRICTL_VER}-linux-amd64.tar.gz"
    crictl_path = ARTIFACTS_DIR / crictl_name
    _download(
        f"https://github.com/kubernetes-sigs/cri-tools/releases/download/"
        f"{CRICTL_VER}/crictl-{CRICTL_VER}-linux-amd64.tar.gz",
        crictl_path,
    )
    checksums[crictl_name] = _sha256_file(crictl_path)

    calico_name = f"calico-{CALICO_VER}.yaml"
    calico_path = ARTIFACTS_DIR / calico_name
    _download(
        f"https://raw.githubusercontent.com/projectcalico/calico/{CALICO_VER}/manifests/calico.yaml",
        calico_path,
    )
    checksums[calico_name] = _sha256_file(calico_path)

    flannel_name = f"kube-flannel-{FLANNEL_VER}.yml"
    flannel_path = ARTIFACTS_DIR / flannel_name
    _download(
        f"https://github.com/flannel-io/flannel/releases/download/"
        f"{FLANNEL_VER}/kube-flannel.yml",
        flannel_path,
    )
    checksums[flannel_name] = _sha256_file(flannel_path)

    _write_checksums(checksums, ARTIFACTS_DIR / "checksums.json")
    _write_checksums(
        {k: v for k, v in checksums.items() if k.startswith(f"{k8s_version}/")},
        ver_dir / "checksums.json",
    )
    return ARTIFACTS_DIR


def hmac_safe_eq(a: str, b: str) -> bool:
    import hmac

    return hmac.compare_digest(a.strip().lower(), b.strip().lower())


def load_checksums(k8s_version: str = "v1.31.4") -> dict[str, str]:
    if not k8s_version.startswith("v"):
        k8s_version = f"v{k8s_version}"
    path = ARTIFACTS_DIR / "checksums.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return dict(data.get("sha256") or {})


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
        ARTIFACTS_DIR / "checksums.json",
    ]
    present = [str(p.relative_to(ARTIFACTS_DIR)) for p in needed if p.is_file()]
    missing = [str(p.relative_to(ARTIFACTS_DIR)) for p in needed if not p.is_file()]
    return {
        "dir": str(ARTIFACTS_DIR),
        "k8s_version": k8s_version,
        "ready": len(missing) == 0,
        "present": present,
        "missing": missing,
        "checksums": load_checksums(k8s_version),
    }
