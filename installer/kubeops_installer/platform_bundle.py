"""Package kubeops-platform for zero-touch install from the primary control-plane."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

from .mirror import ARTIFACTS_DIR, _sha256_file, _write_checksums, load_checksums

BUNDLE_NAME = "kubeops-platform-bundle.tgz"
BUNDLE_REL = f"kubeops-platform/{BUNDLE_NAME}"
PLATFORM_REPO_DEFAULT = "https://github.com/Deepak-Das01/kubeops-platform.git"
_VERSION_RE = re.compile(r"^v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.]+)?)$")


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


def _normalize_version(raw: str | None) -> str | None:
    if raw is None:
        return None
    v = str(raw).strip().lower()
    if not v or v in {"latest", "default", "current"}:
        return None
    m = _VERSION_RE.fullmatch(v)
    if not m:
        raise PlatformBundleError(
            f"invalid platform version {raw!r} (expected latest or X.Y.Z)"
        )
    return m.group(1)


def _semver_key(ver: str) -> tuple:
    core, _, pre = ver.partition("-")
    parts = []
    for p in core.split("."):
        try:
            parts.append(int(p))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    # Releases without pre-release sort after pre-releases of same core
    return (parts[0], parts[1], parts[2], 1 if not pre else 0, pre)


def _platform_version(root: Path) -> str:
    ver = (root / "VERSION").read_text(encoding="utf-8").strip() if (root / "VERSION").is_file() else ""
    return ver or "1.3.0"


def _git_tags(root: Path) -> list[str]:
    if not (root / ".git").exists() and not (root / ".git").is_file():
        # .git may be a file (worktree) or missing
        if not shutil.which("git"):
            return []
    try:
        proc = subprocess.run(
            ["git", "tag", "-l", "v*"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    out: list[str] = []
    for line in proc.stdout.splitlines():
        m = _VERSION_RE.fullmatch(line.strip())
        if m:
            out.append(m.group(1))
    return sorted(set(out), key=_semver_key)


def latest_platform_version(root: Path | None = None) -> str:
    """Highest known version: max(git tags, working-tree VERSION)."""
    root = root or resolve_platform_root()
    candidates = _git_tags(root)
    tree = _platform_version(root)
    if tree and tree not in candidates:
        candidates.append(tree)
    if not candidates:
        return tree or "1.3.0"
    return max(candidates, key=_semver_key)


def list_platform_versions(root: Path | None = None) -> dict:
    """Versions available for the generate form (latest first in versions list)."""
    try:
        root = root or resolve_platform_root()
    except PlatformBundleError as e:
        return {
            "ok": False,
            "error": str(e),
            "latest": None,
            "versions": [],
            "source": None,
            "bundle": platform_bundle_status(),
        }
    tags = _git_tags(root)
    tree = _platform_version(root)
    versions = sorted(set(tags + ([tree] if tree else [])), key=_semver_key, reverse=True)
    latest = latest_platform_version(root)
    return {
        "ok": True,
        "latest": latest,
        "versions": versions,
        "working_tree": tree,
        "source": str(root),
        "bundle": platform_bundle_status(),
    }


def resolve_platform_version(requested: str | None = None, root: Path | None = None) -> str:
    """Map request (None/latest/X.Y.Z) to a concrete version string."""
    root = root or resolve_platform_root()
    wanted = _normalize_version(requested)
    if wanted is None:
        return latest_platform_version(root)
    known = set(_git_tags(root))
    tree = _platform_version(root)
    if tree:
        known.add(tree)
    if wanted not in known and wanted != tree:
        # Still allow if a matching tag exists as vX.Y.Z even if list failed partially
        tag = f"v{wanted}"
        probe = subprocess.run(
            ["git", "rev-parse", "--verify", f"refs/tags/{tag}"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode != 0:
            raise PlatformBundleError(
                f"platform version {wanted} not found in {root} "
                f"(known: {', '.join(sorted(known, key=_semver_key)) or 'none'})"
            )
    return wanted


def _prepare_version_tree(root: Path, version: str) -> Path:
    """Return a source tree pinned to version (worktree when not already matching)."""
    if _platform_version(root) == version:
        return root
    tag = f"v{version}"
    probe = subprocess.run(
        ["git", "rev-parse", "--verify", f"refs/tags/{tag}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0:
        # No tag — only OK if working tree already that version (handled above)
        raise PlatformBundleError(
            f"git tag {tag} not found; cannot build platform version {version}"
        )
    wt = ARTIFACTS_DIR / "kubeops-platform" / f"src-{version}"
    if wt.is_dir() and (wt / "VERSION").is_file():
        cur = _platform_version(wt)
        if cur == version and (wt / "scripts" / "install-operators.sh").is_file():
            return wt
        # Stale / wrong — remove and recreate
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(wt)],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
    wt.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["git", "worktree", "add", "--detach", str(wt), tag],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise PlatformBundleError(
            f"git worktree add {tag} failed:\n{proc.stderr or proc.stdout}"
        )
    return wt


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


def resolve_go_binary() -> str:
    """Find go even when systemd PATH omits /usr/local/go/bin."""
    found = shutil.which("go")
    if found:
        return found
    for candidate in (
        Path("/usr/local/go/bin/go"),
        Path.home() / "go" / "bin" / "go",
        Path("/usr/lib/go/bin/go"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise PlatformBundleError(
        "go is required on the installer host to build kubeops-platform operators "
        "(install Go or add it to PATH; expected /usr/local/go/bin/go)"
    )


def _go_build_env() -> dict[str, str]:
    """Env for go build under systemd (HOME/GOPATH/GOMODCACHE often unset)."""
    env = os.environ.copy()
    home = (env.get("HOME") or "").strip() or "/root"
    env["HOME"] = home
    gopath = Path(env.get("GOPATH") or (Path(home) / "go"))
    gopath.mkdir(parents=True, exist_ok=True)
    env["GOPATH"] = str(gopath)
    if not (env.get("GOMODCACHE") or "").strip():
        mod = gopath / "pkg" / "mod"
        mod.mkdir(parents=True, exist_ok=True)
        env["GOMODCACHE"] = str(mod)
    env["CGO_ENABLED"] = "0"
    env["GOOS"] = "linux"
    env["GOARCH"] = "amd64"
    # Ensure go binary dir stays first when we invoke via absolute path
    go_bin = str(Path(resolve_go_binary()).parent)
    path = env.get("PATH") or "/usr/bin"
    if go_bin not in path.split(":"):
        env["PATH"] = f"{go_bin}:{path}"
    return env


def build_operator_binaries(root: Path) -> None:
    """Compile kubeops-* operators on the installer host (requires go)."""
    go = resolve_go_binary()
    op = root / "operator"
    bin_dir = op / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    env = _go_build_env()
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


def ensure_platform_bundle(
    *,
    version: str | None = None,
    force: bool = False,
) -> Path:
    """
    Build operators (if needed) and publish bundle under installer/artifacts/kubeops-platform/.
    Updates artifacts/checksums.json with the bundle hash.

    version=None/"latest" → newest tag or working-tree VERSION.
    """
    repo = resolve_platform_root()
    selected = resolve_platform_version(version, repo)
    root = _prepare_version_tree(repo, selected)
    out_dir = ARTIFACTS_DIR / "kubeops-platform"
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / BUNDLE_NAME
    meta_path = out_dir / "bundle.json"

    prev_ver = None
    if meta_path.is_file():
        try:
            prev_ver = json.loads(meta_path.read_text(encoding="utf-8")).get("version")
        except (OSError, json.JSONDecodeError, TypeError):
            prev_ver = None
    version_changed = prev_ver != selected

    bin_console = root / "operator" / "bin" / "kubeops-console"
    need_build = force or version_changed or not bin_console.is_file()
    if need_build:
        build_operator_binaries(root)
    pack_operator_images(root)

    if (
        force
        or version_changed
        or not dest.is_file()
        or dest.stat().st_mtime < bin_console.stat().st_mtime
    ):
        print(f"creating platform bundle {dest} (version {selected})...")
        create_platform_tarball(root, dest)
    else:
        print(f"platform bundle ready: {dest} (version {selected})")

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
        "version": selected,
        "requested": version or "latest",
        "source": str(root),
        "repo_root": str(repo),
        "repo": PLATFORM_REPO_DEFAULT,
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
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
    latest = None
    try:
        latest = latest_platform_version()
    except PlatformBundleError:
        latest = meta.get("version")
    return {
        "ready": dest.is_file() and dest.stat().st_size > 0,
        "path": str(dest) if dest.is_file() else None,
        "rel": BUNDLE_REL,
        "size": dest.stat().st_size if dest.is_file() else 0,
        "latest": latest,
        "meta": meta,
    }
