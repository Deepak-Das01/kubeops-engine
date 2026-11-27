"""Build per-node FCOS live ISOs with embedded Ignition (unattended install).

Uses ``coreos-installer iso customize --dest-ignition`` plus either:

- **auto** (default): ``--pre-install pick-install-disk.sh`` picks the largest
  suitable disk at boot (KVM/VMware/Proxmox friendly), or
- **fixed**: ``--dest-device /dev/...`` when the caller knows the disk name.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from .generator import DEFAULT_OUTPUT

DEFAULT_BASE_ISO = Path(
    os.environ.get(
        "KUBEOPS_BASE_ISO",
        "/var/lib/libvirt/images/fedora-coreos-live.iso",
    )
)
# "auto" = pick largest free disk at boot; or a /dev/ path for fixed installs
DEFAULT_DEST_DEVICE = os.environ.get("KUBEOPS_ISO_DEST_DEVICE", "auto")
PICK_DISK_SCRIPT_NAME = "pick-install-disk.sh"


class IsoBuilderError(RuntimeError):
    pass


@dataclass
class IsoBuildResult:
    hostname: str
    ign: Path
    iso: Path
    dest_device: str  # "auto" or /dev/...
    size_bytes: int


def find_coreos_installer(explicit: str | None = None) -> str:
    if explicit:
        p = Path(explicit)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
        raise IsoBuilderError(f"coreos-installer not executable: {explicit}")
    env = os.environ.get("KUBEOPS_COREOS_INSTALLER")
    if env:
        return find_coreos_installer(env)
    found = shutil.which("coreos-installer")
    if found:
        return found
    for candidate in (
        Path("/usr/local/bin/coreos-installer"),
        Path("/usr/bin/coreos-installer"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise IsoBuilderError(
        "coreos-installer not found — install it on the host "
        "(scripts/06-install-coreos-installer.sh, or set KUBEOPS_COREOS_INSTALLER)"
    )


def coreos_installer_version(bin_path: str | None = None) -> str:
    exe = find_coreos_installer(bin_path)
    try:
        out = subprocess.check_output([exe, "--version"], text=True, stderr=subprocess.STDOUT)
        return out.strip()
    except subprocess.CalledProcessError as e:
        raise IsoBuilderError(f"coreos-installer --version failed: {e.output}") from e


def pick_disk_script_path() -> Path:
    """Resolve packaged pick-install-disk.sh (editable install or wheel)."""
    here = Path(__file__).resolve().parent / PICK_DISK_SCRIPT_NAME
    if here.is_file():
        return here
    try:
        ref = resources.files("kubeops_installer").joinpath(PICK_DISK_SCRIPT_NAME)
        with resources.as_file(ref) as p:
            if p.is_file():
                return Path(p)
    except (FileNotFoundError, ModuleNotFoundError, AttributeError):
        pass
    raise IsoBuilderError(f"{PICK_DISK_SCRIPT_NAME} missing from package")


def normalize_dest_device(value: str | None) -> str:
    v = (value or DEFAULT_DEST_DEVICE or "auto").strip()
    if not v or v.lower() in {"auto", "largest", "first-free"}:
        return "auto"
    if not v.startswith("/dev/"):
        raise IsoBuilderError(
            f"dest_device must be 'auto' or a /dev/ path, got: {value!r}"
        )
    return v


def list_generate_dirs(output_root: Path | None = None) -> list[dict]:
    root = Path(output_root or DEFAULT_OUTPUT)
    if not root.is_dir():
        return []
    rows: list[dict] = []
    for d in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not d.is_dir():
            continue
        igns = sorted(d.glob("*.ign"))
        if not igns:
            continue
        cluster_name = None
        cj = d / "cluster.json"
        if cj.is_file():
            try:
                cluster_name = json.loads(cj.read_text(encoding="utf-8")).get("cluster_name")
            except (OSError, json.JSONDecodeError):
                pass
        isos = sorted(d.glob("*.iso"))
        rows.append(
            {
                "id": d.name,
                "dir": str(d),
                "cluster_name": cluster_name,
                "nodes": [p.stem for p in igns],
                "ign_files": [p.name for p in igns],
                "iso_files": [p.name for p in isos],
                "mtime": int(d.stat().st_mtime),
            }
        )
    return rows


def resolve_generate_dir(run_id: str | None = None, output_root: Path | None = None) -> Path:
    root = Path(output_root or DEFAULT_OUTPUT)
    if run_id:
        d = root / Path(run_id).name
        if not d.is_dir():
            raise IsoBuilderError(f"generate dir not found: {run_id}")
        return d
    dirs = list_generate_dirs(root)
    if not dirs:
        raise IsoBuilderError(f"no generate dirs with .ign under {root}")
    return Path(dirs[0]["dir"])


def build_node_iso(
    ign_path: Path,
    *,
    base_iso: Path,
    dest_device: str | None = None,
    out_iso: Path | None = None,
    coreos_installer: str | None = None,
    dest_console: str | None = "ttyS0,115200n8",
    force: bool = True,
) -> IsoBuildResult:
    ign_path = Path(ign_path)
    if not ign_path.is_file() or ign_path.suffix != ".ign":
        raise IsoBuilderError(f"Ignition file missing: {ign_path}")
    base_iso = Path(base_iso)
    if not base_iso.is_file():
        raise IsoBuilderError(f"base live ISO missing: {base_iso}")

    dest = normalize_dest_device(dest_device)
    hostname = ign_path.stem
    out_iso = Path(out_iso) if out_iso else ign_path.with_suffix(".iso")
    out_iso.parent.mkdir(parents=True, exist_ok=True)
    if out_iso.exists():
        if force:
            out_iso.unlink()
        else:
            raise IsoBuilderError(f"ISO already exists: {out_iso}")

    exe = find_coreos_installer(coreos_installer)
    cmd = [
        exe,
        "iso",
        "customize",
        "--dest-ignition",
        str(ign_path),
        "-o",
        str(out_iso),
    ]
    if dest == "auto":
        pick = pick_disk_script_path()
        cmd.extend(["--pre-install", str(pick)])
    else:
        cmd.extend(["--dest-device", dest])
    if dest_console:
        cmd.extend(["--dest-console", dest_console])
    if force:
        cmd.append("--force")
    cmd.append(str(base_iso))

    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or "").strip() or str(e)
        raise IsoBuilderError(f"iso customize failed for {hostname}: {detail}") from e

    if not out_iso.is_file():
        raise IsoBuilderError(f"ISO not written: {out_iso}")

    return IsoBuildResult(
        hostname=hostname,
        ign=ign_path,
        iso=out_iso,
        dest_device=dest,
        size_bytes=out_iso.stat().st_size,
    )


def build_isos_for_dir(
    generate_dir: Path,
    *,
    base_iso: Path | None = None,
    dest_device: str | None = None,
    hostnames: list[str] | None = None,
    coreos_installer: str | None = None,
    dest_console: str | None = "ttyS0,115200n8",
) -> list[IsoBuildResult]:
    generate_dir = Path(generate_dir)
    base = Path(base_iso or DEFAULT_BASE_ISO)
    dest = normalize_dest_device(dest_device)
    igns = sorted(generate_dir.glob("*.ign"))
    if not igns:
        raise IsoBuilderError(f"no .ign files in {generate_dir}")
    if hostnames:
        want = {h.removesuffix(".ign") for h in hostnames}
        igns = [p for p in igns if p.stem in want]
        missing = want - {p.stem for p in igns}
        if missing:
            raise IsoBuilderError(f"Ignition not found for: {', '.join(sorted(missing))}")

    results: list[IsoBuildResult] = []
    for ign in igns:
        results.append(
            build_node_iso(
                ign,
                base_iso=base,
                dest_device=dest,
                coreos_installer=coreos_installer,
                dest_console=dest_console,
            )
        )
    return results
