"""kubeops-install — host installer service control (install/uninstall/start/stop/status/version)."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__

UNIT_NAME = "kubeops-installer.service"
ENV_FILE = Path("/etc/kubeops/installer.env")
UNIT_DST = Path("/etc/systemd/system") / UNIT_NAME


def _repo_root() -> Path:
    # .../installer/kubeops_installer/service_ctl.py → repo root
    return Path(__file__).resolve().parents[2]


def _installer_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def _venv_python() -> Path:
    return _installer_dir() / ".venv" / "bin" / "python"


def _run(cmd: list[str], *, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        check=check,
        text=True,
        capture_output=capture,
    )


def _require_root() -> None:
    if os.geteuid() != 0:
        print("error: run as root (sudo /usr/local/bin/kubeops-install ...)", file=sys.stderr)
        raise SystemExit(1)


def _load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip("'").strip('"')
    return out


def _write_env_file() -> None:
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    if ENV_FILE.is_file():
        print(f"keeping existing {ENV_FILE}")
        return

    tok = (os.environ.get("KUBEOPS_API_TOKEN") or "").strip()
    if not tok:
        latest = sorted(
            _installer_dir().glob("output/*/.api-token"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if latest:
            tok = latest[0].read_text(encoding="utf-8").strip()
    if not tok:
        from .security import generate_api_token

        tok = generate_api_token()

    ENV_FILE.write_text(
        textwrap.dedent(
            f"""\
            KUBEOPS_PORT=8787
            KUBEOPS_BIND=0.0.0.0
            KUBEOPS_API_TOKEN={tok}
            KUBEOPS_REQUIRE_AUTH=1
            """
        ),
        encoding="utf-8",
    )
    ENV_FILE.chmod(0o600)
    print(f"wrote {ENV_FILE}")


def _unit_contents() -> str:
    installer = _installer_dir()
    readme = _repo_root() / "README.md"
    py = _venv_python()
    return textwrap.dedent(
        f"""\
        [Unit]
        Description=KubeOps Engine Ignition installer (GUI + API + artifacts)
        Documentation=file://{readme}
        After=network-online.target
        Wants=network-online.target

        [Service]
        Type=simple
        WorkingDirectory={installer}
        EnvironmentFile=-{ENV_FILE}
        Environment=PATH=/usr/local/go/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/snap/bin
        Environment=HOME=/root
        Environment=GOPATH=/root/go
        Environment=GOMODCACHE=/root/go/pkg/mod
        ExecStart={py} -m kubeops_installer
        Restart=always
        RestartSec=3
        TimeoutStopSec=20
        KillMode=mixed
        NoNewPrivileges=true
        PrivateTmp=true

        [Install]
        WantedBy=multi-user.target
        """
    )


def cmd_install(_args: argparse.Namespace) -> int:
    _require_root()
    py = _venv_python()
    if not py.is_file():
        print(f"error: missing venv at {py}", file=sys.stderr)
        print("create it: cd installer && python3 -m venv .venv && .venv/bin/pip install -e .", file=sys.stderr)
        return 1

    # Ensure package is installed into the venv
    _run([str(py), "-m", "pip", "install", "-e", str(_installer_dir())], check=True)

    _write_env_file()
    UNIT_DST.write_text(_unit_contents(), encoding="utf-8")
    print(f"wrote {UNIT_DST}")

    # Stop ad-hoc processes that may hold :8787
    subprocess.run(["pkill", "-f", "python -m kubeops_installer"], check=False)
    _run(["systemctl", "daemon-reload"])
    _run(["systemctl", "enable", UNIT_NAME])
    _run(["systemctl", "restart", UNIT_NAME])
    env = _load_env_file(ENV_FILE)
    port = int(env.get("KUBEOPS_PORT") or "8787")
    for _ in range(15):
        time.sleep(1)
        if _health(port, env.get("KUBEOPS_API_TOKEN", "")):
            return cmd_status(_args)
    print(f"error: installer health check failed. Inspect journalctl -u {UNIT_NAME} -n 30", file=sys.stderr)
    return 1


def cmd_start(_args: argparse.Namespace) -> int:
    _require_root()
    if not UNIT_DST.is_file():
        print("error: service not installed — run: sudo kubeops-install install", file=sys.stderr)
        return 1
    _run(["systemctl", "start", UNIT_NAME])
    print(f"started {UNIT_NAME}")
    time.sleep(2)
    return 0


def cmd_stop(_args: argparse.Namespace) -> int:
    _require_root()
    _run(["systemctl", "stop", UNIT_NAME], check=False)
    print(f"stopped {UNIT_NAME}")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    """Stop/disable the systemd unit and remove it from the host.

    Leaves the repo, venv, artifacts, lab-network, and VMs alone.
    Pass --purge to also delete /etc/kubeops/installer.env.
    """
    _require_root()
    if shutil.which("systemctl"):
        _run(["systemctl", "stop", UNIT_NAME], check=False)
        _run(["systemctl", "disable", UNIT_NAME], check=False)
    else:
        print("warning: systemctl not available — skipping stop/disable", file=sys.stderr)

    # Drop any ad-hoc processes that may still hold :8787
    subprocess.run(["pkill", "-f", "python -m kubeops_installer"], check=False)

    if UNIT_DST.is_file():
        UNIT_DST.unlink()
        print(f"removed {UNIT_DST}")
    else:
        print(f"unit file already absent: {UNIT_DST}")

    if shutil.which("systemctl"):
        _run(["systemctl", "daemon-reload"], check=False)
        _run(["systemctl", "reset-failed", UNIT_NAME], check=False)

    purge = bool(getattr(args, "purge", False))
    if purge:
        if ENV_FILE.is_file():
            ENV_FILE.unlink()
            print(f"removed {ENV_FILE}")
        else:
            print(f"env file already absent: {ENV_FILE}")
        # Remove empty /etc/kubeops if we created only the env file there
        try:
            ENV_FILE.parent.rmdir()
            print(f"removed empty {ENV_FILE.parent}")
        except OSError:
            pass
    else:
        if ENV_FILE.is_file():
            print(f"kept {ENV_FILE} (pass --purge to delete)")

    print(f"uninstalled {UNIT_NAME}")
    print("note: repo, venv, artifacts, lab-network, and VMs were not removed")
    return 0


def cmd_restart(args: argparse.Namespace) -> int:
    """Reload package + unit, then restart so running API matches on-disk configs."""
    _require_root()
    py = _venv_python()
    if not py.is_file():
        print(f"error: missing venv at {py}", file=sys.stderr)
        print("create it: cd installer && python3 -m venv .venv && .venv/bin/pip install -e .", file=sys.stderr)
        return 1
    if not UNIT_DST.is_file():
        print("error: service not installed — run: sudo kubeops-install install", file=sys.stderr)
        return 1

    # 1) Reinstall editable package so __version__ / scripts / static match git tree
    print(f"reinstalling package into {py} ...")
    _run([str(py), "-m", "pip", "install", "-e", str(_installer_dir()), "-q"], check=True)

    # 2) Refresh systemd unit (paths / ExecStart) without wiping installer.env
    UNIT_DST.write_text(_unit_contents(), encoding="utf-8")
    print(f"refreshed {UNIT_DST}")
    if not ENV_FILE.is_file():
        _write_env_file()
    else:
        print(f"keeping existing {ENV_FILE}")

    # 3) Drop any ad-hoc processes that could hold the bind port
    subprocess.run(["pkill", "-f", "python -m kubeops_installer"], check=False)

    # 4) Restart service
    _run(["systemctl", "daemon-reload"])
    _run(["systemctl", "restart", UNIT_NAME])
    print(f"restarted {UNIT_NAME}")

    # 5) Wait briefly for HTTP health, then print aligned status
    env = _load_env_file(ENV_FILE)
    port = int(env.get("KUBEOPS_PORT") or "8787")
    token = env.get("KUBEOPS_API_TOKEN") or ""
    health = None
    for _ in range(15):
        time.sleep(1)
        health = _health(port, token)
        if health:
            break
    if not health:
        print("warning: service restarted but HTTP health not ready yet", file=sys.stderr)
    return cmd_status(args)


def _health(port: int, token: str) -> dict | None:
    url = f"http://127.0.0.1:{port}/api/health"
    req = urllib.request.Request(url)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def cmd_status(_args: argparse.Namespace) -> int:
    try:
        env = _load_env_file(ENV_FILE)
    except PermissionError:
        print("Run sudo /usr/local/bin/kubeops-install status to read the protected configuration.", file=sys.stderr)
        return 1
    port = int(env.get("KUBEOPS_PORT") or os.environ.get("KUBEOPS_PORT") or "8787")
    bind = env.get("KUBEOPS_BIND") or os.environ.get("KUBEOPS_BIND") or "0.0.0.0"
    token = env.get("KUBEOPS_API_TOKEN") or os.environ.get("KUBEOPS_API_TOKEN") or ""

    print("=== KubeOps Engine installer ===")
    print(f"package_version : {__version__}")
    print(f"unit            : {UNIT_NAME}")
    print(f"unit_file       : {UNIT_DST} ({'present' if UNIT_DST.is_file() else 'missing'})")
    print(f"env_file        : {ENV_FILE} ({'present' if ENV_FILE.is_file() else 'missing'})")
    print(f"bind            : {bind}:{port}")
    print(f"installer_dir   : {_installer_dir()}")
    print(f"venv_python     : {_venv_python()} ({'ok' if _venv_python().is_file() else 'missing'})")

    if shutil.which("systemctl"):
        enabled = _run(["systemctl", "is-enabled", UNIT_NAME], check=False, capture=True)
        active = _run(["systemctl", "is-active", UNIT_NAME], check=False, capture=True)
        print(f"enabled         : {(enabled.stdout or enabled.stderr or '').strip() or 'unknown'}")
        print(f"active          : {(active.stdout or active.stderr or '').strip() or 'unknown'}")
        show = _run(
            [
                "systemctl",
                "show",
                UNIT_NAME,
                "-p",
                "MainPID",
                "-p",
                "ActiveEnterTimestamp",
                "-p",
                "NRestarts",
                "-p",
                "FragmentPath",
                "-p",
                "SubState",
            ],
            check=False,
            capture=True,
        )
        for line in (show.stdout or "").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                print(f"{k.lower():<16}: {v}")
    else:
        print("systemctl       : not available")

    active_now = False
    if shutil.which("systemctl"):
        active_now = (
            _run(["systemctl", "is-active", "--quiet", UNIT_NAME], check=False).returncode == 0
        )

    health = _health(port, token)
    if health:
        print("http_health     : ok")
        print(f"  release       : {health.get('release')}")
        print(f"  version       : {health.get('version')}")
        print(f"  butane        : {health.get('butane')}")
        print(f"  auth_required : {health.get('auth_required')}")
        print(f"  join_info     : {health.get('join_info')}")
        arts = health.get("artifacts") or {}
        print(f"  artifacts     : ready={arts.get('ready')} missing={arts.get('missing')}")
        print(
            f"  progress      : nodes={health.get('progress_nodes')} "
            f"ready={health.get('progress_ready_count')} failed={health.get('progress_failed_count')}"
        )
        print(f"gui             : http://{bind if bind != '0.0.0.0' else '127.0.0.1'}:{port}/")
        return 0

    print("http_health     : unreachable")
    # Active but not answering HTTP → error; stopped/not installed → ok
    return 1 if active_now else 0


def cmd_version(_args: argparse.Namespace) -> int:
    print(f"kubeops-install {__version__}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kubeops-install",
        description="Install and control the KubeOps Engine installer systemd service",
    )
    sub = p.add_subparsers(dest="command", required=True)

    i = sub.add_parser("install", help="Install package unit + env and start the server")
    i.set_defaults(func=cmd_install)

    u = sub.add_parser(
        "uninstall",
        help="Stop/disable and remove kubeops-installer.service from the host",
    )
    u.add_argument(
        "--purge",
        action="store_true",
        help="Also delete /etc/kubeops/installer.env (API token)",
    )
    u.set_defaults(func=cmd_uninstall)

    s = sub.add_parser("start", help="Start kubeops-installer.service")
    s.set_defaults(func=cmd_start)

    t = sub.add_parser("stop", help="Stop kubeops-installer.service")
    t.set_defaults(func=cmd_stop)

    r = sub.add_parser(
        "restart",
        help="Reinstall package into venv, refresh unit, restart service (aligns running API with on-disk configs)",
    )
    r.set_defaults(func=cmd_restart)

    st = sub.add_parser("status", help="Show service, env, and HTTP health details")
    st.set_defaults(func=cmd_status)

    v = sub.add_parser("version", help="Print kubeops-install version")
    v.set_defaults(func=cmd_version)

    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
