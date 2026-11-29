"""Lab network editor: fixed-MAC DHCP (k8snet) + HAProxy VIP backends."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


NETWORK_NAME = "k8snet"
BRIDGE = "virbr-k8s"
STATE_PATH = Path(os.environ.get("KUBEOPS_LAB_NETWORK", "/etc/kubeops/lab-network.json"))
HAPROXY_CFG = Path("/etc/haproxy/haproxy.cfg")
REPO_K8SNET = Path(__file__).resolve().parents[2] / "k8snet.xml"

# Canonical immutable MAC pool (10 slots).
# Immutable MAC pool. default_ip is only a fallback when Generate omits an IP —
# never overwrite a node advertise IP from Ignition. Worker defaults sit at .130+
# so they do not collide with common CP addresses (.100–.120).
MAC_POOL: list[dict[str, str]] = [
    {"mac": "52:54:00:c1:01:01", "role": "control-plane", "default_hostname": "c01.kubeops.com", "default_ip": "192.168.200.100"},
    {"mac": "52:54:00:c1:01:02", "role": "control-plane", "default_hostname": "c02.kubeops.com", "default_ip": "192.168.200.110"},
    {"mac": "52:54:00:c1:01:03", "role": "control-plane", "default_hostname": "c03.kubeops.com", "default_ip": "192.168.200.120"},
    {"mac": "52:54:00:c1:01:10", "role": "worker", "default_hostname": "w01.kubeops.com", "default_ip": "192.168.200.130"},
    {"mac": "52:54:00:c1:01:11", "role": "worker", "default_hostname": "w02.kubeops.com", "default_ip": "192.168.200.131"},
    {"mac": "52:54:00:c1:01:12", "role": "worker", "default_hostname": "", "default_ip": "192.168.200.132"},
    {"mac": "52:54:00:c1:01:13", "role": "worker", "default_hostname": "", "default_ip": "192.168.200.133"},
    {"mac": "52:54:00:c1:01:14", "role": "worker", "default_hostname": "", "default_ip": "192.168.200.134"},
    {"mac": "52:54:00:c1:01:04", "role": "control-plane", "default_hostname": "", "default_ip": "192.168.200.103"},
    {"mac": "52:54:00:c1:01:05", "role": "control-plane", "default_hostname": "", "default_ip": "192.168.200.104"},
]

DEFAULT_GATEWAY = "192.168.200.1"
DEFAULT_NETMASK = "255.255.255.0"
DEFAULT_DHCP_START = "192.168.200.150"
DEFAULT_DHCP_END = "192.168.200.200"
DEFAULT_VIP = "192.168.200.5"
DEFAULT_VIP_PREFIX = 24


class LabNetworkError(RuntimeError):
    pass


def _run(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=timeout)


def _default_hosts() -> list[dict[str, Any]]:
    """Full 10-slot MAC pool; UI only shows enabled rows (filled by Generate Ignition)."""
    hosts = []
    for slot in MAC_POOL:
        hosts.append(
            {
                "mac": slot["mac"],
                "hostname": "",
                "role": slot["role"],
                "ip": "",
                "haproxy_cp": False,
                "enabled": False,
            }
        )
    return hosts


def _default_model() -> dict[str, Any]:
    return {
        "network_name": NETWORK_NAME,
        "bridge": BRIDGE,
        "gateway": DEFAULT_GATEWAY,
        "netmask": DEFAULT_NETMASK,
        "dhcp_start": DEFAULT_DHCP_START,
        "dhcp_end": DEFAULT_DHCP_END,
        "vip": DEFAULT_VIP,
        "vip_prefix": DEFAULT_VIP_PREFIX,
        "hosts": _default_hosts(),
        "mac_pool": [s["mac"] for s in MAC_POOL],
    }


def _parse_net_xml(xml_text: str) -> dict[str, Any]:
    root = ET.fromstring(xml_text)
    uuid = (root.findtext("uuid") or "").strip()
    ip_el = root.find("ip")
    gateway = ip_el.get("address") if ip_el is not None else DEFAULT_GATEWAY
    netmask = ip_el.get("netmask") if ip_el is not None else DEFAULT_NETMASK
    dhcp_start = DEFAULT_DHCP_START
    dhcp_end = DEFAULT_DHCP_END
    by_mac: dict[str, dict[str, str]] = {}
    if ip_el is not None:
        dhcp = ip_el.find("dhcp")
        if dhcp is not None:
            rng = dhcp.find("range")
            if rng is not None:
                dhcp_start = rng.get("start") or dhcp_start
                dhcp_end = rng.get("end") or dhcp_end
            for host in dhcp.findall("host"):
                mac = (host.get("mac") or "").lower()
                if not mac:
                    continue
                by_mac[mac] = {
                    "mac": mac,
                    "hostname": (host.get("name") or "").lower(),
                    "ip": host.get("ip") or "",
                }
    return {
        "uuid": uuid,
        "gateway": gateway or DEFAULT_GATEWAY,
        "netmask": netmask or DEFAULT_NETMASK,
        "dhcp_start": dhcp_start,
        "dhcp_end": dhcp_end,
        "by_mac": by_mac,
    }


def _parse_haproxy_cps(text: str) -> list[str]:
    cps: list[str] = []
    for m in re.finditer(r"server\s+cp\d+\s+(\d+\.\d+\.\d+\.\d+):6443", text):
        cps.append(m.group(1))
    return cps


def _load_state_file() -> dict[str, Any] | None:
    if not STATE_PATH.is_file():
        return None
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _merge_hosts(
    by_mac: dict[str, dict[str, str]],
    haproxy_cps: list[str],
    saved: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    saved_by_mac = {}
    if saved and isinstance(saved.get("hosts"), list):
        for h in saved["hosts"]:
            mac = (h.get("mac") or "").lower()
            if mac:
                saved_by_mac[mac] = h
    hosts: list[dict[str, Any]] = []
    for idx, slot in enumerate(MAC_POOL):
        mac = slot["mac"]
        live = by_mac.get(mac) or {}
        prev = saved_by_mac.get(mac) or {}
        # Do NOT fall back to MAC_POOL default_hostname/ip — those are templates
        # for Generate sync only. Empty slots must stay hidden in the UI.
        hostname = (live.get("hostname") or prev.get("hostname") or "").strip()
        ip = (live.get("ip") or prev.get("ip") or "").strip()
        # If saved explicitly cleared a slot, prefer empty over stale live DHCP
        if prev and not (prev.get("hostname") or "").strip() and not (prev.get("ip") or "").strip():
            if prev.get("enabled") is False:
                hostname = ""
                ip = ""
        role = prev.get("role") or slot["role"]
        if hostname and not prev.get("role"):
            role = (
                "control-plane"
                if any(short_name(hostname).startswith(p) for p in ("c0", "cp", "control"))
                else "worker"
            )
        enabled = bool(hostname and ip)
        if haproxy_cps:
            haproxy_cp = ip in haproxy_cps
        elif "haproxy_cp" in prev:
            haproxy_cp = bool(prev.get("haproxy_cp")) and enabled
        else:
            haproxy_cp = bool(enabled and role == "control-plane" and idx < 3)
        hosts.append(
            {
                "mac": mac,
                "hostname": hostname or "",
                "role": role or "worker",
                "ip": ip or "",
                "haproxy_cp": bool(haproxy_cp and enabled),
                "enabled": enabled,
            }
        )
    # If no HAProxy CPs detected and none flagged, mark first 3 enabled CPs
    if not any(h["haproxy_cp"] for h in hosts):
        n = 0
        for h in hosts:
            if h["enabled"] and h["role"] == "control-plane" and n < 3:
                h["haproxy_cp"] = True
                n += 1
    return hosts


def short_name(hostname: str) -> str:
    h = (hostname or "").strip().lower().rstrip(".")
    return h.split(".", 1)[0] if h else h


def load_lab_network() -> dict[str, Any]:
    model = _default_model()
    saved = _load_state_file()
    uuid = ""
    by_mac: dict[str, dict[str, str]] = {}
    # Prefer live libvirt
    if shutil.which("virsh"):
        cp = _run(["virsh", "net-dumpxml", NETWORK_NAME])
        if cp.returncode == 0 and cp.stdout.strip():
            parsed = _parse_net_xml(cp.stdout)
            uuid = parsed["uuid"]
            model["gateway"] = parsed["gateway"]
            model["netmask"] = parsed["netmask"]
            model["dhcp_start"] = parsed["dhcp_start"]
            model["dhcp_end"] = parsed["dhcp_end"]
            by_mac = parsed["by_mac"]
    if not by_mac and REPO_K8SNET.is_file():
        try:
            parsed = _parse_net_xml(REPO_K8SNET.read_text(encoding="utf-8"))
            uuid = parsed.get("uuid") or uuid
            model["gateway"] = parsed["gateway"]
            model["netmask"] = parsed["netmask"]
            model["dhcp_start"] = parsed["dhcp_start"]
            model["dhcp_end"] = parsed["dhcp_end"]
            by_mac = parsed["by_mac"]
        except (OSError, ET.ParseError):
            pass
    if saved:
        for key in ("gateway", "netmask", "dhcp_start", "dhcp_end", "vip", "vip_prefix", "bridge"):
            if saved.get(key) is not None:
                model[key] = saved[key]
    haproxy_cps: list[str] = []
    if HAPROXY_CFG.is_file():
        try:
            haproxy_cps = _parse_haproxy_cps(HAPROXY_CFG.read_text(encoding="utf-8"))
            # VIP from bind line
            m = re.search(r"bind\s+(\d+\.\d+\.\d+\.\d+):6443", HAPROXY_CFG.read_text(encoding="utf-8"))
            if m:
                model["vip"] = m.group(1)
        except OSError:
            pass
    model["hosts"] = _merge_hosts(by_mac, haproxy_cps, saved)
    model["uuid"] = uuid
    model["live"] = bool(by_mac)
    return model


def _validate(model: dict[str, Any]) -> list[dict[str, Any]]:
    gateway = model.get("gateway") or DEFAULT_GATEWAY
    vip = model.get("vip") or DEFAULT_VIP
    dhcp_start = model.get("dhcp_start") or DEFAULT_DHCP_START
    dhcp_end = model.get("dhcp_end") or DEFAULT_DHCP_END
    try:
        gw = ipaddress.IPv4Address(gateway)
        vip_ip = ipaddress.IPv4Address(vip)
        start = ipaddress.IPv4Address(dhcp_start)
        end = ipaddress.IPv4Address(dhcp_end)
    except ipaddress.AddressValueError as e:
        raise LabNetworkError(f"invalid address: {e}") from e
    if int(start) > int(end):
        raise LabNetworkError("dhcp_start must be <= dhcp_end")
    network = ipaddress.IPv4Network(f"{gateway}/24", strict=False)

    hosts_in: list[dict[str, Any]] = model.get("hosts") or []
    # Restrict to known MAC pool order
    pool_macs = {s["mac"] for s in MAC_POOL}
    active: list[dict[str, Any]] = []
    seen_host: set[str] = set()
    seen_ip: set[str] = set()
    for h in hosts_in:
        mac = (h.get("mac") or "").lower()
        if mac not in pool_macs:
            raise LabNetworkError(f"unknown MAC (not in pool): {mac}")
        hostname = (h.get("hostname") or "").strip().lower().rstrip(".")
        ip_s = (h.get("ip") or "").strip()
        if not hostname and not ip_s:
            continue
        if not hostname or not ip_s:
            raise LabNetworkError(f"MAC {mac}: hostname and IP required together (or leave both empty)")
        try:
            ip = ipaddress.IPv4Address(ip_s)
        except ipaddress.AddressValueError as e:
            raise LabNetworkError(f"invalid IP for {hostname}: {e}") from e
        if ip not in network:
            raise LabNetworkError(f"{hostname} IP {ip} not in {network}")
        if ip in (gw, vip_ip):
            raise LabNetworkError(f"{hostname} IP collides with gateway/VIP")
        if start <= ip <= end:
            raise LabNetworkError(f"{hostname} IP {ip} overlaps dynamic DHCP range {start}-{end}")
        if hostname in seen_host:
            raise LabNetworkError(f"duplicate hostname: {hostname}")
        if ip_s in seen_ip:
            raise LabNetworkError(f"duplicate IP: {ip_s}")
        seen_host.add(hostname)
        seen_ip.add(ip_s)
        role = h.get("role") or "worker"
        if role not in ("control-plane", "worker"):
            role = "worker"
        active.append(
            {
                "mac": mac,
                "hostname": hostname,
                "ip": ip_s,
                "role": role,
                "haproxy_cp": bool(h.get("haproxy_cp")),
                "enabled": True,
            }
        )

    cps = [h for h in active if h["haproxy_cp"]]
    if not cps:
        # auto-pick enabled control-planes
        cps = [h for h in active if h["role"] == "control-plane"][:3]
        for h in cps:
            h["haproxy_cp"] = True
    if len(cps) < 1 or len(cps) > 3:
        raise LabNetworkError("select 1–3 hosts as HAProxy control-plane backends")
    for h in active:
        if h["haproxy_cp"] and h not in cps and len(cps) >= 3:
            h["haproxy_cp"] = False
    # Ensure only marked ones
    marked = [h for h in active if h["haproxy_cp"]]
    if len(marked) > 3:
        raise LabNetworkError("at most 3 HAProxy CP backends")
    if len(marked) < 1:
        raise LabNetworkError("at least 1 HAProxy CP backend required")
    return active


def _render_k8snet_xml(model: dict[str, Any], active: list[dict[str, Any]], uuid: str) -> str:
    hosts_xml = "\n".join(
        f"      <host mac='{h['mac']}' name='{h['hostname']}' ip='{h['ip']}'/>"
        for h in active
    )
    uuid_line = f"  <uuid>{uuid}</uuid>\n" if uuid else ""
    return (
        f"<network>\n"
        f"  <name>{NETWORK_NAME}</name>\n"
        f"{uuid_line}"
        f"  <forward mode='nat'/>\n"
        f"  <bridge name='{model.get('bridge') or BRIDGE}' stp='on' delay='0'/>\n"
        f"  <ip address='{model.get('gateway') or DEFAULT_GATEWAY}' "
        f"netmask='{model.get('netmask') or DEFAULT_NETMASK}'>\n"
        f"    <dhcp>\n"
        f"      <range start='{model.get('dhcp_start') or DEFAULT_DHCP_START}' "
        f"end='{model.get('dhcp_end') or DEFAULT_DHCP_END}'/>\n"
        f"{hosts_xml}\n"
        f"    </dhcp>\n"
        f"  </ip>\n"
        f"</network>\n"
    )


def _render_haproxy(vip: str, cps: list[str]) -> str:
    # Pad to 1–3 servers
    while len(cps) < 1:
        raise LabNetworkError("no CP IPs for HAProxy")
    lines = [
        "global",
        "  log /dev/log local0",
        "  maxconn 4000",
        "  daemon",
        "",
        "defaults",
        "  log global",
        "  mode tcp",
        "  timeout connect 5s",
        "  timeout client  50s",
        "  timeout server  50s",
        "  option dontlognull",
        "",
        "frontend k8s-api",
        f"  bind {vip}:6443",
        "  default_backend k8s-api-be",
        "",
        "backend k8s-api-be",
        "  balance roundrobin",
        "  option tcp-check",
    ]
    for i, ip in enumerate(cps, start=1):
        lines.append(f"  server cp{i} {ip}:6443 check fall 3 rise 2")
    lines.append("")
    return "\n".join(lines)


def _ensure_haproxy_selinux() -> None:
    """RHEL: allow HAProxy to bind kube-apiserver port 6443 under Enforcing."""
    if not shutil.which("getenforce"):
        return
    mode = (_run(["getenforce"]).stdout or "").strip()
    if mode != "Enforcing":
        return
    if shutil.which("setsebool"):
        _run(["setsebool", "-P", "haproxy_connect_any", "1"], timeout=120)
    if shutil.which("semanage"):
        add = _run(["semanage", "port", "-a", "-t", "http_port_t", "-p", "tcp", "6443"])
        if add.returncode != 0:
            _run(["semanage", "port", "-m", "-t", "http_port_t", "-p", "tcp", "6443"])


def _ensure_vip(
    vip: str,
    prefix: int,
    bridge: str,
    previous_vip: str | None = None,
) -> None:
    cp = _run(["ip", "-4", "addr", "show", "dev", bridge])
    if cp.returncode != 0:
        raise LabNetworkError(f"bridge {bridge} missing — start libvirt network first")
    # Drop previous VIP when the operator changes .5 → .8 (etc.)
    if previous_vip and previous_vip != vip and f"inet {previous_vip}/" in (cp.stdout or ""):
        _run(["ip", "addr", "del", f"{previous_vip}/{prefix}", "dev", bridge])
        cp = _run(["ip", "-4", "addr", "show", "dev", bridge])
    if f"inet {vip}/" not in (cp.stdout or ""):
        add = _run(["ip", "addr", "add", f"{vip}/{prefix}", "dev", bridge])
        if add.returncode != 0 and "File exists" not in (add.stderr or ""):
            raise LabNetworkError(f"failed to add VIP: {add.stderr or add.stdout}")

    unit = f"""[Unit]
Description=KubeOps Engine Kubernetes API VIP ({vip})
After=network-online.target libvirtd.service
Wants=network-online.target
Requires=libvirtd.service
ExecStartPre=/bin/bash -c 'for i in $(seq 1 60); do ip link show {bridge} >/dev/null 2>&1 && exit 0; sleep 1; done; echo "{bridge} missing"; exit 1'

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/bash -c 'ip -4 addr show dev {bridge} | grep -q "inet {vip}/" || ip addr add {vip}/{prefix} dev {bridge}'
ExecStop=/bin/bash -c 'ip addr del {vip}/{prefix} dev {bridge} 2>/dev/null || true'
SuccessExitStatus=0 2

[Install]
WantedBy=multi-user.target
"""
    Path("/etc/systemd/system/kubeops-api-vip.service").write_text(unit, encoding="utf-8")
    dropin_dir = Path("/etc/systemd/system/haproxy.service.d")
    dropin_dir.mkdir(parents=True, exist_ok=True)
    (dropin_dir / "10-after-vip.conf").write_text(
        "[Unit]\nAfter=kubeops-api-vip.service\nWants=kubeops-api-vip.service\n",
        encoding="utf-8",
    )
    _run(["systemctl", "daemon-reload"])
    _run(["systemctl", "enable", "--now", "kubeops-api-vip.service"])


def _domains_on_network(network: str = NETWORK_NAME) -> list[str]:
    """Return running domain names attached to the libvirt network."""
    if not shutil.which("virsh"):
        return []
    cp = _run(["virsh", "list", "--name"])
    names = [n.strip() for n in (cp.stdout or "").splitlines() if n.strip()]
    attached: list[str] = []
    for name in names:
        info = _run(["virsh", "domiflist", name])
        if network in (info.stdout or ""):
            attached.append(name)
    return attached


def _restart_domains(names: list[str]) -> None:
    """Hard restart guests so NICs reattach after network redefine."""
    for name in names:
        _run(["virsh", "destroy", name], timeout=60)
        time.sleep(1)
        start = _run(["virsh", "start", name], timeout=60)
        if start.returncode != 0:
            # best-effort; surface later via message
            pass


def _apply_k8snet(xml_text: str) -> list[str]:
    """Redefine k8snet. Returns domain names that were restarted to reattach NICs."""
    if not shutil.which("virsh"):
        raise LabNetworkError("virsh not found")
    # Capture domains before destroy — net-destroy leaves taps with NO-CARRIER
    # until guests are restarted.
    to_restart = _domains_on_network(NETWORK_NAME)
    with tempfile.NamedTemporaryFile("w", suffix="-k8snet.xml", delete=False) as fh:
        fh.write(xml_text)
        tmp = fh.name
    try:
        _run(["virsh", "net-destroy", NETWORK_NAME])
        _run(["virsh", "net-undefine", NETWORK_NAME])
        define = _run(["virsh", "net-define", tmp])
        if define.returncode != 0:
            raise LabNetworkError(f"net-define failed: {define.stderr or define.stdout}")
        start = _run(["virsh", "net-start", NETWORK_NAME])
        if start.returncode != 0:
            raise LabNetworkError(f"net-start failed: {start.stderr or start.stdout}")
        _run(["virsh", "net-autostart", NETWORK_NAME])
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if to_restart:
        _restart_domains(to_restart)
    return to_restart


def _save_state(model: dict[str, Any], active: list[dict[str, Any]]) -> None:
    # Rebuild full 10-row hosts for UI
    by_active = {h["mac"]: h for h in active}
    hosts = []
    for slot in MAC_POOL:
        mac = slot["mac"]
        if mac in by_active:
            h = by_active[mac]
            hosts.append({**h, "enabled": True})
        else:
            hosts.append(
                {
                    "mac": mac,
                    "hostname": "",
                    "role": slot["role"],
                    "ip": "",
                    "haproxy_cp": False,
                    "enabled": False,
                }
            )
    payload = {
        "network_name": NETWORK_NAME,
        "bridge": model.get("bridge") or BRIDGE,
        "gateway": model.get("gateway") or DEFAULT_GATEWAY,
        "netmask": model.get("netmask") or DEFAULT_NETMASK,
        "dhcp_start": model.get("dhcp_start") or DEFAULT_DHCP_START,
        "dhcp_end": model.get("dhcp_end") or DEFAULT_DHCP_END,
        "vip": model.get("vip") or DEFAULT_VIP,
        "vip_prefix": int(model.get("vip_prefix") or DEFAULT_VIP_PREFIX),
        "hosts": hosts,
    }
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(STATE_PATH)
    try:
        os.chmod(STATE_PATH, 0o600)
    except OSError:
        pass


def sync_lab_network_from_nodes(
    nodes: list[Any],
    *,
    control_plane_endpoint: str | None = None,
    apply: bool = True,
) -> dict[str, Any]:
    """Update Lab Network hostnames/roles/IPs from Ignition node list (MACs stay fixed).

    Assigns MAC pool slots by prior hostname match, then free slots of the same role.
    When apply=True, rewrites live k8snet + HAProxy so DHCP matches Generate.
    """
    if not nodes:
        raise LabNetworkError("no nodes to sync into lab network")
    if len(nodes) > len(MAC_POOL):
        raise LabNetworkError(
            f"lab network MAC pool has {len(MAC_POOL)} slots; got {len(nodes)} nodes"
        )

    current = load_lab_network()
    prev_hosts = list(current.get("hosts") or [])
    prev_by_host = {
        (h.get("hostname") or "").lower(): h
        for h in prev_hosts
        if h.get("hostname")
    }
    prev_by_short = {
        short_name(h.get("hostname") or ""): h
        for h in prev_hosts
        if h.get("hostname")
    }

    # Fresh slot map from pool defaults
    slots: dict[str, dict[str, Any]] = {}
    for i, slot in enumerate(MAC_POOL):
        slots[slot["mac"]] = {
            "mac": slot["mac"],
            "hostname": "",
            "role": slot["role"],
            "ip": "",
            "haproxy_cp": False,
            "enabled": False,
            "_pool_role": slot["role"],
            "_default_ip": slot["default_ip"],
            "_idx": i,
        }

    used_macs: set[str] = set()

    def _pick_mac(role: str, hostname: str) -> str:
        hn = hostname.lower()
        short = short_name(hn)
        # Keep prior MAC for the same hostname when possible
        for key in (hn, short):
            prev = prev_by_host.get(key) or prev_by_short.get(key)
            if prev and prev.get("mac") and prev["mac"] not in used_macs:
                return prev["mac"]
        # Free slot matching role
        for mac, s in slots.items():
            if mac in used_macs:
                continue
            if s["_pool_role"] == role:
                return mac
        # Any free slot
        for mac in slots:
            if mac not in used_macs:
                return mac
        raise LabNetworkError("no free MAC slots")

    for raw in nodes:
        if hasattr(raw, "model_dump"):
            n = raw.model_dump()
        elif isinstance(raw, dict):
            n = raw
        else:
            n = {
                "hostname": getattr(raw, "hostname", ""),
                "role": getattr(raw, "role", "worker"),
                "ip": getattr(raw, "ip", None),
            }
        hostname = (n.get("hostname") or "").strip().lower().rstrip(".")
        if not hostname:
            raise LabNetworkError("each ignition node needs a hostname for lab network sync")
        role = n.get("role") or "worker"
        if role not in ("control-plane", "worker"):
            role = "worker"
        mac = _pick_mac(role, hostname)
        used_macs.add(mac)
        slot = slots[mac]
        ip = (n.get("ip") or "").strip()
        if not ip:
            # Prefer previous IP for this MAC/hostname, else pool default
            prev = prev_by_host.get(hostname) or prev_by_short.get(short_name(hostname))
            ip = (prev.get("ip") if prev else "") or slot["_default_ip"]
        if not ip:
            raise LabNetworkError(f"{hostname}: IP required for lab network sync")
        slot["hostname"] = hostname
        slot["role"] = role
        slot["ip"] = ip
        slot["enabled"] = True
        slot["haproxy_cp"] = False

    # HAProxy backends: first 3 enabled control-planes (pool order)
    cp_count = 0
    for slot in MAC_POOL:
        h = slots[slot["mac"]]
        if h["enabled"] and h["role"] == "control-plane" and cp_count < 3:
            h["haproxy_cp"] = True
            cp_count += 1
    if cp_count < 1:
        raise LabNetworkError("need at least one control-plane node for lab network HAProxy")

    hosts_out = []
    for slot in MAC_POOL:
        h = slots[slot["mac"]]
        hosts_out.append(
            {
                "mac": h["mac"],
                "hostname": h["hostname"],
                "role": h["role"],
                "ip": h["ip"] if h["enabled"] else "",
                "haproxy_cp": bool(h["haproxy_cp"]),
                "enabled": bool(h["enabled"]),
            }
        )

    model = {
        "network_name": current.get("network_name") or NETWORK_NAME,
        "bridge": current.get("bridge") or BRIDGE,
        "gateway": current.get("gateway") or DEFAULT_GATEWAY,
        "netmask": current.get("netmask") or DEFAULT_NETMASK,
        "dhcp_start": current.get("dhcp_start") or DEFAULT_DHCP_START,
        "dhcp_end": current.get("dhcp_end") or DEFAULT_DHCP_END,
        # Keep hypervisor VIP from Lab network / prior apply — never clobber with
        # a node advertise IP (SNO sets control_plane_endpoint = node IP:6443).
        "vip": current.get("vip") or DEFAULT_VIP,
        "vip_prefix": int(current.get("vip_prefix") or DEFAULT_VIP_PREFIX),
        "hosts": hosts_out,
    }
    # Optional: adopt CPE host as VIP only when it is a host-side LB address
    # (not equal to any node advertise IP).
    if control_plane_endpoint:
        ep = control_plane_endpoint.strip()
        host_part = ep.split("://", 1)[-1].split("/", 1)[0]
        if ":" in host_part and not host_part.startswith("["):
            host_part = host_part.rsplit(":", 1)[0]
        try:
            candidate = str(ipaddress.IPv4Address(host_part))
            node_ips = {
                h["ip"] for h in hosts_out if h.get("enabled") and h.get("ip")
            }
            if candidate not in node_ips:
                model["vip"] = candidate
        except ipaddress.AddressValueError:
            pass

    if apply:
        try:
            result = apply_lab_network(model)
            result["synced_from"] = "generate"
            result["synced_nodes"] = len(nodes)
            result["ok"] = True
            return result
        except LabNetworkError as e:
            # Still persist desired table for the UI (so the form shows new IPs)
            try:
                active = _validate(model)
                _save_state(model, active)
            except LabNetworkError:
                pass
            result = load_lab_network()
            result["synced_from"] = "generate"
            result["synced_nodes"] = len(nodes)
            result["applied"] = False
            result["ok"] = False
            result["message"] = (
                f"Lab network DHCP/HAProxy NOT applied after Generate: {e}. "
                f"Fix Lab network → Apply, then rebuild ISOs / redeploy."
            )
            return result

    active = _validate(model)
    _save_state(model, active)
    result = load_lab_network()
    result["synced_from"] = "generate"
    result["synced_nodes"] = len(nodes)
    result["applied"] = False
    result["ok"] = True
    result["message"] = f"Lab network table updated from Ignition ({len(nodes)} nodes)."
    return result


def apply_lab_network(body: dict[str, Any]) -> dict[str, Any]:
    model = {**_default_model(), **(body or {})}
    active = _validate(model)
    cps = [h["ip"] for h in active if h.get("haproxy_cp")]
    vip = model.get("vip") or DEFAULT_VIP
    prefix = int(model.get("vip_prefix") or DEFAULT_VIP_PREFIX)
    bridge = model.get("bridge") or BRIDGE

    # Preserve UUID
    uuid = ""
    if shutil.which("virsh"):
        cp = _run(["virsh", "net-dumpxml", NETWORK_NAME])
        if cp.returncode == 0:
            m = re.search(r"<uuid>([^<]+)</uuid>", cp.stdout)
            if m:
                uuid = m.group(1)

    xml_text = _render_k8snet_xml(model, active, uuid)
    restarted = _apply_k8snet(xml_text)

    previous_vip = ""
    try:
        if STATE_PATH.is_file():
            previous_vip = str(json.loads(STATE_PATH.read_text(encoding="utf-8")).get("vip") or "")
    except (OSError, json.JSONDecodeError, TypeError):
        previous_vip = ""
    # Also treat currently-bound HAProxy address as previous when state lags
    if HAPROXY_CFG.is_file():
        try:
            m = re.search(
                r"^\s*bind\s+(\d+\.\d+\.\d+\.\d+):6443",
                HAPROXY_CFG.read_text(encoding="utf-8"),
                re.M,
            )
            if m and not previous_vip:
                previous_vip = m.group(1)
        except OSError:
            pass

    # Restore VIP after bridge recreate (and after guest restart)
    _ensure_vip(vip, prefix, bridge, previous_vip=previous_vip or None)

    # HAProxy
    if not Path("/usr/sbin/haproxy").exists() and not shutil.which("haproxy"):
        raise LabNetworkError("haproxy not installed on host")
    _ensure_haproxy_selinux()
    cfg = _render_haproxy(vip, cps)
    HAPROXY_CFG.parent.mkdir(parents=True, exist_ok=True)
    HAPROXY_CFG.write_text(cfg, encoding="utf-8")
    check = _run(["haproxy", "-c", "-f", str(HAPROXY_CFG)])
    if check.returncode != 0:
        raise LabNetworkError(f"haproxy config invalid: {check.stderr or check.stdout}")
    _run(["systemctl", "enable", "haproxy"])
    restart = _run(["systemctl", "restart", "haproxy"])
    if restart.returncode != 0:
        raise LabNetworkError(f"haproxy restart failed: {restart.stderr or restart.stdout}")

    # Persist applied XML under /etc/kubeops (do not rewrite the git checkout
    # k8snet.xml — that fought IP changes and dirtying git pull).
    _save_state(model, active)
    try:
        template = _render_k8snet_xml(model, active, uuid="")
        applied = Path("/etc/kubeops/k8snet-applied.xml")
        applied.parent.mkdir(parents=True, exist_ok=True)
        applied.write_text(template, encoding="utf-8")
        if os.environ.get("KUBEOPS_UPDATE_REPO_K8SNET", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }:
            REPO_K8SNET.write_text(template, encoding="utf-8")
    except OSError:
        pass

    result = load_lab_network()
    result["applied"] = True
    result["ok"] = True
    result["haproxy_backends"] = cps
    msg = (
        f"Applied {NETWORK_NAME} ({len(active)} reservations) and HAProxy "
        f"{vip}:6443 → {', '.join(cps)}."
    )
    if restarted:
        msg += f" Restarted VMs to reattach NICs: {', '.join(restarted)}."
    msg += (
        " If advertise IPs changed: Generate Ignition → Build ISOs → Deploy VMs (same MACs)."
    )
    result["restarted_vms"] = restarted
    result["message"] = msg
    return result


