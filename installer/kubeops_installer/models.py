from __future__ import annotations

import ipaddress
import os
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

CNI = Literal["calico", "flannel"]
Role = Literal["control-plane", "worker"]

DEFAULT_POD_CIDR = {
    "calico": "192.168.0.0/16",
    "flannel": "10.244.0.0/16",
}


class NodeSpec(BaseModel):
    hostname: str = Field(min_length=1, max_length=253)
    role: Role
    ip: str | None = None

    @field_validator("hostname")
    @classmethod
    def valid_hostname(cls, v: str) -> str:
        v = v.strip().lower().rstrip(".")
        if not v or len(v) > 253:
            raise ValueError("invalid hostname")
        # Common UI mistake: putting the node IP in the hostname field
        try:
            ipaddress.IPv4Address(v)
            raise ValueError(
                f'"{v}" looks like an IP — put that in the IP field; '
                "hostname must be a name like cp1 or cp1.kubeops.com"
            )
        except ipaddress.AddressValueError:
            pass
        # DNS hostname / FQDN: labels of a-z, 0-9, hyphen (e.g. cp1 or cp1.kubeops.com)
        label = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
        if not re.fullmatch(rf"{label}(\.{label})*", v):
            raise ValueError(
                "hostname must be DNS name (a-z, 0-9, hyphen, dots), "
                "e.g. cp1 or cp1.kubeops.com"
            )
        return v

    @field_validator("ip")
    @classmethod
    def valid_ip(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        ipaddress.IPv4Address(v)
        return v


class ClusterSpec(BaseModel):
    cluster_name: str = Field(min_length=1, max_length=63, default="cluster")
    cni: CNI = "calico"
    pod_cidr: str | None = None
    k8s_version: str = "v1.31.4"
    ssh_keys: list[str] = Field(min_length=1)
    password: str | None = None
    nodes: list[NodeSpec] = Field(min_length=1)
    # Zero-touch bootstrap
    auto_bootstrap: bool = True
    control_plane_endpoint: str | None = None  # host:port VIP / LB
    join_info_url: str | None = None  # PUT/GET join credentials
    # Host HTTP base for kube binaries / CNI manifests (e.g. http://192.168.200.1:8787/artifacts)
    artifact_base_url: str | None = None
    # Shared secret for join-info + artifact API (Bearer / ?token=)
    api_token: str | None = None
    # kubeadm bootstrap token TTL (seconds). Default 24h. Use 0 only for break-glass.
    bootstrap_token_ttl: str = "24h"
    # After HA/SNO bootstrap, install kubeops-platform (console + operators) on primary CP
    install_kubeops_platform: bool = False
    # Platform package version: None/"latest" → newest tag or working-tree VERSION
    platform_version: str | None = None
    # Remove control-plane NoSchedule taint so workloads can schedule on CPs (CP-only labs)
    untaint_control_planes: bool = False

    @field_validator("platform_version")
    @classmethod
    def valid_platform_version(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = str(v).strip().lower()
        if not v or v in {"latest", "default", "current"}:
            return None
        if not re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.]+)?", v):
            raise ValueError("platform_version must be 'latest' or X.Y.Z")
        return v.lstrip("v")

    @field_validator("cluster_name")
    @classmethod
    def valid_cluster_name(cls, v: str) -> str:
        v = (v or "").strip().lower()
        v = re.sub(r"[^a-z0-9-]+", "-", v)
        v = re.sub(r"-{2,}", "-", v).strip("-")
        if not v:
            raise ValueError("cluster_name is required (letters, numbers, hyphens)")
        if len(v) > 63:
            v = v[:63].rstrip("-")
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", v):
            raise ValueError(
                "cluster_name must be lowercase DNS-ish (a-z, 0-9, hyphen), e.g. lab-ha"
            )
        return v

    @field_validator("ssh_keys")
    @classmethod
    def clean_keys(cls, keys: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in keys:
            for line in raw.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if not (
                    line.startswith("ssh-")
                    or line.startswith("ecdsa-")
                    or line.startswith("sk-")
                ):
                    raise ValueError(f"not a public key line: {line[:40]}...")
                cleaned.append(line)
        if not cleaned:
            raise ValueError("at least one SSH public key is required")
        return cleaned

    @field_validator("password")
    @classmethod
    def empty_password_none(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @field_validator("control_plane_endpoint")
    @classmethod
    def valid_endpoint(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if "://" in v:
            raise ValueError("control_plane_endpoint must be host:port (no scheme)")
        if ":" not in v:
            v = f"{v}:6443"
        host, _, port = v.rpartition(":")
        if not host or not port.isdigit():
            raise ValueError("control_plane_endpoint must be host:port")
        return f"{host}:{port}"

    @field_validator("join_info_url")
    @classmethod
    def valid_join_url(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if not re.match(r"^https?://", v):
            raise ValueError("join_info_url must start with http:// or https://")
        return v.rstrip("/")

    @field_validator("artifact_base_url")
    @classmethod
    def valid_artifact_url(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            return None
        if not re.match(r"^https?://", v):
            raise ValueError("artifact_base_url must start with http:// or https://")
        return v.rstrip("/")

    @model_validator(mode="after")
    def defaults_and_nodes(self) -> ClusterSpec:
        if not self.pod_cidr:
            self.pod_cidr = DEFAULT_POD_CIDR[self.cni]
        hostnames = [n.hostname for n in self.nodes]
        if len(hostnames) != len(set(hostnames)):
            raise ValueError("hostnames must be unique")
        cps = [n for n in self.nodes if n.role == "control-plane"]
        if not cps:
            raise ValueError("at least one control-plane node is required")
        if not self.k8s_version.startswith("v"):
            self.k8s_version = f"v{self.k8s_version}"
        if self.auto_bootstrap:
            missing_ip = [n.hostname for n in self.nodes if not n.ip]
            if missing_ip:
                raise ValueError(
                    "auto_bootstrap requires an IP for every node "
                    f"(missing: {', '.join(missing_ip)})"
                )
            if not self.control_plane_endpoint:
                # Single CP: use that node IP:6443; multi-CP requires explicit VIP/LB
                if len(cps) == 1 and cps[0].ip:
                    self.control_plane_endpoint = f"{cps[0].ip}:6443"
                else:
                    raise ValueError(
                        "auto_bootstrap with multiple control-planes requires "
                        "control_plane_endpoint (HAProxy/VIP host:port)"
                    )
            if not self.join_info_url:
                raise ValueError(
                    "auto_bootstrap requires join_info_url "
                    "(installer API, e.g. http://192.168.200.1:8787/api/cluster/join-info)"
                )
            # Default artifact mirror next to join-info host when possible
            if not self.artifact_base_url and self.join_info_url:
                base = self.join_info_url
                if base.endswith("/api/cluster/join-info"):
                    base = base[: -len("/api/cluster/join-info")]
                self.artifact_base_url = f"{base.rstrip('/')}/artifacts"
            if not self.api_token:
                # Generated later in generate() if still empty; require non-empty for prod
                pass
            ttl = (self.bootstrap_token_ttl or "24h").strip()
            if not ttl:
                ttl = "24h"
            # Production: reject infinite kubeadm tokens unless explicitly overridden
            if ttl in {"0", "0s"} and not os.environ.get("KUBEOPS_ALLOW_TOKEN_TTL_ZERO"):
                raise ValueError(
                    "bootstrap_token_ttl=0 is disabled for production; "
                    "use a finite TTL (e.g. 24h) or set KUBEOPS_ALLOW_TOKEN_TTL_ZERO=1"
                )
            self.bootstrap_token_ttl = ttl
        if self.install_kubeops_platform and not self.auto_bootstrap:
            raise ValueError(
                "install_kubeops_platform requires auto_bootstrap "
                "(platform installs after kubeadm on the primary CP)"
            )
        return self
