"""Host-side control-plane progress store for the installer dashboard."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Keep path local to avoid circular import with generator.py
_INSTALLER_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = _INSTALLER_ROOT / "output"
PROGRESS_PATH = DEFAULT_OUTPUT / ".node-progress.json"
_lock = threading.Lock()

# Monotonic phase ranks (higher = later). "failed" is sticky until cleared.
PHASE_RANK: dict[str, int] = {
    "pending": 0,
    "ignition_fetched": 10,
    "booting": 20,
    "preparing": 30,
    "prepared": 40,
    "init": 50,
    "joining": 50,
    "cni": 60,
    "dns": 70,
    "platform": 75,  # kubeops-platform install on primary (optional)
    "ready": 80,
    "failed": 90,
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _empty_store() -> dict[str, Any]:
    return {"updated_at": _now(), "nodes": {}}


def load_progress() -> dict[str, Any]:
    with _lock:
        if not PROGRESS_PATH.is_file():
            return _empty_store()
        try:
            data = json.loads(PROGRESS_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return _empty_store()
        if not isinstance(data, dict):
            return _empty_store()
        data.setdefault("nodes", {})
        data.setdefault("updated_at", _now())
        return data


def _write(data: dict[str, Any]) -> None:
    PROGRESS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROGRESS_PATH.with_suffix(".tmp")
    data["updated_at"] = _now()
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(PROGRESS_PATH)


def clear_progress() -> None:
    with _lock:
        if PROGRESS_PATH.is_file():
            PROGRESS_PATH.unlink()


def seed_progress(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """Seed CP-only pending rows from a generate run (replaces store)."""
    store = _empty_store()
    for n in nodes:
        if n.get("role") != "control-plane":
            continue
        host = n["hostname"]
        store["nodes"][host] = {
            "hostname": host,
            "role": "control-plane",
            "bootstrap": n.get("bootstrap") or "",
            "ip": n.get("ip") or "",
            "phase": "pending",
            "percent": 0,
            "detail": "Waiting for Ignition fetch / ISO install",
            "updated_at": _now(),
            "markers": {"prepared": False, "bootstrapped": False},
            "conditions": {},
            "last_error": "",
            "ignition_fetched_at": None,
            "source": "seed",
        }
    with _lock:
        _write(store)
    return store


def _should_advance(current: str, incoming: str) -> bool:
    if incoming == "failed":
        return True
    if current == "failed" and incoming != "failed":
        # allow recovery out of failed into a real phase
        return True
    return PHASE_RANK.get(incoming, -1) >= PHASE_RANK.get(current, -1)


def upsert_progress(
    hostname: str,
    *,
    phase: str | None = None,
    percent: int | None = None,
    detail: str | None = None,
    role: str | None = None,
    bootstrap: str | None = None,
    ip: str | None = None,
    markers: dict[str, bool] | None = None,
    conditions: dict[str, Any] | None = None,
    last_error: str | None = None,
    source: str = "agent",
    force_phase: bool = False,
) -> dict[str, Any]:
    hostname = hostname.strip()
    if not hostname:
        raise ValueError("hostname required")

    with _lock:
        if not PROGRESS_PATH.is_file():
            store = _empty_store()
        else:
            try:
                store = json.loads(PROGRESS_PATH.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                store = _empty_store()
            if not isinstance(store, dict):
                store = _empty_store()
            store.setdefault("nodes", {})

        node = store["nodes"].get(hostname) or {
            "hostname": hostname,
            "role": role or "control-plane",
            "bootstrap": bootstrap or "",
            "ip": ip or "",
            "phase": "pending",
            "percent": 0,
            "detail": "",
            "updated_at": _now(),
            "markers": {"prepared": False, "bootstrapped": False},
            "conditions": {},
            "last_error": "",
            "ignition_fetched_at": None,
            "source": source,
        }

        cur_phase = str(node.get("phase") or "pending")
        phase_applied = force_phase or phase is None
        if phase:
            if force_phase or _should_advance(cur_phase, phase):
                # do not regress ignition_fetched_at / later phases via re-fetch
                if phase == "ignition_fetched" and cur_phase not in ("pending", ""):
                    if PHASE_RANK.get(cur_phase, 0) > PHASE_RANK["ignition_fetched"]:
                        phase = None  # skip phase change
                if phase:
                    if phase == cur_phase or force_phase or _should_advance(cur_phase, phase):
                        node["phase"] = phase
                        phase_applied = True
                    if phase == "ignition_fetched" and not node.get("ignition_fetched_at"):
                        node["ignition_fetched_at"] = _now()
            elif phase == cur_phase:
                phase_applied = True

        # Avoid lower-rank heartbeats overwriting newer percent/detail.
        # Percent is monotonic (except failed → recovery) so platform/telemetry
        # heartbeats cannot regress the Monitor Host bar.
        if percent is not None and phase_applied:
            try:
                incoming = max(0, min(100, int(percent)))
                cur_pct = int(node.get("percent") or 0)
                if phase == "failed" or force_phase:
                    node["percent"] = incoming
                else:
                    node["percent"] = max(cur_pct, incoming)
            except (TypeError, ValueError):
                pass
        if detail is not None and phase_applied:
            # Prefer newer detail when percent advanced or phase changed
            node["detail"] = str(detail)[:500]
        if role:
            node["role"] = role
        if bootstrap:
            node["bootstrap"] = bootstrap
        if ip:
            node["ip"] = ip
        if markers:
            m = dict(node.get("markers") or {})
            m.update({k: bool(v) for k, v in markers.items()})
            node["markers"] = m
        if conditions is not None:
            c = dict(node.get("conditions") or {})
            c.update(conditions)
            node["conditions"] = c
        if last_error is not None:
            node["last_error"] = str(last_error)[:1000]
        node["updated_at"] = _now()
        node["source"] = source
        node["hostname"] = hostname
        store["nodes"][hostname] = node
        _write(store)
        return node


def mark_ignition_fetched(hostname: str) -> dict[str, Any] | None:
    """Advance pending → ignition_fetched only (install started)."""
    host = hostname.strip()
    if host.endswith(".ign"):
        host = host[: -len(".ign")]
    with _lock:
        store = (
            json.loads(PROGRESS_PATH.read_text(encoding="utf-8"))
            if PROGRESS_PATH.is_file()
            else _empty_store()
        )
        if not isinstance(store, dict):
            store = _empty_store()
        nodes = store.setdefault("nodes", {})
        node = nodes.get(host)
        if not node:
            # Unknown host — ignore (workers or typo)
            return None
        cur = str(node.get("phase") or "pending")
        if PHASE_RANK.get(cur, 0) > PHASE_RANK["ignition_fetched"]:
            return node
        node["phase"] = "ignition_fetched"
        node["percent"] = max(int(node.get("percent") or 0), 5)
        node["detail"] = "Ignition downloaded by installer"
        if not node.get("ignition_fetched_at"):
            node["ignition_fetched_at"] = _now()
        node["updated_at"] = _now()
        node["source"] = "ignition-http"
        nodes[host] = node
        _write(store)
        return node


def progress_summary(store: dict[str, Any] | None = None) -> dict[str, Any]:
    data = store or load_progress()
    nodes = data.get("nodes") or {}
    ready = sum(1 for n in nodes.values() if n.get("phase") == "ready")
    failed = sum(1 for n in nodes.values() if n.get("phase") == "failed")
    return {
        "progress_nodes": len(nodes),
        "progress_ready_count": ready,
        "progress_failed_count": failed,
    }


def _cond_on(conditions: Any, key: str) -> bool:
    if not isinstance(conditions, dict):
        return False
    val = conditions.get(key)
    return val is True or val == "true" or val == "on"


def control_plane_nodes(store: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    data = store or load_progress()
    nodes = data.get("nodes") or {}
    out: list[dict[str, Any]] = []
    for n in nodes.values():
        if not isinstance(n, dict):
            continue
        role = str(n.get("role") or "control-plane")
        if role != "control-plane":
            continue
        out.append(n)
    return out


def all_control_planes_node_ready(store: dict[str, Any] | None = None) -> bool:
    """True when every tracked CP reports conditions.node_ready."""
    cps = control_plane_nodes(store)
    if not cps:
        return False
    return all(_cond_on(n.get("conditions"), "node_ready") for n in cps)


def primary_control_plane(store: dict[str, Any] | None = None) -> dict[str, Any] | None:
    cps = control_plane_nodes(store)
    if not cps:
        return None
    for n in cps:
        if str(n.get("bootstrap") or "") == "primary":
            return n
    # Fall back to first CP with an IP
    for n in cps:
        if n.get("ip"):
            return n
    return cps[0]
