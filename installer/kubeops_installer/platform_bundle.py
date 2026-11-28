"""Package kubeops-platform for zero-touch install from the primary control-plane."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

from .mirror import ARTIFACTS_DIR, _sha256_file, _write_checksums, load_checksums

BUNDLE_NAME = "kubeops-platform-bundle.tgz"
BUNDLE_REL = f"kubeops-platform/{BUNDLE_NAME}"
PLATFORM_REPO_DEFAULT = "https://github.com/Deepak-Das01/kubeops-platform.git"


class PlatformBundleError(RuntimeError):
    pass


def resolve_platform_root() -> Path:
    """Locate kubeops-platform source (env, sibling clone, or nearby checkout)."""
    env = (os.environ.get("KUBEOPS_PLATFORM_ROOT") or "").strip()
    if env:
        p = Path(env).expanduser().resolve()
        if (p / "scripts" / "install-operators.sh").is_file():
            return p
        raise PlatformBundleError(
            f"KUBEOPS_PLATFORM_ROOT={env} missing scripts/install-operators.sh"
        )

    engine_root = Path(__file__).resolve().parents[2]  # kubeops-engine/
    candidates = [
        engine_root.parent / "kubeops-platform",
        Path("/root/kubeops-platform"),
        engine_root / "vendor" / "kubeops-platform",
    ]
    for c in candidates:
        if (c / "scripts" / "install-operators.sh").is_file():
            return c.resolve()
    raise PlatformBundleError(
        "kubeops-platform not found. Clone "
        f"{PLATFORM_REPO_DEFAULT} next to kubeops-engine "
        "or set KUBEOPS_PLATFORM_ROOT=/path/to/kubeops-platform"
    )


def _platform_version(root: Path) -> str:
    ver = (root / "VERSION").read_text(encoding="utf-8").strip() if (root / "VERSION").is_file() else ""
    return ver or "1.3.0"


def _addon_rows(root: Path) -> list[tuple[str, str, str, str, str]]:
    """Parse addon registry → (id, cmd, image, deploy, component)."""
    reg = root / "operator" / "config" / "addons" / "controllers.list"
    rows: list[tuple[str, str, str, str, str]] = []
    if not reg.is_file():
        return rows
    for line in reg.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        rows.append((parts[0], parts[1], parts[2], parts[3], parts[4]))
    return rows


def build_operator_binaries(root: Path) -> None:
    """Compile kubeops-* operators on the installer host (requires go)."""
    go = shutil.which("go")
    if not go:
        raise PlatformBundleError("go is required on the installer host to build kubeops-platform operators")
    op = root / "operator"
    bin_dir = op / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["CGO_ENABLED"] = "0"
    env["GOOS"] = "linux"
    env["GOARCH"] = "amd64"
    # Ensure modules are ready (network may be needed once)
    subprocess.run(
        [go, "mod", "tidy"],
        cwd=op,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    builds = [
        ("kubeops-console", "./cmd/console"),
        ("kubeops-authentication", "./cmd/oidc"),
    ]
    for _aid, cmd, img, _deploy, _comp in _addon_rows(root):
        builds.append((img, f"./cmd/{cmd}"))
    for name, pkg in builds:
        out = bin_dir / name
        print(f"building platform operator {name}...")
        proc = subprocess.run(
            [go, "build", "-ldflags=-s -w", "-o", str(out), pkg],
            cwd=op,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise PlatformBundleError(
                f"go build {name} failed:\n{proc.stderr or proc.stdout}"
            )
        out.chmod(0o755)


def pack_operator_images(root: Path) -> list[Path]:
    """Pack operator binaries into docker-archive tars under artifacts/images/."""
    version = _platform_version(root)
    img_dir = root / "artifacts" / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    pack_script = root / "scripts" / "pack-static-image.py"
    if not pack_script.is_file():
        raise PlatformBundleError(f"missing {pack_script}")
    python = shutil.which("python3") or "python3"
    tars: list[Path] = []
    images = [
        ("kubeops-console", f"kubeops-console:{version}"),
        ("kubeops-authentication", f"kubeops-authentication:{version}"),
    ]
    for _aid, _cmd, img, _deploy, _comp in _addon_rows(root):
        images.append((img, f"{img}:{version}"))
    for bin_name, image_ref in images:
        binary = root / "operator" / "bin" / bin_name
        if not binary.is_file():
            raise PlatformBundleError(f"missing operator binary {binary}")
        tar_path = img_dir / f"{bin_name}-{version}-amd64.tar"
        print(f"packing {image_ref} → {tar_path.name}")
        proc = subprocess.run(
            [python, str(pack_script), str(binary), image_ref, str(tar_path), "--entrypoint", "/manager"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise PlatformBundleError(
                f"pack image {image_ref} failed:\n{proc.stderr or proc.stdout}"
            )
        tars.append(tar_path)
    return tars


def _filter_tar(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
    name = ti.name.replace("\\", "/")
    # name is like kubeops-platform/.git/... or kubeops-platform/operator/...
    rel = name.split("/", 1)[1] if "/" in name else name
    if rel == ".git" or rel.startswith(".git/"):
        return None
    if rel.startswith("docs/screenshots/"):
        return None
    if rel.startswith("kubeops-installer/"):
        return None
    if rel.startswith(".github/"):
        return None
    if rel.startswith("artifacts/ceph-retest-"):
        return None
    if rel.startswith("artifacts/kube-"):
        return None
    return ti


def create_platform_tarball(root: Path, dest: Path) -> Path:
    """Create a deployable tarball of kubeops-platform (source + built bins/images)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".partial")
    if tmp.exists():
        tmp.unlink()
    with tarfile.open(tmp, "w:gz") as tf:
        tf.add(root, arcname="kubeops-platform", filter=_filter_tar)
    tmp.replace(dest)
    dest.chmod(0o644)
    return dest


def ensure_platform_bundle(*, force: bool = False) -> Path:
    """
    Build operators (if needed) and publish bundle under installer/artifacts/kubeops-platform/.
    Updates artifacts/checksums.json with the bundle hash.
    """
    root = resolve_platform_root()
    out_dir = ARTIFACTS_DIR / "kubeops-platform"
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / BUNDLE_NAME

    bin_console = root / "operator" / "bin" / "kubeops-console"
    need_build = force or not bin_console.is_file()
    if need_build:
        build_operator_binaries(root)
    pack_operator_images(root)

    if force or not dest.is_file() or dest.stat().st_mtime < bin_console.stat().st_mtime:
        print(f"creating platform bundle {dest}...")
        create_platform_tarball(root, dest)
    else:
        print(f"platform bundle ready: {dest}")

    # Merge checksum into global checksums.json
    digest = _sha256_file(dest)
    try:
        existing = load_checksums()
    except Exception:  # noqa: BLE001
        existing = {}
    existing[BUNDLE_REL] = digest
    _write_checksums(existing, ARTIFACTS_DIR / "checksums.json")
    meta = {
        "bundle": BUNDLE_REL,
        "sha256": digest,
        "version": _platform_version(root),
        "source": str(root),
        "repo": PLATFORM_REPO_DEFAULT,
    }
    (out_dir / "bundle.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return dest


def platform_bundle_status() -> dict:
    dest = ARTIFACTS_DIR / "kubeops-platform" / BUNDLE_NAME
    meta_path = ARTIFACTS_DIR / "kubeops-platform" / "bundle.json"
    meta = {}
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            meta = {}
    return {
        "ready": dest.is_file() and dest.stat().st_size > 0,
        "path": str(dest) if dest.is_file() else None,
        "rel": BUNDLE_REL,
        "size": dest.stat().st_size if dest.is_file() else 0,
        "meta": meta,
    }
