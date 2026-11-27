from __future__ import annotations

import json
import os
import socket
import threading
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .generator import (
    DEFAULT_OUTPUT,
    find_butane,
    generate,
    prune_old_cluster_outputs,
    zip_output,
)
from .mirror import ARTIFACTS_DIR, artifact_status, ensure_artifacts
from .models import ClusterSpec, NodeSpec
from .progress import (
    clear_progress,
    load_progress,
    mark_ignition_fetched,
    progress_summary,
    upsert_progress,
)
from .security import auth_enabled, generate_api_token, require_api_token

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
JOIN_INFO_PATH = DEFAULT_OUTPUT / ".join-info.json"
_join_lock = threading.Lock()


class GenerateRequest(BaseModel):
    cluster_name: str = "cluster"
    cni: str = "calico"
    pod_cidr: str | None = None
    k8s_version: str = "v1.31.4"
    ssh_keys_text: str = Field(min_length=1)
    password: str | None = None
    nodes: list[NodeSpec]
    serve_host: str | None = None
    serve_port: int | None = None
    auto_bootstrap: bool = True
    control_plane_endpoint: str | None = None
    join_info_url: str | None = None
    artifact_base_url: str | None = None
    bootstrap_token_ttl: str = "24h"


class JoinInfo(BaseModel):
    control_plane_endpoint: str
    token: str
    certificate_key: str = ""
    ca_cert_hash: str = ""
    k8s_version: str | None = None
    published_at: str | None = None


class NodeProgressUpdate(BaseModel):
    hostname: str | None = None
    role: str | None = None
    bootstrap: str | None = None
    ip: str | None = None
    phase: str | None = None
    percent: int | None = None
    detail: str | None = None
    markers: dict[str, bool] | None = None
    conditions: dict[str, Any] | None = None
    last_error: str | None = None
    source: str = "agent"


def _pick_port(preferred: int = 8787) -> int:
    env = os.environ.get("KUBEOPS_PORT")
    if env:
        return int(env)
    for port in range(preferred, preferred + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port found")


def _ensure_host_api_token() -> str:
    tok = (os.environ.get("KUBEOPS_API_TOKEN") or "").strip()
    if tok:
        return tok
    if os.environ.get("KUBEOPS_REQUIRE_AUTH", "1").strip() in {"0", "false", "no"}:
        return ""
    tok = generate_api_token()
    os.environ["KUBEOPS_API_TOKEN"] = tok
    print("Generated KUBEOPS_API_TOKEN for this process (export it to persist across restarts)")
    print(f"KUBEOPS_API_TOKEN={tok}")
    return tok


def _load_join_info() -> dict[str, Any] | None:
    with _join_lock:
        if not JOIN_INFO_PATH.is_file():
            return None
        try:
            return json.loads(JOIN_INFO_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None


def _save_join_info(data: dict[str, Any]) -> None:
    JOIN_INFO_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = JOIN_INFO_PATH.with_suffix(".tmp")
    with _join_lock:
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(JOIN_INFO_PATH)


def _resolve_under(base: Path, name: str) -> Path:
    base_r = base.resolve()
    path = (base_r / name).resolve()
    if not str(path).startswith(str(base_r) + os.sep) and path != base_r:
        raise HTTPException(400, "invalid path")
    return path


def create_app(serve_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title="KubeOps Engine Ignition Installer", version=__version__)
    state: dict = {"latest_dir": None, "serve_dir": serve_dir}
    _ensure_host_api_token()

    if STATIC_DIR.is_dir():
        app.mount(
            "/static",
            StaticFiles(directory=str(STATIC_DIR)),
            name="static",
        )

    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(500, "UI missing")
        return HTMLResponse(index_path.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict:
        summary = progress_summary()
        return {
            "ok": True,
            "version": __version__,
            "release": "stable",
            "butane": bool(find_butane()),
            "latest": str(state["latest_dir"]) if state["latest_dir"] else None,
            "join_info": _load_join_info() is not None,
            "auth_required": auth_enabled(),
            "artifacts": {
                k: v
                for k, v in artifact_status().items()
                if k != "checksums"  # keep health payload small / non-sensitive
            },
            **summary,
        }

    @app.get("/api/cluster/progress", dependencies=[Depends(require_api_token)])
    def get_progress() -> dict:
        return load_progress()

    @app.delete("/api/cluster/progress", dependencies=[Depends(require_api_token)])
    def delete_progress() -> dict:
        clear_progress()
        return {"ok": True}

    def _upsert_node_progress(hostname: str, body: NodeProgressUpdate) -> dict:
        host = (body.hostname or hostname).strip()
        if not host:
            raise HTTPException(400, "hostname required")
        try:
            node = upsert_progress(
                host,
                phase=body.phase,
                percent=body.percent,
                detail=body.detail,
                role=body.role,
                bootstrap=body.bootstrap,
                ip=body.ip,
                markers=body.markers,
                conditions=body.conditions,
                last_error=body.last_error,
                source=body.source or "agent",
            )
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "node": node}

    @app.put(
        "/api/cluster/nodes/{hostname}/progress",
        dependencies=[Depends(require_api_token)],
    )
    def put_node_progress(hostname: str, body: NodeProgressUpdate) -> dict:
        return _upsert_node_progress(hostname, body)

    # Busybox wget in the progress static pod only supports POST
    @app.post(
        "/api/cluster/nodes/{hostname}/progress",
        dependencies=[Depends(require_api_token)],
    )
    def post_node_progress(hostname: str, body: NodeProgressUpdate) -> dict:
        return _upsert_node_progress(hostname, body)

    @app.post("/api/artifacts/ensure", dependencies=[Depends(require_api_token)])
    def api_ensure_artifacts(k8s_version: str = "v1.31.4") -> dict:
        try:
            ensure_artifacts(k8s_version)
            return artifact_status(k8s_version)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=str(e)) from e

    @app.get("/artifacts/{path:path}", dependencies=[Depends(require_api_token)])
    def get_artifact(path: str) -> FileResponse:
        # Prevent path escape from artifacts dir
        try:
            full = _resolve_under(ARTIFACTS_DIR, path)
        except HTTPException:
            raise
        if not full.is_file():
            raise HTTPException(404, "artifact not found")
        return FileResponse(full)

    @app.put("/api/cluster/join-info", dependencies=[Depends(require_api_token)])
    def put_join_info(info: JoinInfo) -> dict:
        if not info.ca_cert_hash:
            raise HTTPException(400, "ca_cert_hash is required")
        data = info.model_dump()
        _save_join_info(data)
        return {"ok": True}

    @app.get("/api/cluster/join-info", dependencies=[Depends(require_api_token)])
    def get_join_info() -> dict:
        data = _load_join_info()
        if not data:
            raise HTTPException(404, "join-info not published yet")
        return data

    @app.delete("/api/cluster/join-info", dependencies=[Depends(require_api_token)])
    def delete_join_info() -> dict:
        with _join_lock:
            if JOIN_INFO_PATH.is_file():
                JOIN_INFO_PATH.unlink()
        return {"ok": True}

    @app.post("/api/generate")
    def api_generate(req: GenerateRequest) -> dict:
        try:
            butane = find_butane()
            port = req.serve_port or int(os.environ.get("KUBEOPS_PORT", "8787"))
            host = req.serve_host or "HOST"
            serve_base = f"http://{host}:{port}"
            join_url = req.join_info_url or f"{serve_base}/api/cluster/join-info"
            artifact_url = req.artifact_base_url or f"{serve_base}/artifacts"
            api_token = _ensure_host_api_token()
            if req.auto_bootstrap:
                ensure_artifacts(req.k8s_version)
            spec = ClusterSpec(
                cluster_name=req.cluster_name or "cluster",
                cni=req.cni,  # type: ignore[arg-type]
                pod_cidr=req.pod_cidr,
                k8s_version=req.k8s_version,
                ssh_keys=[req.ssh_keys_text],
                password=req.password,
                nodes=req.nodes,
                auto_bootstrap=req.auto_bootstrap,
                control_plane_endpoint=req.control_plane_endpoint,
                join_info_url=join_url if req.auto_bootstrap else None,
                artifact_base_url=artifact_url if req.auto_bootstrap else None,
                api_token=api_token or None,
                bootstrap_token_ttl=req.bootstrap_token_ttl,
            )
            if req.auto_bootstrap and JOIN_INFO_PATH.is_file():
                JOIN_INFO_PATH.unlink(missing_ok=True)
            out = generate(spec, serve_base=serve_base, butane_bin=butane)
            state["latest_dir"] = out
            state["serve_dir"] = out
            zpath = zip_output(out)  # YYYYMMDD-cluster-name.zip
            prune_old_cluster_outputs(DEFAULT_OUTPUT, protect=out)
            files = sorted(
                p.name
                for p in out.iterdir()
                if p.is_file() and not p.name.startswith(".")
            )
            q = f"?token={api_token}" if api_token else ""
            ign_urls = {
                n.hostname: f"{serve_base}/ign/{n.hostname}.ign{q}" for n in spec.nodes
            }
            return {
                "id": out.name,
                "cluster_name": spec.cluster_name,
                "dir": str(out),
                "files": files,
                "zip": str(zpath),
                "download_url": f"/api/download/{zpath.name}{q}",
                "ign_urls": ign_urls,
                "cni": spec.cni,
                "pod_cidr": spec.pod_cidr,
                "auto_bootstrap": spec.auto_bootstrap,
                "control_plane_endpoint": spec.control_plane_endpoint,
                "join_info_url": spec.join_info_url,
                "artifact_base_url": spec.artifact_base_url,
                "auth_required": True,
                "api_token": api_token,
                "artifacts": artifact_status(req.k8s_version),
                "progress": load_progress(),
            }
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(e)) from e

    @app.get("/api/download/{name}", dependencies=[Depends(require_api_token)])
    def download(name: str) -> FileResponse:
        if not name.endswith(".zip"):
            name = f"{name}.zip"
        # basename only
        name = Path(name).name
        path = _resolve_under(DEFAULT_OUTPUT, name)
        if not path.is_file():
            raise HTTPException(404, "zip not found")
        return FileResponse(path, filename=name, media_type="application/zip")

    @app.get("/ign/{name}", dependencies=[Depends(require_api_token)])
    def ign_file(name: str) -> FileResponse:
        # ISO installs pass ?token= because they cannot set Authorization
        name = Path(name).name
        if not name.endswith(".ign"):
            name = f"{name}.ign"
        if state["serve_dir"]:
            base = Path(state["serve_dir"])
        elif state["latest_dir"]:
            base = Path(state["latest_dir"])
        else:
            dirs = sorted(
                [d for d in DEFAULT_OUTPUT.glob("*") if d.is_dir()],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if not dirs:
                raise HTTPException(404, "no generated output")
            base = dirs[0]
        path = _resolve_under(base, name)
        if not path.is_file() or path.suffix != ".ign":
            raise HTTPException(404, f"{name} not found")
        # First successful /ign GET = install started for that CP
        try:
            mark_ignition_fetched(name)
        except Exception:  # noqa: BLE001
            pass
        return FileResponse(path, media_type="application/vnd.coreos.ignition+json")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp: Response = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return app


def run() -> None:
    port = _pick_port()
    os.environ["KUBEOPS_PORT"] = str(port)
    bind = os.environ.get("KUBEOPS_BIND", "0.0.0.0")
    tok = _ensure_host_api_token()
    try:
        ensure_artifacts(os.environ.get("KUBEOPS_K8S_VERSION", "v1.31.4"))
        print(f"Artifact mirror ready → http://{bind}:{port}/artifacts/ (auth required)")
    except Exception as e:  # noqa: BLE001
        print(f"WARNING: artifact prefetch failed: {e}")
    app = create_app()
    print(f"KubeOps Engine Ignition GUI → http://{bind}:{port}/")
    print(f"Auth: {'ENABLED' if tok else 'DISABLED (KUBEOPS_REQUIRE_AUTH=0)'}")
    if tok:
        print("Use Authorization: Bearer $KUBEOPS_API_TOKEN or ?token= for /ign and /artifacts")
    print(f"Join-info API → http://<host>:{port}/api/cluster/join-info")
    import uvicorn

    uvicorn.run(app, host=bind, port=port, log_level="info")
