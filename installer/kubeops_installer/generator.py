from __future__ import annotations

import base64
import crypt
import json
import os
import re
import secrets
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .mirror import load_checksums
from .models import ClusterSpec, DEFAULT_POD_CIDR
from .security import generate_api_token

PACKAGE_DIR = Path(__file__).resolve().parent
PREPARE_SCRIPT = PACKAGE_DIR / "prepare-k8s-node.sh"
BOOTSTRAP_SCRIPT = PACKAGE_DIR / "bootstrap-cluster.sh"
PLATFORM_INSTALL_SCRIPT = PACKAGE_DIR / "install-kubeops-platform.sh"
REPORT_PROGRESS_SCRIPT = PACKAGE_DIR / "report-progress.sh"
PROGRESS_AGENT_SCRIPT = PACKAGE_DIR / "kubeops-telemetry-agent.sh"
INSTALLER_ROOT = PACKAGE_DIR.parent
DEFAULT_OUTPUT = INSTALLER_ROOT / "output"

# Fedora rpm-md mirror root (must contain releases/ and updates/). Metalink is
# intentionally avoided — bad geographic mirrors hang rpm-ostree on layer.
DEFAULT_FEDORA_MIRROR_BASE = "https://mirrors.kernel.org/fedora"

# Keep only this many generated cluster directories (+ matching zips) under output/
MAX_CLUSTER_OUTPUTS = 3
# date-cluster-name  e.g. 20261127-lab-ha
_CLUSTER_DIR_RE = re.compile(r"^\d{8}-[a-z0-9]([a-z0-9-]*[a-z0-9])?$")


def cluster_output_slug(cluster_name: str, when: datetime | None = None) -> str:
    """Build output id: YYYYMMDD-cluster-name (sanitized)."""
    when = when or datetime.now(timezone.utc)
    day = when.strftime("%Y%m%d")
    name = (cluster_name or "cluster").strip().lower()
    name = re.sub(r"[^a-z0-9-]+", "-", name)
    name = re.sub(r"-{2,}", "-", name).strip("-") or "cluster"
    if len(name) > 63:
        name = name[:63].rstrip("-")
    return f"{day}-{name}"


def prune_old_cluster_outputs(
    output_root: Path | None = None,
    *,
    keep: int = MAX_CLUSTER_OUTPUTS,
    protect: Path | None = None,
) -> list[str]:
    """
    Retain only the newest `keep` cluster dirs under output/.
    Deletes older dirs and their sibling .zip files.
    Returns list of removed path names.
    """
    root = Path(output_root or DEFAULT_OUTPUT)
    if not root.is_dir():
        return []
    protect_resolved = protect.resolve() if protect else None
    candidates: list[Path] = []
    for p in root.iterdir():
        if not p.is_dir():
            continue
        # Prefer new naming; also treat legacy timestamp dirs as cluster outputs
        if _CLUSTER_DIR_RE.match(p.name) or re.match(r"^\d{8}T\d{6}Z$", p.name):
            candidates.append(p)
            continue
        # Other dirs that look like generate runs (contain .ign files)
        if any(p.glob("*.ign")):
            candidates.append(p)
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    keep_names = {p.name for p in candidates[:keep]}
    if protect_resolved:
        for p in candidates:
            if p.resolve() == protect_resolved:
                keep_names.add(p.name)
                break
    removed: list[str] = []
    for old in candidates:
        if old.name in keep_names:
            continue
        if protect_resolved and old.resolve() == protect_resolved:
            continue
        zip_sib = root / f"{old.name}.zip"
        try:
            shutil.rmtree(old)
            removed.append(old.name)
        except OSError:
            pass
        if zip_sib.is_file():
            try:
                zip_sib.unlink()
                removed.append(zip_sib.name)
            except OSError:
                pass
    # Drop orphan date-*.zip files whose matching dir is gone / not kept
    for z in list(root.glob("*.zip")):
        stem = z.stem
        if stem in keep_names:
            continue
        if _CLUSTER_DIR_RE.match(stem) or re.match(r"^\d{8}T\d{6}Z$", stem):
            try:
                z.unlink()
                removed.append(z.name)
            except OSError:
                pass
    return removed


def _yaml_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _password_hash(password: str) -> str:
    return crypt.crypt(password, crypt.mksalt(crypt.METHOD_SHA512))


def _load_prepare_script(k8s_version: str) -> str:
    text = PREPARE_SCRIPT.read_text(encoding="utf-8")
    if "K8S_VER=" in text:
        text = text.replace("K8S_VER=v1.31.4", f"K8S_VER={k8s_version}", 1)
    return text


def _b64(s: str) -> str:
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def fedora_mirror_base() -> str:
    """Host override for pinned Fedora repos baked into Ignition / cluster.env."""
    env = (os.environ.get("KUBEOPS_FEDORA_MIRROR_BASE") or "").strip().rstrip("/")
    return env or DEFAULT_FEDORA_MIRROR_BASE


def render_fedora_repo_files(mirror_base: str | None = None) -> str:
    """Butane storage.files fragment: dnf.conf + pinned Fedora baseurl repos."""
    mirror = (mirror_base or fedora_mirror_base()).rstrip("/")
    dnf_conf = """# Managed by KubeOps Engine - use only /etc/yum.repos.d (pinned mirrors).
[main]
reposdir=/etc/yum.repos.d
"""
    # Literal $releasever / $basearch for dnf; escape $ so Python f-strings / YAML
    # stay stable — content is base64-encoded below.
    repo = f"""[fedora]
name=Fedora $releasever - $basearch
baseurl={mirror}/releases/$releasever/Everything/$basearch/os/
enabled=1
metadata_expire=7d
repo_gpgcheck=0
type=rpm
gpgcheck=1
gpgkey=file:///usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-$releasever-$basearch
skip_if_unavailable=False

[updates]
name=Fedora $releasever - $basearch - Updates
baseurl={mirror}/updates/$releasever/Everything/$basearch/
enabled=1
metadata_expire=6h
repo_gpgcheck=0
type=rpm
gpgcheck=1
gpgkey=file:///usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-$releasever-$basearch
skip_if_unavailable=False

[updates-archive]
name=Fedora $releasever - $basearch - Updates Archive
baseurl=https://fedoraproject-updates-archive.fedoraproject.org/fedora/$releasever/$basearch/
enabled=1
metadata_expire=6h
repo_gpgcheck=0
type=rpm
gpgcheck=1
gpgkey=file:///usr/share/pki/rpm-gpg/RPM-GPG-KEY-fedora-$releasever-$basearch
skip_if_unavailable=True
cost=10000

[fedora-cisco-openh264]
name=Fedora $releasever openh264 (disabled by kubeops)
enabled=0
"""
    return f"""    - path: /etc/dnf/dnf.conf
      mode: 0644
      overwrite: true
      contents:
        source: data:text/plain;base64,{_b64(dnf_conf)}
    - path: /etc/yum.repos.d/kubeops-fedora.repo
      mode: 0644
      overwrite: true
      contents:
        source: data:text/plain;base64,{_b64(repo)}
"""


def make_bootstrap_secrets() -> tuple[str, str]:
    """kubeadm bootstrap token + certificate key (stable across a generate run)."""
    token = f"{secrets.token_hex(3)}.{secrets.token_hex(8)}"
    cert_key = secrets.token_hex(32)
    return token, cert_key


def _primary_hostname(spec: ClusterSpec) -> str:
    for n in spec.nodes:
        if n.role == "control-plane":
            return n.hostname
    raise ValueError("no control-plane")


def render_cluster_env(
    spec: ClusterSpec,
    *,
    hostname: str,
    role: str,
    bootstrap_role: str,
    advertise_ip: str,
    token: str,
    cert_key: str,
    api_token: str,
    checksums_json: str,
) -> str:
    auto = "1" if spec.auto_bootstrap else "0"
    # Production: only primary embeds kubeadm bootstrap secrets.
    # Secondaries/workers fetch token/cert-key from authenticated join-info API.
    if bootstrap_role != "primary":
        token = ""
        cert_key = ""
    cp_hosts = [n.hostname for n in spec.nodes if n.role == "control-plane"]
    lines = [
        f"KUBEOPS_AUTO_BOOTSTRAP={auto}",
        f"KUBEOPS_ROLE={role}",
        f"KUBEOPS_BOOTSTRAP={bootstrap_role}",
        f"KUBEOPS_HOSTNAME={hostname}",
        f"KUBEOPS_ADVERTISE_IP={advertise_ip}",
        f"KUBEOPS_CONTROL_PLANE_ENDPOINT={spec.control_plane_endpoint or ''}",
        f"KUBEOPS_POD_CIDR={spec.pod_cidr or ''}",
        f"KUBEOPS_CNI={spec.cni}",
        "KUBEOPS_CNI_NAMESPACE=kubeops-cni",
        "KUBEOPS_DNS_NAMESPACE=kubeops-dns",
        f"KUBEOPS_K8S_VERSION={spec.k8s_version}",
        f"KUBEOPS_JOIN_INFO_URL={spec.join_info_url or ''}",
        f"KUBEOPS_API_TOKEN={api_token}",
        f"KUBEOPS_BOOTSTRAP_TOKEN={token}",
        f"KUBEOPS_CERTIFICATE_KEY={cert_key}",
        f"KUBEOPS_BOOTSTRAP_TOKEN_TTL={spec.bootstrap_token_ttl}",
        "KUBEOPS_CRI_SOCKET=unix:///var/run/crio/crio.sock",
        f"KUBEOPS_ARTIFACT_BASE={spec.artifact_base_url or ''}",
        # Single-quote JSON so `set -a; . cluster.env` does not break on "keys"
        f"KUBEOPS_ARTIFACT_CHECKSUMS='{checksums_json}'",
        "KUBEOPS_REQUIRE_JOIN_CA_HASH=1",
        f"KUBEOPS_INSTALL_PLATFORM={'1' if spec.install_kubeops_platform else '0'}",
        f"KUBEOPS_PLATFORM_VERSION={spec.platform_version or ''}",
        "KUBEOPS_PLATFORM_AUTH_MODE=oidc",
        # Platform deploy waits until this many CP nodes are Ready
        f"KUBEOPS_EXPECTED_CONTROL_PLANES={len(cp_hosts)}",
        f"KUBEOPS_CP_HOSTNAMES={','.join(cp_hosts)}",
        f"KUBEOPS_UNTAINT_CONTROL_PLANES={'1' if spec.untaint_control_planes else '0'}",
        # Pinned Fedora mirror for rpm-ostree layering (prepare-k8s-node.sh)
        f"KUBEOPS_FEDORA_MIRROR_BASE={fedora_mirror_base()}",
    ]
    # Progress URL for CP telemetry (derived from join-info base)
    if role == "control-plane" and spec.join_info_url:
        base = spec.join_info_url.rstrip("/")
        if base.endswith("/api/cluster/join-info"):
            base = base[: -len("/api/cluster/join-info")]
        lines.append(
            f"KUBEOPS_PROGRESS_URL={base}/api/cluster/nodes/{hostname}/progress"
        )
    return "\n".join(lines) + "\n"


def render_butane(
    spec: ClusterSpec,
    hostname: str,
    role: str,
    *,
    token: str,
    cert_key: str,
    api_token: str,
    checksums_json: str,
) -> str:
    keys_yaml = "\n".join(f'        - "{_yaml_escape(k)}"' for k in spec.ssh_keys)
    script_b64 = _b64(_load_prepare_script(spec.k8s_version))
    bootstrap_b64 = _b64(BOOTSTRAP_SCRIPT.read_text(encoding="utf-8"))
    platform_b64 = _b64(PLATFORM_INSTALL_SCRIPT.read_text(encoding="utf-8"))
    report_b64 = _b64(REPORT_PROGRESS_SCRIPT.read_text(encoding="utf-8"))
    agent_b64 = _b64(PROGRESS_AGENT_SCRIPT.read_text(encoding="utf-8"))

    password_block = ""
    if spec.password:
        ph = _password_hash(spec.password)
        password_block = f'\n      password_hash: "{ph}"'

    node = next(n for n in spec.nodes if n.hostname == hostname)
    primary = _primary_hostname(spec)
    if role == "control-plane" and hostname == primary:
        bootstrap_role = "primary"
    elif role == "control-plane":
        bootstrap_role = "secondary"
    else:
        bootstrap_role = "worker"

    cluster_env = render_cluster_env(
        spec,
        hostname=hostname,
        role=role,
        bootstrap_role=bootstrap_role,
        advertise_ip=node.ip or "",
        token=token,
        cert_key=cert_key,
        api_token=api_token,
        checksums_json=checksums_json,
    )

    bootstrap_unit = ""
    if spec.auto_bootstrap:
        bootstrap_unit = """
    - name: kubeops-bootstrap.service
      enabled: true
      contents: |
        [Unit]
        Description=KubeOps Engine zero-touch kubeadm bootstrap
        After=network-online.target prepare-k8s-node.service
        Wants=network-online.target prepare-k8s-node.service
        ConditionPathExists=/etc/kubeops/cluster.env
        ConditionPathExists=!/var/lib/k8s-bootstrapped
        [Service]
        Type=oneshot
        RemainAfterExit=yes
        ExecStart=/usr/local/bin/bootstrap-cluster.sh
        TimeoutStartSec=0
        Restart=on-failure
        RestartSec=30
        [Install]
        WantedBy=multi-user.target
"""

    # Platform: all CPs preload images; primary deploys only after ALL CPs Ready
    platform_files = ""
    platform_unit = ""
    if spec.install_kubeops_platform and role == "control-plane":
        platform_files = f"""
    - path: /etc/kubeops/install-platform
      mode: 0644
      contents:
        inline: "1"
    - path: /etc/containers/registries.conf.d/999-kubeops-unqualified.conf
      mode: 0644
      contents:
        inline: |
          unqualified-search-registries = ["localhost", "docker.io"]
          short-name-mode = "permissive"
    - path: /usr/local/bin/install-kubeops-platform.sh
      mode: 0755
      contents:
        source: data:text/plain;base64,{platform_b64}
"""
        # Secondaries stop after image preload (no install marker).
        # Do NOT Requires=kubeops-bootstrap: if bootstrap fails/restarts, Requires
        # cancels platform permanently (dependency failed) and never retries.
        # Trigger via path unit + explicit start from bootstrap after the marker.
        platform_unit = """
    - name: kubeops-platform.path
      enabled: true
      contents: |
        [Unit]
        Description=Start kubeops-platform when bootstrap marker appears
        [Path]
        PathExists=/var/lib/k8s-bootstrapped
        Unit=kubeops-platform.service
        [Install]
        WantedBy=multi-user.target
    - name: kubeops-platform.service
      enabled: true
      contents: |
        [Unit]
        Description=KubeOps Platform (preload images; primary deploys after all CPs Ready)
        After=network-online.target kubeops-bootstrap.service
        Wants=network-online.target
        ConditionPathExists=/etc/kubeops/install-platform
        ConditionPathExists=/var/lib/k8s-bootstrapped
        [Service]
        Type=oneshot
        RemainAfterExit=yes
        ExecStart=/usr/local/bin/install-kubeops-platform.sh
        TimeoutStartSec=0
        Restart=on-failure
        RestartSec=60
        [Install]
        WantedBy=multi-user.target
"""

    # CP-only progress agent + scripts
    progress_files = ""
    progress_units = ""
    if role == "control-plane":
        progress_files = f"""
    - path: /usr/local/bin/report-progress.sh
      mode: 0755
      contents:
        source: data:text/plain;base64,{report_b64}
    - path: /usr/local/bin/kubeops-telemetry-agent.sh
      mode: 0755
      contents:
        source: data:text/plain;base64,{agent_b64}
"""
        progress_units = """
    - name: kubeops-telemetry.service
      enabled: true
      contents: |
        [Unit]
        Description=KubeOps Engine CP telemetry reporter (systemd-only)
        After=network-online.target
        Wants=network-online.target
        ConditionPathExists=/etc/kubeops/cluster.env
        [Service]
        Type=oneshot
        ExecStart=/usr/local/bin/kubeops-telemetry-agent.sh
        [Install]
        WantedBy=multi-user.target
    - name: kubeops-telemetry.timer
      enabled: true
      contents: |
        [Unit]
        Description=KubeOps Engine CP telemetry poll timer
        [Timer]
        OnBootSec=20s
        OnUnitActiveSec=15s
        AccuracySec=5s
        Unit=kubeops-telemetry.service
        [Install]
        WantedBy=timers.target
"""

    fedora_repos = render_fedora_repo_files()

    return f"""variant: fcos
version: 1.5.0
passwd:
  users:
    - name: core
      ssh_authorized_keys:
{keys_yaml}{password_block}
storage:
  files:
    - path: /etc/hostname
      mode: 0644
      overwrite: true
      contents:
        inline: {hostname}
    - path: /etc/sysctl.d/99-kubernetes.conf
      mode: 0644
      contents:
        inline: |
          net.ipv4.ip_forward = 1
          net.bridge.bridge-nf-call-iptables = 1
          net.bridge.bridge-nf-call-ip6tables = 1
    - path: /etc/modules-load.d/k8s.conf
      mode: 0644
      contents:
        inline: |
          overlay
          br_netfilter
    - path: /etc/kubeops/role
      mode: 0644
      contents:
        source: data:text/plain;base64,{_b64(role)}
    - path: /etc/kubeops/cni
      mode: 0644
      contents:
        source: data:text/plain;base64,{_b64(spec.cni)}
    - path: /etc/kubeops/pod-cidr
      mode: 0644
      contents:
        source: data:text/plain;base64,{_b64(spec.pod_cidr or "")}
    - path: /etc/kubeops/k8s-version
      mode: 0644
      contents:
        source: data:text/plain;base64,{_b64(spec.k8s_version)}
    - path: /etc/kubeops/cluster.env
      mode: 0600
      contents:
        source: data:text/plain;base64,{_b64(cluster_env)}
{fedora_repos}    - path: /usr/local/bin/prepare-k8s-node.sh
      mode: 0755
      contents:
        source: data:text/plain;base64,{script_b64}
    - path: /usr/local/bin/bootstrap-cluster.sh
      mode: 0755
      contents:
        source: data:text/plain;base64,{bootstrap_b64}
{platform_files}{progress_files}systemd:
  units:
    - name: prepare-k8s-node.service
      enabled: true
      contents: |
        [Unit]
        Description=Install CRI-O and kubeadm stack (KubeOps Engine)
        After=network-online.target
        Wants=network-online.target
        [Service]
        Type=oneshot
        RemainAfterExit=yes
        ExecStart=/usr/local/bin/prepare-k8s-node.sh
        TimeoutStartSec=0
        Restart=on-failure
        RestartSec=20
        [Install]
        WantedBy=multi-user.target
{bootstrap_unit}{platform_unit}{progress_units}    - name: zincati.service
      mask: true
"""


def compile_butane(bu_text: str, butane_bin: str = "butane") -> str:
    proc = subprocess.run(
        [butane_bin, "--pretty", "--strict"],
        input=bu_text.encode("utf-8"),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace")
        raise RuntimeError(f"butane failed:\n{err}")
    return proc.stdout.decode("utf-8")


def _install_hints(spec: ClusterSpec, serve_base: str, *, api_token: str) -> str:
    q = f"?token={api_token}" if api_token else ""
    lines = [
        (
            "KubeOps Platform: ENABLED — every CP preloads images; primary deploys via kubeops-platform.service "
            "after bootstrap (console :30443)."
            if spec.install_kubeops_platform
            else "KubeOps Platform: disabled (normal cluster only)."
        ),
    ]
    lines += [
        "KubeOps Engine — Ignition install hints (production auth enabled)",
        f"CNI: {spec.cni} (namespace kubeops-cni)",
        f"DNS: kubeops-dns",
        f"Pod CIDR: {spec.pod_cidr}",
        f"Kubernetes: {spec.k8s_version}",
        f"Auto bootstrap: {spec.auto_bootstrap}",
        f"Control-plane endpoint: {spec.control_plane_endpoint}",
        f"Join-info URL: {spec.join_info_url}",
        f"Artifact mirror: {spec.artifact_base_url}",
        f"Bootstrap token TTL: {spec.bootstrap_token_ttl}",
        "",
        "Keep KUBEOPS_API_TOKEN set on the installer host (same value as generated).",
        "Join-info and /artifacts require Authorization: Bearer <token> (or ?token=).",
        "Ignition URLs include ?token= for coreos.inst.ignition_url compatibility.",
        "",
        "After ISO install + reboot, each node will:",
        "  1) install CRI-O + kubeadm (prepare-k8s-node.service)",
        "  2) primary CP: kubeadm init + CNI + relocate CoreDNS, publish join-info",
        "  3) other CPs/workers: poll authenticated join-info and kubeadm join",
        "",
        "Host must keep the installer API up and, for HA, HAProxy/VIP on control_plane_endpoint.",
        "Run once on host before installs: kubeops-ignition artifacts --k8s-version <ver>",
        "",
        "Example kernel args for FCOS live ISO install:",
        "",
    ]
    for n in spec.nodes:
        url = f"{serve_base.rstrip('/')}/ign/{n.hostname}.ign{q}"
        lines.append(f"# {n.hostname} ({n.role} {n.ip or ''})".rstrip())
        lines.append(
            "ignition.platform.id=metal "
            "coreos.inst.install_dev=/dev/vda "
            f"coreos.inst.ignition_url={url}"
        )
        lines.append("")
    return "\n".join(lines)


def generate(
    spec: ClusterSpec,
    out_dir: Path | None = None,
    *,
    serve_base: str = "http://HOST:8787",
    butane_bin: str = "butane",
) -> Path:
    if out_dir is None:
        DEFAULT_OUTPUT.mkdir(parents=True, exist_ok=True)
        base = cluster_output_slug(spec.cluster_name)
        out_dir = DEFAULT_OUTPUT / base
        # Avoid clobbering same-day same-name: append -HHMMSS
        if out_dir.exists():
            stamp = datetime.now(timezone.utc).strftime("%H%M%S")
            out_dir = DEFAULT_OUTPUT / f"{base}-{stamp}"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    token, cert_key = make_bootstrap_secrets()
    api_token = (spec.api_token or "").strip() or generate_api_token()
    spec.api_token = api_token
    if spec.install_kubeops_platform:
        from .platform_bundle import ensure_platform_bundle, resolve_platform_version

        ensure_platform_bundle(version=spec.platform_version)
        # Persist the concrete version that was packaged (latest → X.Y.Z)
        spec.platform_version = resolve_platform_version(spec.platform_version)
    checksums = load_checksums(spec.k8s_version)
    checksums_json = json.dumps(checksums, separators=(",", ":"))

    files: list[str] = []
    for node in spec.nodes:
        bu = render_butane(
            spec,
            node.hostname,
            node.role,
            token=token,
            cert_key=cert_key,
            api_token=api_token,
            checksums_json=checksums_json,
        )
        bu_path = out_dir / f"{node.hostname}.bu"
        ign_path = out_dir / f"{node.hostname}.ign"
        bu_path.write_text(bu, encoding="utf-8")
        ign = compile_butane(bu, butane_bin=butane_bin)
        ign_path.write_text(ign, encoding="utf-8")
        files.extend([bu_path.name, ign_path.name])

    # cluster.json is NOT a secret store — redact bootstrap credentials
    cluster = {
        "cluster_name": spec.cluster_name,
        "cni": spec.cni,
        "pod_cidr": spec.pod_cidr,
        "k8s_version": spec.k8s_version,
        "auto_bootstrap": spec.auto_bootstrap,
        "control_plane_endpoint": spec.control_plane_endpoint,
        "join_info_url": spec.join_info_url,
        "artifact_base_url": spec.artifact_base_url,
        "bootstrap_token_ttl": spec.bootstrap_token_ttl,
        "install_kubeops_platform": spec.install_kubeops_platform,
        "platform_version": spec.platform_version,
        "untaint_control_planes": spec.untaint_control_planes,
        "bootstrap_token": "[redacted]",
        "certificate_key": "[redacted]",
        "api_token_set": bool(api_token),
        "nodes": [n.model_dump() for n in spec.nodes],
        "defaults": DEFAULT_POD_CIDR,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "security": {
            "join_info_auth": "bearer",
            "artifact_auth": "bearer",
            "ignition_token_query": True,
            "primary_only_bootstrap_secrets": True,
            "artifact_checksums": bool(checksums),
        },
    }
    (out_dir / "cluster.json").write_text(
        json.dumps(cluster, indent=2) + "\n", encoding="utf-8"
    )
    # Secret side-channel files (chmod 600) — never commit; output/ is gitignored
    secrets_path = out_dir / ".cluster-secrets.json"
    secrets_path.write_text(
        json.dumps(
            {
                "api_token": api_token,
                "bootstrap_token": token if spec.auto_bootstrap else None,
                "certificate_key": cert_key if spec.auto_bootstrap else None,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    secrets_path.chmod(0o600)
    token_path = out_dir / ".api-token"
    token_path.write_text(api_token + "\n", encoding="utf-8")
    token_path.chmod(0o600)

    (out_dir / "install-hints.txt").write_text(
        _install_hints(spec, serve_base, api_token=api_token), encoding="utf-8"
    )
    files.extend(["cluster.json", "install-hints.txt"])
    (out_dir / "manifest.json").write_text(
        json.dumps({"files": files}, indent=2) + "\n", encoding="utf-8"
    )

    # Seed CP progress rows for the dashboard (pending until /ign fetch)
    try:
        from .progress import seed_progress

        primary = _primary_hostname(spec)
        seed_nodes = []
        for n in spec.nodes:
            if n.role != "control-plane":
                continue
            boot = "primary" if n.hostname == primary else "secondary"
            seed_nodes.append(
                {
                    "hostname": n.hostname,
                    "role": n.role,
                    "ip": n.ip or "",
                    "bootstrap": boot,
                }
            )
        seed_progress(seed_nodes)
    except Exception:  # noqa: BLE001
        pass

    # Retention: only keep the newest N cluster outputs under installer/output/
    if out_dir.parent.resolve() == DEFAULT_OUTPUT.resolve():
        prune_old_cluster_outputs(DEFAULT_OUTPUT, keep=MAX_CLUSTER_OUTPUTS, protect=out_dir)

    return out_dir


def zip_output(dir_path: Path, zip_path: Path | None = None) -> Path:
    """Write date-cluster-name.zip beside the generate directory (excludes secret side-files)."""
    dir_path = Path(dir_path)
    if zip_path is None:
        # dir 20261127-lab-ha → 20261127-lab-ha.zip
        zip_path = dir_path.parent / f"{dir_path.name}.zip"
    zip_path = Path(zip_path)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(dir_path.iterdir()):
            if not p.is_file():
                continue
            # Never put secret side-files into downloadable zips
            if p.name.startswith(".api-token") or p.name.startswith(".cluster-secrets"):
                continue
            zf.write(p, arcname=p.name)
    return zip_path


def find_butane() -> str:
    path = shutil.which("butane")
    if not path:
        raise RuntimeError("butane binary not found in PATH")
    return path
