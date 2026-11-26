from __future__ import annotations

import json
import os
import socket
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .generator import DEFAULT_OUTPUT, find_butane, generate, zip_output
from .mirror import ARTIFACTS_DIR, artifact_status, ensure_artifacts
from .models import ClusterSpec, NodeSpec

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
JOIN_INFO_PATH = DEFAULT_OUTPUT / ".join-info.json"
_join_lock = threading.Lock()


class GenerateRequest(BaseModel):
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


class JoinInfo(BaseModel):
    control_plane_endpoint: str
    token: str
    certificate_key: str = ""
    ca_cert_hash: str = ""
    k8s_version: str | None = None
    published_at: str | None = None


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


def create_app(serve_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title="KubeOps Engine Ignition Installer", version="0.3.0")
    state: dict = {"latest_dir": None, "serve_dir": serve_dir}

    if STATIC_DIR.is_dir():
        app.mount(
            "/static",
            StaticFiles(directory=str(STATIC_DIR)),
            name="static",
        )

    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    app.mount(
        "/artifacts",
        StaticFiles(directory=str(ARTIFACTS_DIR)),
        name="artifacts",
    )

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(500, "UI missing")
        return HTMLResponse(index_path.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict:
        return {
            "ok": True,
            "butane": bool(find_butane()),
            "latest": str(state["latest_dir"]) if state["latest_dir"] else None,
            "join_info": _load_join_info() is not None,
            "artifacts": artifact_status(),
        }

    @app.post("/api/artifacts/ensure")
    def api_ensure_artifacts(k8s_version: str = "v1.31.4") -> dict:
        try:
            ensure_artifacts(k8s_version)
            return artifact_status(k8s_version)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=str(e)) from e

    @app.put("/api/cluster/join-info")
    def put_join_info(info: JoinInfo) -> dict:
        data = info.model_dump()
        _save_join_info(data)
        return {"ok": True}

    @app.get("/api/cluster/join-info")
    def get_join_info() -> dict:
        data = _load_join_info()
        if not data:
            raise HTTPException(404, "join-info not published yet")
        return data

    @app.delete("/api/cluster/join-info")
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
            # Prefetch binaries/manifests so nodes pull from the lab host
            if req.auto_bootstrap:
                ensure_artifacts(req.k8s_version)
            spec = ClusterSpec(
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
            )
            if req.auto_bootstrap and JOIN_INFO_PATH.is_file():
                JOIN_INFO_PATH.unlink(missing_ok=True)
            out = generate(spec, serve_base=serve_base, butane_bin=butane)
            state["latest_dir"] = out
            state["serve_dir"] = out
            zpath = zip_output(out, out.with_suffix(".zip"))
            files = sorted(p.name for p in out.iterdir() if p.is_file())
            ign_urls = {
                n.hostname: f"{serve_base}/ign/{n.hostname}.ign" for n in spec.nodes
            }
            return {
                "id": out.name,
                "dir": str(out),
                "files": files,
                "zip": str(zpath),
                "download_url": f"/api/download/{out.name}.zip",
                "ign_urls": ign_urls,
                "cni": spec.cni,
                "pod_cidr": spec.pod_cidr,
                "auto_bootstrap": spec.auto_bootstrap,
                "control_plane_endpoint": spec.control_plane_endpoint,
                "join_info_url": spec.join_info_url,
                "artifact_base_url": spec.artifact_base_url,
                "artifacts": artifact_status(req.k8s_version),
            }
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=str(e)) from e

    @app.get("/api/download/{name}")
    def download(name: str) -> FileResponse:
        if not name.endswith(".zip"):
            name = f"{name}.zip"
        path = (DEFAULT_OUTPUT / name).resolve()
        if not str(path).startswith(str(DEFAULT_OUTPUT.resolve())):
            raise HTTPException(400, "invalid path")
        if not path.is_file():
            raise HTTPException(404, "zip not found")
        return FileResponse(path, filename=name, media_type="application/zip")

    @app.get("/ign/{name}")
    def ign_file(name: str) -> FileResponse:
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
        path = (base / name).resolve()
        if not path.is_file() or path.suffix != ".ign":
            raise HTTPException(404, f"{name} not found")
        return FileResponse(path, media_type="application/vnd.coreos.ignition+json")

    return app


def run() -> None:
    port = _pick_port()
    os.environ["KUBEOPS_PORT"] = str(port)
    # Warm artifact cache in background-friendly sync call
    try:
        ensure_artifacts(os.environ.get("KUBEOPS_K8S_VERSION", "v1.31.4"))
        print(f"Artifact mirror ready → http://0.0.0.0:{port}/artifacts/")
    except Exception as e:  # noqa: BLE001
        print(f"WARNING: artifact prefetch failed: {e}")
    app = create_app()
    print(f"KubeOps Engine Ignition GUI → http://0.0.0.0:{port}/")
    print(f"Ignition URLs after generate → http://<host>:{port}/ign/<hostname>.ign")
    print(f"Join-info API → http://<host>:{port}/api/cluster/join-info")
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
