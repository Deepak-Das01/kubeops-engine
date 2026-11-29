"""KVM host eligibility checks and customized-ISO VM deploy for the GUI."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .iso_builder import DEFAULT_OUTPUT, list_generate_dirs

IMAGES_DIR = Path(os.environ.get("KUBEOPS_LIBVIRT_IMAGES", "/var/lib/libvirt/images"))
STATE_PATH = Path(
    os.environ.get("KUBEOPS_KVM_STATE", "/var/lib/kubeops/kvm-deploy.json")
)
DEFAULT_NETWORK = "k8snet"
DEFAULT_CP_VCPUS = 2
DEFAULT_CP_MEMORY_MB = 4096
DEFAULT_CP_DISK_GB = 30
DEFAULT_W_VCPUS = 2
DEFAULT_W_MEMORY_MB = 4096
DEFAULT_W_DISK_GB = 30

_lock = threading.Lock()
_deploy_thread: threading.Thread | None = None


class KvmDeployError(RuntimeError):
    pass


def _run(cmd: list[str], timeout: int = 15) -> subprocess.CompletedProcess[str]:
    """Run a host command; keep timeouts short so host-check never hangs the GUI."""
    try:
        return subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        return subprocess.CompletedProcess(
            cmd,
            returncode=124,
            stdout=e.stdout or "",
            stderr=(e.stderr or "") + f"\ntimeout after {timeout}s",
        )


def _which(name: str) -> str | None:
    return shutil.which(name)


def resolve_qemu_emulator() -> str | None:
    """Return a usable QEMU/KVM emulator path (Ubuntu or RHEL layout)."""
    for name in ("qemu-system-x86_64", "qemu-kvm"):
        found = _which(name)
        if found:
            return found
    for path in (
        "/usr/libexec/qemu-kvm",
        "/usr/bin/qemu-system-x86_64",
        "/usr/libexec/qemu-system-x86_64",
    ):
        p = Path(path)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def configured_api_vip() -> tuple[str, str]:
    """Return (vip, bridge) from env, lab-network state, or HAProxy config."""
    vip = (os.environ.get("KUBEOPS_API_VIP") or "").strip()
    bridge = (os.environ.get("KUBEOPS_VIP_BRIDGE") or "virbr-k8s").strip() or "virbr-k8s"
    lab_path = Path(os.environ.get("KUBEOPS_LAB_NETWORK", "/etc/kubeops/lab-network.json"))
    if lab_path.is_file():
        try:
            data = json.loads(lab_path.read_text(encoding="utf-8"))
            if not vip:
                vip = str(data.get("vip") or "").strip()
            bridge = str(data.get("bridge") or bridge).strip() or bridge
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    if not vip:
        hap = Path("/etc/haproxy/haproxy.cfg")
        if hap.is_file():
            try:
                m = re.search(
                    r"^\s*bind\s+(\d+\.\d+\.\d+\.\d+):6443",
                    hap.read_text(encoding="utf-8"),
                    re.M,
                )
                if m:
                    vip = m.group(1)
            except OSError:
                pass
    if not vip:
        vip = "192.168.200.5"
    return vip, bridge


def _read_first(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def short_name(hostname: str) -> str:
    h = (hostname or "").strip().lower().rstrip(".")
    return h.split(".", 1)[0] if h else h


def _load_state() -> dict[str, Any]:
    if not STATE_PATH.is_file():
        return {"phase": "idle", "vms": {}, "updated_at": None}
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"phase": "idle", "vms": {}, "updated_at": None}


def _save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(STATE_PATH)
    try:
        os.chmod(STATE_PATH, 0o600)
    except OSError:
        pass


def dhcp_reservations(network: str = DEFAULT_NETWORK) -> list[dict[str, str]]:
    """Parse libvirt network DHCP static hosts (mac/name/ip)."""
    if not _which("virsh"):
        return []
    cp = _run(["virsh", "net-dumpxml", network])
    if cp.returncode != 0 or not cp.stdout.strip():
        return []
    try:
        root = ET.fromstring(cp.stdout)
    except ET.ParseError:
        return []
    out: list[dict[str, str]] = []
    for host in root.findall(".//dhcp/host"):
        mac = (host.get("mac") or "").lower()
        name = (host.get("name") or "").lower()
        ip = host.get("ip") or ""
        if mac and ip:
            out.append({"mac": mac, "name": name, "ip": ip})
    return out


def resolve_mac(hostname: str, ip: str | None, reservations: list[dict[str, str]]) -> str:
    short = short_name(hostname)
    fqdn = hostname.strip().lower().rstrip(".")
    for r in reservations:
        n = r.get("name") or ""
        if n and (n == fqdn or short_name(n) == short):
            return r["mac"]
        if ip and r.get("ip") == ip:
            return r["mac"]
    # Deterministic fallback from last IPv4 octet when possible
    if ip and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip):
        last = int(ip.split(".")[-1]) & 0xFF
        return f"52:54:00:c1:ee:{last:02x}"
    # hash short name
    h = sum(ord(c) for c in short) & 0xFFFF
    return f"52:54:00:c1:{(h >> 8) & 0xFF:02x}:{h & 0xFF:02x}"


def host_check(plan_totals: dict[str, int] | None = None) -> dict[str, Any]:
    """Collect host inventory + eligibility for KVM cluster deploy."""
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str, required: bool = True) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "required": required})

    # OS
    os_name = ""
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                os_name = line.split("=", 1)[1].strip().strip('"')
                break
    except OSError:
        os_name = "unknown"
    add("os", True, os_name or "linux", required=False)

    # CPU / virt
    cpus = os.cpu_count() or 0
    model = ""
    flags = ""
    try:
        cpuinfo = Path("/proc/cpuinfo").read_text(encoding="utf-8")
        for line in cpuinfo.splitlines():
            if line.startswith("model name") and not model:
                model = line.split(":", 1)[1].strip()
            if line.startswith("flags") and not flags:
                flags = line.split(":", 1)[1].strip()
    except OSError:
        pass
    has_vmx = "vmx" in flags.split()
    has_svm = "svm" in flags.split()
    virt_ok = has_vmx or has_svm
    add(
        "cpu_virtualization",
        virt_ok,
        f"{cpus} CPUs · {model or 'unknown'} · "
        + ("VT-x" if has_vmx else "AMD-V" if has_svm else "no vmx/svm"),
    )
    kvm_mod = Path("/dev/kvm").exists()
    add("kvm_device", kvm_mod, "/dev/kvm present" if kvm_mod else "/dev/kvm missing")
    nested = _read_first("/sys/module/kvm_intel/parameters/nested") or _read_first(
        "/sys/module/kvm_amd/parameters/nested"
    )
    add(
        "nested_virt",
        True,
        f"nested={nested or 'n/a'}",
        required=False,
    )

    # Memory
    mem_total_kb = mem_avail_kb = 0
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                mem_total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                mem_avail_kb = int(line.split()[1])
    except (OSError, ValueError):
        pass
    mem_total_mb = mem_total_kb // 1024
    mem_avail_mb = mem_avail_kb // 1024
    add(
        "memory",
        mem_total_mb >= 8192,
        f"total {mem_total_mb} MiB · available {mem_avail_mb} MiB",
    )

    # Disk for images
    images = IMAGES_DIR
    images.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(str(images))
    free_gb = usage.free // (1024**3)
    add(
        "disk_images",
        free_gb >= 40,
        f"{images} · {free_gb} GiB free of {usage.total // (1024**3)} GiB",
    )

    # Tools (RHEL uses /usr/libexec/qemu-kvm instead of qemu-system-x86_64 on PATH)
    qemu_emu = resolve_qemu_emulator()
    tools = {
        "virsh": _which("virsh"),
        "virt-install": _which("virt-install"),
        "qemu-img": _which("qemu-img"),
        "qemu-system-x86_64": qemu_emu,
    }
    for name, path in tools.items():
        label = name
        if name == "qemu-system-x86_64":
            label = "qemu emulator (qemu-system-x86_64 or /usr/libexec/qemu-kvm)"
        add(
            f"tool_{name.replace('-', '_')}",
            bool(path),
            path or f"{label} not found",
        )

    # libvirt service
    libvirt_ok = False
    libvirt_detail = "libvirtd inactive"
    if tools["virsh"]:
        cp = _run(["virsh", "version"])
        libvirt_ok = cp.returncode == 0
        libvirt_detail = "libvirt reachable" if libvirt_ok else (cp.stderr or cp.stdout or "virsh failed")[:200]
    add("libvirt", libvirt_ok, libvirt_detail)

    # network
    net_ok = False
    net_detail = f"{DEFAULT_NETWORK} missing"
    reservations: list[dict[str, str]] = []
    if tools["virsh"] and libvirt_ok:
        cp = _run(["virsh", "net-info", DEFAULT_NETWORK])
        if cp.returncode == 0:
            # virsh net-info: "Active:         yes"
            after = cp.stdout.lower().split("active:", 1)[-1].strip()
            active = after.startswith("yes")
            net_ok = active
            reservations = dhcp_reservations(DEFAULT_NETWORK)
            net_detail = (
                f"{DEFAULT_NETWORK} active · {len(reservations)} DHCP reservations"
                if active
                else f"{DEFAULT_NETWORK} defined but inactive"
            )
        else:
            net_detail = f"{DEFAULT_NETWORK} not defined (virsh net-define k8snet.xml)"
    add("network_k8snet", net_ok, net_detail)

    # API VIP (from lab-network.json / KUBEOPS_API_VIP / HAProxy cfg — not hard-coded .5)
    vip, vip_bridge = configured_api_vip()
    vip_ok = False
    vip_detail = f"{vip} not on {vip_bridge}"
    try:
        cp = _run(["ip", "-4", "addr", "show", "dev", vip_bridge], timeout=10)
        if cp.returncode != 0:
            vip_detail = f"bridge {vip_bridge} missing"
        else:
            vip_ok = f"inet {vip}/" in (cp.stdout or "")
            vip_detail = (
                f"{vip} present on {vip_bridge}"
                if vip_ok
                else f"{vip} not on {vip_bridge} (Apply Lab network or: KUBEOPS_API_VIP={vip} ./scripts/04-setup-haproxy-vip.sh)"
            )
    except Exception as e:  # noqa: BLE001
        vip_detail = f"VIP check failed: {e}"
    # Required so a missing/wrong VIP surfaces in the badge and expands the checklist
    add("api_vip", vip_ok, vip_detail, required=True)

    required_failed = [c for c in checks if c["required"] and not c["ok"]]
    eligible = len(required_failed) == 0

    plan_fit: dict[str, Any] | None = None
    if plan_totals:
        need_vcpu = int(plan_totals.get("vcpus") or 0)
        need_mem = int(plan_totals.get("memory_mb") or 0)
        need_disk = int(plan_totals.get("disk_gb") or 0)
        n_nodes = int(plan_totals.get("nodes") or 0) or max(1, need_disk // 30)
        # Leave headroom for hypervisor
        cpu_ok = need_vcpu <= max(1, cpus - 1)
        mem_ok = need_mem + 2048 <= mem_avail_mb if mem_avail_mb else need_mem + 2048 <= mem_total_mb
        # qcow2 is sparse: do NOT require free == sum(disk_gb). Need working room
        # for ISO staging + early growth (~5 GiB/VM + 10 GiB headroom), warn if
        # undercommitted vs virtual size.
        sparse_need = max(20, n_nodes * 5 + 10)
        disk_ok = free_gb >= sparse_need
        disk_warn = free_gb < need_disk
        plan_fit = {
            "vcpus": {"need": need_vcpu, "have": cpus, "ok": cpu_ok},
            "memory_mb": {
                "need": need_mem,
                "have_available": mem_avail_mb,
                "ok": mem_ok,
            },
            "disk_gb": {
                "need": need_disk,
                "sparse_need": sparse_need,
                "have_free": free_gb,
                "ok": disk_ok,
                "warning": (
                    f"Free {free_gb} GiB < virtual {need_disk} GiB (OK for sparse qcow2; "
                    f"monitor growth)"
                    if disk_ok and disk_warn
                    else None
                ),
            },
            "ok": cpu_ok and mem_ok and disk_ok,
        }
        if not plan_fit["ok"]:
            eligible = False

    return {
        "eligible": eligible and (plan_fit["ok"] if plan_fit else eligible),
        "checks": checks,
        "host": {
            "hostname": socket_hostname(),
            "os": os_name,
            "cpus": cpus,
            "cpu_model": model,
            "memory_mb": mem_total_mb,
            "memory_available_mb": mem_avail_mb,
            "disk_free_gb": free_gb,
            "images_dir": str(images),
            "network": DEFAULT_NETWORK,
            "dhcp_reservations": reservations,
            "tools": tools,
        },
        "plan_fit": plan_fit,
        "blocking": [c["name"] for c in required_failed]
        + (
            [
                k
                for k, v in (plan_fit or {}).items()
                if isinstance(v, dict) and not v.get("ok", True)
            ]
            if plan_fit and not plan_fit.get("ok")
            else []
        ),
    }


def socket_hostname() -> str:
    try:
        import socket

        return socket.gethostname()
    except OSError:
        return "localhost"


def _role_defaults(role: str) -> tuple[int, int, int]:
    if role == "control-plane":
        return DEFAULT_CP_VCPUS, DEFAULT_CP_MEMORY_MB, DEFAULT_CP_DISK_GB
    return DEFAULT_W_VCPUS, DEFAULT_W_MEMORY_MB, DEFAULT_W_DISK_GB


def list_deploy_plans() -> dict[str, Any]:
    """ISO runs that have at least one .iso, with default VM sizing from cluster.json."""
    reservations = dhcp_reservations()
    plans: list[dict[str, Any]] = []
    for row in list_generate_dirs():
        iso_files = row.get("iso_files") or []
        if not iso_files:
            continue
        gen = Path(row["dir"])
        nodes_meta: list[dict[str, Any]] = []
        cluster = {}
        cj = gen / "cluster.json"
        if cj.is_file():
            try:
                cluster = json.loads(cj.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                cluster = {}
        by_host = {n.get("hostname"): n for n in (cluster.get("nodes") or []) if n.get("hostname")}
        for iso_name in iso_files:
            hostname = iso_name[: -len(".iso")] if iso_name.endswith(".iso") else iso_name
            meta = by_host.get(hostname) or {}
            role = meta.get("role") or "worker"
            short = short_name(hostname)
            if not meta.get("role") and (
                short.startswith("c0")
                or short.startswith("cp")
                or short.startswith("control")
            ):
                role = "control-plane"
            ip = meta.get("ip")
            vcpus, mem, disk = _role_defaults(role)
            mac = resolve_mac(hostname, ip, reservations)
            dhcp_ip = ""
            for r in reservations:
                if (r.get("mac") or "").lower() == (mac or "").lower():
                    dhcp_ip = r.get("ip") or ""
                    break
                n = (r.get("name") or "").lower()
                if n and (n == hostname.lower() or short_name(n) == short_name(hostname)):
                    dhcp_ip = r.get("ip") or ""
                    break
            ip_mismatch = bool(ip and dhcp_ip and ip != dhcp_ip)
            iso_path = gen / iso_name
            nodes_meta.append(
                {
                    "hostname": hostname,
                    "vm_name": short_name(hostname),
                    "role": role,
                    "ip": ip,
                    "dhcp_ip": dhcp_ip or None,
                    "ip_mismatch": ip_mismatch,
                    "mac": mac,
                    "iso": iso_name,
                    "iso_path": str(iso_path),
                    "iso_size_bytes": iso_path.stat().st_size if iso_path.is_file() else 0,
                    "vcpus": vcpus,
                    "memory_mb": mem,
                    "disk_gb": disk,
                    "warning": (
                        f"Ignition IP {ip} ≠ live DHCP {dhcp_ip} for MAC {mac} — "
                        f"Apply Lab network / regenerate before deploy"
                        if ip_mismatch
                        else None
                    ),
                }
            )
        totals = {
            "vcpus": sum(n["vcpus"] for n in nodes_meta),
            "memory_mb": sum(n["memory_mb"] for n in nodes_meta),
            "disk_gb": sum(n["disk_gb"] for n in nodes_meta),
            "nodes": len(nodes_meta),
        }
        plans.append(
            {
                "id": row["id"],
                "dir": row["dir"],
                "cluster_name": row.get("cluster_name") or cluster.get("cluster_name"),
                "nodes": nodes_meta,
                "totals": totals,
                "mtime": row.get("mtime"),
            }
        )
    return {"plans": plans, "defaults": {
        "control-plane": {"vcpus": DEFAULT_CP_VCPUS, "memory_mb": DEFAULT_CP_MEMORY_MB, "disk_gb": DEFAULT_CP_DISK_GB},
        "worker": {"vcpus": DEFAULT_W_VCPUS, "memory_mb": DEFAULT_W_MEMORY_MB, "disk_gb": DEFAULT_W_DISK_GB},
        "network": DEFAULT_NETWORK,
        "images_dir": str(IMAGES_DIR),
    }}


@dataclass
class VmSpec:
    hostname: str
    vm_name: str
    role: str
    ip: str | None
    mac: str
    iso_path: Path
    vcpus: int
    memory_mb: int
    disk_gb: int


def _dom_state(name: str) -> str:
    cp = _run(["virsh", "domstate", name])
    if cp.returncode != 0:
        return "missing"
    return (cp.stdout or "").strip().lower() or "unknown"


def _undefine_vm(name: str) -> None:
    st = _dom_state(name)
    if st == "missing":
        return
    if st == "running":
        _run(["virsh", "destroy", name])
    _run(["virsh", "undefine", name, "--nvram"])
    _run(["virsh", "undefine", name])


def _eject_cdrom(name: str) -> None:
    for target in ("sda", "hdc", "hda", "sdb"):
        cp = _run(
            ["virsh", "change-media", name, target, "--eject", "--config", "--live"],
            timeout=30,
        )
        if cp.returncode == 0:
            return
    # Fallback: dumpxml find cdrom target
    cp = _run(["virsh", "dumpxml", name])
    if cp.returncode != 0:
        return
    for m in re.finditer(r"device='cdrom'[\s\S]*?<target[^>]*dev='([^']+)'", cp.stdout):
        target = m.group(1)
        _run(
            ["virsh", "change-media", name, target, "--eject", "--config", "--live"],
            timeout=30,
        )


def _create_one(vm: VmSpec, network: str, log: list[str]) -> None:
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    disk = IMAGES_DIR / f"{vm.vm_name}.qcow2"
    staged_iso = IMAGES_DIR / f"{vm.hostname}.iso"
    # Stage ISO into libvirt images (permissions / SELinux friendly).
    # Compare size AND mtime — customized FCOS ISOs are often identical in size
    # across regenerates, so size-only checks reuse a stale Ignition payload.
    if vm.iso_path.is_file():
        src = vm.iso_path.stat()
        need_copy = True
        if staged_iso.is_file():
            dst = staged_iso.stat()
            need_copy = dst.st_size != src.st_size or dst.st_mtime < src.st_mtime
        if need_copy:
            shutil.copy2(vm.iso_path, staged_iso)
            try:
                os.chmod(staged_iso, 0o644)
            except OSError:
                pass
            log.append(f"staged ISO {staged_iso.name} from {vm.iso_path}")
    else:
        raise KvmDeployError(f"ISO missing: {vm.iso_path}")

    _undefine_vm(vm.vm_name)
    if disk.exists():
        disk.unlink()
    cp = _run(["qemu-img", "create", "-f", "qcow2", str(disk), f"{vm.disk_gb}G"], timeout=120)
    if cp.returncode != 0:
        raise KvmDeployError(f"qemu-img failed for {vm.vm_name}: {cp.stderr or cp.stdout}")

    cmd = [
        "virt-install",
        "--name",
        vm.vm_name,
        "--memory",
        str(vm.memory_mb),
        "--vcpus",
        str(vm.vcpus),
        "--cpu",
        "host-passthrough",
        "--disk",
        f"path={disk},format=qcow2,bus=virtio,cache=none",
        "--network",
        f"network={network},mac={vm.mac},model=virtio",
        "--cdrom",
        str(staged_iso),
        "--boot",
        "cdrom,hd",
        "--graphics",
        "none",
        "--console",
        "pty,target_type=serial",
        "--noautoconsole",
        "--os-variant",
        "fedora41",
        "--wait",
        "-1",
    ]
    log.append(f"virt-install {vm.vm_name} ({vm.vcpus} vCPU / {vm.memory_mb} MiB / {vm.disk_gb}G)")
    cp = _run(cmd, timeout=180)
    # virt-install --wait=-1 returns after domain starts; non-zero can still mean running
    st = _dom_state(vm.vm_name)
    if st == "missing":
        raise KvmDeployError(
            f"virt-install failed for {vm.vm_name}: {(cp.stderr or cp.stdout or '')[:400]}"
        )
    log.append(f"{vm.vm_name} state={st}")


def _post_install_watch(vm_names: list[str], state: dict[str, Any]) -> None:
    """Eject CD after FCOS install (domain shut off), then boot from disk."""
    pending = set(vm_names)
    deadline = time.time() + 45 * 60
    while pending and time.time() < deadline:
        for name in list(pending):
            st = _dom_state(name)
            with _lock:
                vms = state.setdefault("vms", {})
                if name in vms:
                    vms[name]["libvirt_state"] = st
                    if st == "shut off":
                        vms[name]["phase"] = "installed"
                        vms[name]["detail"] = "ISO install finished — ejecting CD and starting from disk"
                _save_state(state)
            if st == "shut off":
                _eject_cdrom(name)
                # Prefer HD boot
                _run(["virsh", "start", name])
                time.sleep(2)
                _eject_cdrom(name)
                with _lock:
                    if name in state.get("vms", {}):
                        state["vms"][name]["phase"] = "running"
                        state["vms"][name]["detail"] = "Running from disk — continue on Monitor Host"
                        state["vms"][name]["libvirt_state"] = _dom_state(name)
                        _save_state(state)
                pending.discard(name)
            elif st == "running":
                # Still installing from CD — leave it
                with _lock:
                    if name in state.get("vms", {}):
                        state["vms"][name]["phase"] = "installing"
                        state["vms"][name]["detail"] = "Installing from customized ISO (cdrom)"
                        _save_state(state)
        if pending:
            time.sleep(15)
    with _lock:
        if state.get("phase") == "deploying":
            all_run = all(
                (state.get("vms") or {}).get(n, {}).get("phase") == "running" for n in vm_names
            )
            state["phase"] = "ready" if all_run and not pending else "deployed"
            state["detail"] = (
                "All VMs running from disk — open Monitor Host for engine install progress"
                if state["phase"] == "ready"
                else "Deploy finished; some VMs still installing — refresh status"
            )
            _save_state(state)


def deploy_vms(
    run_id: str,
    nodes: list[dict[str, Any]],
    network: str = DEFAULT_NETWORK,
    replace: bool = True,
) -> dict[str, Any]:
    global _deploy_thread
    with _lock:
        st = _load_state()
        if st.get("phase") == "deploying" and _deploy_thread and _deploy_thread.is_alive():
            raise KvmDeployError("A deploy is already in progress")

    hc = host_check()
    if not hc["eligible"]:
        raise KvmDeployError(
            "Host is not eligible for KVM deploy: " + ", ".join(hc.get("blocking") or [])
        )

    gen = Path(DEFAULT_OUTPUT) / Path(run_id).name
    if not gen.is_dir():
        raise KvmDeployError(f"run not found: {run_id}")

    specs: list[VmSpec] = []
    for n in nodes:
        hostname = str(n["hostname"])
        iso_name = n.get("iso") or f"{hostname}.iso"
        iso_path = Path(n.get("iso_path") or (gen / iso_name))
        if not iso_path.is_file():
            # try basename in gen dir
            iso_path = gen / Path(iso_name).name
        if not iso_path.is_file():
            raise KvmDeployError(f"ISO not found for {hostname}: {iso_path}")
        vcpus = max(1, min(64, int(n.get("vcpus") or DEFAULT_CP_VCPUS)))
        memory_mb = max(1024, min(262144, int(n.get("memory_mb") or DEFAULT_CP_MEMORY_MB)))
        # snap memory to 256 MiB steps
        memory_mb = (memory_mb // 256) * 256
        disk_gb = max(20, min(500, int(n.get("disk_gb") or DEFAULT_CP_DISK_GB)))
        vm_name = short_name(n.get("vm_name") or hostname)
        mac = (n.get("mac") or "").lower() or resolve_mac(hostname, n.get("ip"), dhcp_reservations(network))
        specs.append(
            VmSpec(
                hostname=hostname,
                vm_name=vm_name,
                role=str(n.get("role") or "worker"),
                ip=n.get("ip"),
                mac=mac,
                iso_path=iso_path,
                vcpus=vcpus,
                memory_mb=memory_mb,
                disk_gb=disk_gb,
            )
        )

    # Block deploy when Ignition advertise IP ≠ live DHCP reservation for the MAC
    reservations = dhcp_reservations(network)
    mismatches: list[str] = []
    for s in specs:
        if not s.ip or not s.mac:
            continue
        dhcp_ip = ""
        for r in reservations:
            if (r.get("mac") or "").lower() == s.mac.lower():
                dhcp_ip = r.get("ip") or ""
                break
        if dhcp_ip and dhcp_ip != s.ip:
            mismatches.append(f"{s.hostname}: ignition={s.ip} dhcp={dhcp_ip} mac={s.mac}")
    if mismatches:
        raise KvmDeployError(
            "Ignition IP does not match live k8snet DHCP (re-Generate / Apply Lab network "
            "before Deploy): " + "; ".join(mismatches)
        )

    totals = {
        "vcpus": sum(s.vcpus for s in specs),
        "memory_mb": sum(s.memory_mb for s in specs),
        "disk_gb": sum(s.disk_gb for s in specs),
    }
    fit = host_check({**totals, "nodes": len(specs)})
    pf = fit.get("plan_fit") or {}
    if pf and not pf.get("ok"):
        parts = []
        for key in ("vcpus", "memory_mb", "disk_gb"):
            item = pf.get(key) or {}
            if isinstance(item, dict) and not item.get("ok", True):
                if key == "disk_gb":
                    parts.append(
                        f"disk: need ~{item.get('sparse_need')} GiB working space "
                        f"for sparse qcow2 (virtual {item.get('need')} GiB), "
                        f"have {item.get('have_free')} GiB free"
                    )
                elif key == "memory_mb":
                    parts.append(
                        f"memory: need {item.get('need')} MiB + 2 GiB host, "
                        f"have {item.get('have_available')} MiB available"
                    )
                else:
                    parts.append(
                        f"vcpus: need {item.get('need')}, have {item.get('have')}"
                    )
        raise KvmDeployError(
            "Host resources insufficient for selected VM sizes"
            + (": " + "; ".join(parts) if parts else "")
        )

    state: dict[str, Any] = {
        "phase": "deploying",
        "run_id": run_id,
        "network": network,
        "detail": "Creating VMs from customized ISOs…",
        "log": [],
        "vms": {
            s.vm_name: {
                "hostname": s.hostname,
                "vm_name": s.vm_name,
                "role": s.role,
                "ip": s.ip,
                "mac": s.mac,
                "vcpus": s.vcpus,
                "memory_mb": s.memory_mb,
                "disk_gb": s.disk_gb,
                "phase": "pending",
                "detail": "queued",
                "libvirt_state": "missing",
            }
            for s in specs
        },
    }
    with _lock:
        _save_state(state)

    def worker() -> None:
        log: list[str] = []
        try:
            for s in specs:
                with _lock:
                    cur = _load_state()
                    cur["vms"][s.vm_name]["phase"] = "creating"
                    cur["vms"][s.vm_name]["detail"] = "virt-install starting"
                    cur["log"] = log
                    _save_state(cur)
                try:
                    if not replace and _dom_state(s.vm_name) != "missing":
                        raise KvmDeployError(f"VM {s.vm_name} already exists")
                    _create_one(s, network, log)
                    with _lock:
                        cur = _load_state()
                        cur["vms"][s.vm_name]["phase"] = "installing"
                        cur["vms"][s.vm_name]["detail"] = "ISO install in progress"
                        cur["vms"][s.vm_name]["libvirt_state"] = _dom_state(s.vm_name)
                        cur["log"] = log
                        _save_state(cur)
                except Exception as e:  # noqa: BLE001
                    with _lock:
                        cur = _load_state()
                        cur["vms"][s.vm_name]["phase"] = "failed"
                        cur["vms"][s.vm_name]["detail"] = str(e)[:400]
                        cur["phase"] = "failed"
                        cur["detail"] = f"Failed on {s.vm_name}"
                        cur["log"] = log
                        _save_state(cur)
                    return
            with _lock:
                cur = _load_state()
                cur["phase"] = "deploying"
                cur["detail"] = "VMs created — waiting for ISO install / disk boot"
                cur["log"] = log
                _save_state(cur)
            _post_install_watch([s.vm_name for s in specs], cur)
        except Exception as e:  # noqa: BLE001
            with _lock:
                cur = _load_state()
                cur["phase"] = "failed"
                cur["detail"] = str(e)[:400]
                _save_state(cur)

    _deploy_thread = threading.Thread(target=worker, name="kubeops-kvm-deploy", daemon=True)
    _deploy_thread.start()
    return {"ok": True, "state": _load_state()}


def deploy_status() -> dict[str, Any]:
    state = _load_state()
    # Refresh libvirt states
    vms = state.get("vms") or {}
    changed = False
    ready_count = 0
    for name, info in vms.items():
        st = _dom_state(name)
        if info.get("libvirt_state") != st:
            info["libvirt_state"] = st
            changed = True
        if info.get("phase") == "running" or st == "running":
            # If running and still marked installing for long, keep installing until eject path
            if st == "running" and info.get("phase") in ("running", "installing", "installed"):
                if info.get("phase") == "running":
                    ready_count += 1
        if st == "shut off" and info.get("phase") == "installing":
            info["phase"] = "installed"
            info["detail"] = "Install finished (shut off) — waiting for eject/start"
            changed = True
    if changed:
        with _lock:
            _save_state(state)
    all_ready = bool(vms) and all(
        (i.get("phase") == "running" and i.get("libvirt_state") == "running") for i in vms.values()
    )
    if all_ready and state.get("phase") in ("deploying", "deployed"):
        state["phase"] = "ready"
        state["detail"] = "All VMs running — open Monitor Host for engine installation progress"
        with _lock:
            _save_state(state)
    state["goto_monitor"] = state.get("phase") == "ready" or all_ready
    state["host"] = host_check().get("host")
    return state


def _known_vm_names() -> list[str]:
    """VM names from last deploy state, else lab-network short hostnames present in libvirt."""
    state = _load_state()
    names = [n for n in (state.get("vms") or {}).keys() if n]
    if names:
        return sorted(set(names))
    try:
        from .lab_network import load_lab_network

        hosts = load_lab_network().get("hosts") or []
        candidates = [
            short_name(h.get("hostname") or "")
            for h in hosts
            if h.get("enabled") and h.get("hostname")
        ]
    except Exception:  # noqa: BLE001
        candidates = []
    found: list[str] = []
    for name in candidates:
        if name and _dom_state(name) != "missing":
            found.append(name)
    return sorted(set(found))


def manage_cluster_vms(action: str) -> dict[str, Any]:
    """stop | start | destroy all known cluster VMs."""
    action = (action or "").strip().lower()
    if action not in {"stop", "start", "destroy"}:
        raise KvmDeployError("action must be stop, start, or destroy")
    if not _which("virsh"):
        raise KvmDeployError("virsh not found")

    names = _known_vm_names()
    if not names:
        raise KvmDeployError("no cluster VMs found (deploy first, or none matching lab network)")

    results: list[dict[str, Any]] = []
    with _lock:
        state = _load_state()
        vms = state.setdefault("vms", {})

        for name in names:
            before = _dom_state(name)
            entry: dict[str, Any] = {"vm": name, "before": before, "ok": True, "action": action}
            try:
                if action == "stop":
                    if before == "running":
                        # Graceful ACPI shutdown; hard-stop if still up shortly after
                        _run(["virsh", "shutdown", name], timeout=30)
                        for _ in range(20):
                            if _dom_state(name) != "running":
                                break
                            time.sleep(0.5)
                        if _dom_state(name) == "running":
                            _run(["virsh", "destroy", name], timeout=30)
                    elif before == "missing":
                        entry["ok"] = False
                        entry["detail"] = "domain missing"
                    # already shut off → no-op
                elif action == "start":
                    if before in {"shut off", "crashed"}:
                        cp = _run(["virsh", "start", name], timeout=60)
                        if cp.returncode != 0:
                            raise KvmDeployError(
                                (cp.stderr or cp.stdout or "virsh start failed").strip()[:300]
                            )
                    elif before == "running":
                        entry["detail"] = "already running"
                    elif before == "missing":
                        entry["ok"] = False
                        entry["detail"] = "domain missing"
                elif action == "destroy":
                    if before != "missing":
                        _undefine_vm(name)
                    disk = IMAGES_DIR / f"{name}.qcow2"
                    if disk.is_file():
                        disk.unlink()
                        entry["disk_removed"] = str(disk)
                    vms.pop(name, None)
            except Exception as e:  # noqa: BLE001
                entry["ok"] = False
                entry["detail"] = str(e)[:300]
            entry["after"] = _dom_state(name)
            if name in vms and action != "destroy":
                vms[name]["libvirt_state"] = entry["after"]
                if action == "stop" and entry["after"] in {"shut off", "crashed"}:
                    vms[name]["phase"] = "stopped"
                    vms[name]["detail"] = "Shut down from Deploy status"
                elif action == "start" and entry["after"] == "running":
                    vms[name]["phase"] = "running"
                    vms[name]["detail"] = "Started from Deploy status"
            results.append(entry)

        if action == "destroy":
            state["vms"] = {}
            state["phase"] = "idle"
            state["detail"] = "All cluster VMs destroyed"
            state["goto_monitor"] = False
        elif action == "stop":
            state["detail"] = "Cluster VMs stop requested"
            if state.get("phase") == "ready":
                state["phase"] = "stopped"
            state["goto_monitor"] = False
        elif action == "start":
            state["detail"] = "Cluster VMs start requested"
        _save_state(state)

    ok_n = sum(1 for r in results if r.get("ok"))
    return {
        "ok": ok_n == len(results),
        "action": action,
        "results": results,
        "message": f"{action}: {ok_n}/{len(results)} VMs ok",
        "state": deploy_status(),
    }
