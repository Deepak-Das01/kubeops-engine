from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import uvicorn

from . import __version__
from .generator import DEFAULT_OUTPUT, find_butane, generate, zip_output
from .mirror import artifact_status, ensure_artifacts
from .models import ClusterSpec, DEFAULT_POD_CIDR, NodeSpec


def _parse_node(value: str) -> NodeSpec:
    # hostname:role or hostname:role:ip
    parts = value.split(":")
    if len(parts) == 2:
        host, role = parts
        return NodeSpec(hostname=host, role=role)  # type: ignore[arg-type]
    if len(parts) == 3:
        host, role, ip = parts
        return NodeSpec(hostname=host, role=role, ip=ip)  # type: ignore[arg-type]
    raise argparse.ArgumentTypeError("expected hostname:role or hostname:role:ip")


def _load_ssh_keys(args: argparse.Namespace) -> list[str]:
    keys: list[str] = []
    for k in args.ssh_key or []:
        keys.append(k)
    for f in args.ssh_key_file or []:
        keys.append(Path(f).read_text(encoding="utf-8"))
    return keys


def cmd_generate(args: argparse.Namespace) -> int:
    password = args.password
    if args.password_env:
        password = os.environ.get(args.password_env) or password

    cni = args.cni
    pod_cidr = args.pod_cidr
    if not pod_cidr:
        pod_cidr = DEFAULT_POD_CIDR[cni]

    join_url = args.join_info_url
    if args.auto_bootstrap and not join_url:
        join_url = f"{args.serve_base.rstrip('/')}/api/cluster/join-info"
    artifact_url = args.artifact_base
    if args.auto_bootstrap and not artifact_url:
        artifact_url = f"{args.serve_base.rstrip('/')}/artifacts"

    if args.auto_bootstrap:
        print(f"ensuring host artifacts for {args.k8s_version}...")
        ensure_artifacts(args.k8s_version)

    api_token = args.api_token or os.environ.get("KUBEOPS_API_TOKEN") or None
    if getattr(args, "install_kubeops_platform", False):
        from .platform_bundle import ensure_platform_bundle

        print("building kubeops-platform artifact bundle...")
        ensure_platform_bundle(version=getattr(args, "platform_version", None))

    spec = ClusterSpec(
        cluster_name=getattr(args, "cluster_name", None) or "cluster",
        cni=cni,
        pod_cidr=pod_cidr,
        k8s_version=args.k8s_version,
        ssh_keys=_load_ssh_keys(args),
        password=password,
        nodes=list(args.node),
        auto_bootstrap=args.auto_bootstrap,
        control_plane_endpoint=args.control_plane_endpoint,
        join_info_url=join_url if args.auto_bootstrap else None,
        artifact_base_url=artifact_url if args.auto_bootstrap else None,
        api_token=api_token,
        bootstrap_token_ttl=args.bootstrap_token_ttl,
        install_kubeops_platform=bool(
            getattr(args, "install_kubeops_platform", False)
        ),
        platform_version=getattr(args, "platform_version", None),
        untaint_control_planes=bool(
            getattr(args, "untaint_control_planes", False)
        ),
    )
    butane = find_butane()
    out = generate(
        spec,
        Path(args.out) if args.out else None,
        serve_base=args.serve_base,
        butane_bin=butane,
    )
    zpath = zip_output(out)
    print(f"zip: {zpath}")
    # Persist token for serve process
    if spec.api_token:
        os.environ["KUBEOPS_API_TOKEN"] = spec.api_token
    print(f"generated: {out}")
    for p in sorted(out.iterdir()):
        if p.name.startswith("."):
            continue
        print(f"  {p.name}")
    if spec.auto_bootstrap:
        print(f"auto-bootstrap: endpoint={spec.control_plane_endpoint}")
        print(f"join-info: {spec.join_info_url}")
        print(f"artifacts: {spec.artifact_base_url}")
        print(f"api-token file: {out}/.api-token  (chmod 600)")
        print("export KUBEOPS_API_TOKEN=$(cat %s/.api-token) before serve" % out)
    print(
        f"kubeops-platform: {'ENABLED (all CPs preload; primary deploys)' if spec.install_kubeops_platform else 'disabled'}"
    )
    print(
        f"untaint-control-planes: {'on' if spec.untaint_control_planes else 'off'}"
    )
    return 0


def cmd_artifacts(args: argparse.Namespace) -> int:
    ensure_artifacts(args.k8s_version)
    st = artifact_status(args.k8s_version)
    print(f"artifacts dir: {st['dir']}")
    print(f"ready: {st['ready']}")
    for p in st["present"]:
        print(f"  ok  {p}")
    for p in st["missing"]:
        print(f"  miss {p}")
    return 0 if st["ready"] else 1


def cmd_zip(args: argparse.Namespace) -> int:
    z = zip_output(Path(args.dir), Path(args.output) if args.output else None)
    print(f"wrote {z}")
    return 0


def cmd_iso(args: argparse.Namespace) -> int:
    from .iso_builder import (
        DEFAULT_BASE_ISO,
        DEFAULT_DEST_DEVICE,
        build_isos_for_dir,
        coreos_installer_version,
        find_coreos_installer,
        list_generate_dirs,
        resolve_generate_dir,
    )

    if args.iso_command == "list":
        for row in list_generate_dirs():
            isos = ",".join(row["iso_files"]) or "-"
            print(
                f"{row['id']}\tcluster={row['cluster_name'] or '-'}\t"
                f"nodes={','.join(row['nodes'])}\tisos={isos}"
            )
        return 0

    if args.iso_command == "status":
        try:
            exe = find_coreos_installer(args.coreos_installer)
            ver = coreos_installer_version(exe)
            print(f"coreos-installer: {ver} ({exe})")
        except Exception as e:  # noqa: BLE001
            print(f"coreos-installer: missing ({e})")
            return 1
        base = Path(args.base_iso) if args.base_iso else DEFAULT_BASE_ISO
        print(f"base_iso: {base} ({'ok' if base.is_file() else 'MISSING'})")
        print(f"default_dest_device: {DEFAULT_DEST_DEVICE}  (auto = largest suitable disk at boot)")
        return 0 if base.is_file() else 1

    # build
    gen = resolve_generate_dir(args.run or None)
    if args.dir:
        gen = Path(args.dir)
    results = build_isos_for_dir(
        gen,
        base_iso=Path(args.base_iso) if args.base_iso else None,
        dest_device=args.dest_device or "auto",
        hostnames=args.node or None,
        coreos_installer=args.coreos_installer,
        dest_console=(args.dest_console or None),
    )
    for r in results:
        mb = r.size_bytes / (1024 * 1024)
        print(f"wrote {r.iso} ({mb:.1f} MiB) dest={r.dest_device}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    os.environ["KUBEOPS_SERVE_DIR"] = str(Path(args.dir).resolve())
    # Load API token from generate output if not already set
    if not os.environ.get("KUBEOPS_API_TOKEN"):
        tok_file = Path(args.dir) / ".api-token"
        if tok_file.is_file():
            os.environ["KUBEOPS_API_TOKEN"] = tok_file.read_text(encoding="utf-8").strip()
    from .app import create_app

    app = create_app(serve_dir=Path(args.dir).resolve())
    print(f"serving Ignition from {args.dir} on http://{args.bind}:{args.port}/ign/")
    print(f"join-info API on http://{args.bind}:{args.port}/api/cluster/join-info (auth required)")
    print("Set KUBEOPS_BIND to a lab NIC IP to avoid exposing 0.0.0.0 in production.")
    uvicorn.run(app, host=args.bind, port=args.port, log_level="info")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kubeops-ignition",
        description="KubeOps Engine Ignition generator (CLI)",
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"kubeops-installer {__version__} (stable)",
    )
    sub = p.add_subparsers(dest="command", required=True)

    g = sub.add_parser("generate", help="Generate Butane + Ignition")
    g.add_argument(
        "--node",
        action="append",
        type=_parse_node,
        required=True,
        help="hostname:role[:ip] (repeatable)",
    )
    g.add_argument("--ssh-key", action="append", default=[],
                   help="SSH public key string (repeatable)")
    g.add_argument("--ssh-key-file", action="append", default=[],
                   help="file containing SSH public key(s)")
    g.add_argument(
        "--cluster-name",
        default="cluster",
        help="cluster name used in output dir/zip: YYYYMMDD-<name> (default: cluster)",
    )
    g.add_argument("--cni", choices=["calico", "flannel"], default="calico")
    g.add_argument("--pod-cidr", default=None)
    g.add_argument("--k8s-version", default="v1.31.4")
    g.add_argument("--password", default=None, help="optional password for core user")
    g.add_argument("--password-env", default=None,
                   help="read password from this environment variable")
    g.add_argument("--out", default=None, help="output directory")
    g.add_argument("--serve-base", default="http://HOST:8787",
                   help="base URL written into install-hints.txt")
    g.add_argument(
        "--auto-bootstrap",
        dest="auto_bootstrap",
        action="store_true",
        default=True,
        help="embed zero-touch kubeadm/CNI bootstrap (default)",
    )
    g.add_argument(
        "--no-auto-bootstrap",
        dest="auto_bootstrap",
        action="store_false",
        help="only prepare CRI-O/kubeadm; no init/join",
    )
    g.add_argument(
        "--control-plane-endpoint",
        default=None,
        help="API LB/VIP host:port (required for multi-CP auto-bootstrap)",
    )
    g.add_argument(
        "--join-info-url",
        default=None,
        help="URL for PUT/GET join credentials (default: <serve-base>/api/cluster/join-info)",
    )
    g.add_argument(
        "--artifact-base",
        default=None,
        help="HTTP base for kube/CNI artifacts (default: <serve-base>/artifacts)",
    )
    g.add_argument(
        "--api-token",
        default=None,
        help="API bearer token for join-info/artifacts/ign (default: env or generated)",
    )
    g.add_argument(
        "--bootstrap-token-ttl",
        default="24h",
        help="kubeadm bootstrap token TTL (default 24h; avoid 0 in production)",
    )
    g.add_argument(
        "--install-kubeops-platform",
        dest="install_kubeops_platform",
        action="store_true",
        default=False,
        help="after bootstrap, every CP preloads images; primary deploys kubeops-platform after all CPs Ready",
    )
    g.add_argument(
        "--no-install-kubeops-platform",
        dest="install_kubeops_platform",
        action="store_false",
        help="normal cluster only (default)",
    )
    g.add_argument(
        "--platform-version",
        default=None,
        help="kubeops-platform version to package (default: latest tag / VERSION)",
    )
    g.add_argument(
        "--untaint-control-planes",
        dest="untaint_control_planes",
        action="store_true",
        default=False,
        help="remove control-plane NoSchedule taint (allow workloads on CPs)",
    )
    g.add_argument(
        "--no-untaint-control-planes",
        dest="untaint_control_planes",
        action="store_false",
        help="keep control-plane NoSchedule taint (default)",
    )
    g.set_defaults(func=cmd_generate)

    a = sub.add_parser(
        "artifacts",
        help="Download kube/CNI binaries+manifests into installer/artifacts for lab mirror",
    )
    a.add_argument("--k8s-version", default="v1.31.4")
    a.set_defaults(func=cmd_artifacts)

    z = sub.add_parser("zip", help="Zip a generate output directory")
    z.add_argument("--dir", required=True)
    z.add_argument("--output", default=None)
    z.set_defaults(func=cmd_zip)

    iso = sub.add_parser(
        "iso",
        help="Build per-node FCOS live ISOs with embedded Ignition (unattended install)",
    )
    iso_sub = iso.add_subparsers(dest="iso_command", required=True)
    iso_list = iso_sub.add_parser("list", help="List generate dirs with .ign files")
    iso_list.set_defaults(func=cmd_iso)
    iso_status = iso_sub.add_parser("status", help="Check coreos-installer + base ISO")
    iso_status.add_argument("--base-iso", default=None)
    iso_status.add_argument("--coreos-installer", default=None)
    iso_status.set_defaults(func=cmd_iso)
    iso_build = iso_sub.add_parser(
        "build",
        help="Customize base live ISO per node (.ign → .iso with --dest-device)",
    )
    iso_build.add_argument(
        "--run",
        default=None,
        help="generate id under installer/output/ (default: newest)",
    )
    iso_build.add_argument("--dir", default=None, help="explicit generate directory")
    iso_build.add_argument(
        "--base-iso",
        default=None,
        help="FCOS live ISO path (default: KUBEOPS_BASE_ISO or libvirt images)",
    )
    iso_build.add_argument(
        "--dest-device",
        default="auto",
        help="auto (default: largest suitable disk at boot) or fixed /dev/vda|/dev/sda|...",
    )
    iso_build.add_argument(
        "--node",
        action="append",
        default=[],
        help="hostname to build (repeatable; default: all .ign in dir)",
    )
    iso_build.add_argument(
        "--dest-console",
        default="ttyS0,115200n8",
        help="console for installed system (empty string to skip)",
    )
    iso_build.add_argument("--coreos-installer", default=None)
    iso_build.set_defaults(func=cmd_iso)

    s = sub.add_parser("serve", help="HTTP-serve .ign files for ISO installs")
    s.add_argument("--dir", required=True)
    s.add_argument("--port", type=int, default=int(os.environ.get("KUBEOPS_PORT", "8787")))
    s.add_argument("--bind", default="0.0.0.0")
    s.set_defaults(func=cmd_serve)

    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        code = args.func(args)
    except Exception as e:  # noqa: BLE001
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(1) from e
    raise SystemExit(code)


if __name__ == "__main__":
    main()
