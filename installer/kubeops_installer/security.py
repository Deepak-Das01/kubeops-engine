"""Production auth helpers for the KubeOps installer API."""

from __future__ import annotations

import hmac
import os
import secrets
from fastapi import Header, HTTPException, Query, Request


def generate_api_token() -> str:
    return secrets.token_urlsafe(32)


def get_required_api_token() -> str | None:
    """Return the configured API token, or None if auth is explicitly disabled."""
    tok = (os.environ.get("KUBEOPS_API_TOKEN") or "").strip()
    if tok:
        return tok
    # Fail closed unless explicitly disabled for break-glass lab use
    if os.environ.get("KUBEOPS_REQUIRE_AUTH", "1").strip() in {"0", "false", "no"}:
        return None
    return ""


def auth_enabled() -> bool:
    return get_required_api_token() is not None


def _extract_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return authorization.strip() or None


def require_api_token(
    authorization: str | None = Header(default=None),
    token: str | None = Query(default=None, description="API token (Ignition-compatible)"),
) -> None:
    expected = get_required_api_token()
    if expected is None:
        return  # auth disabled
    if expected == "":
        raise HTTPException(
            status_code=503,
            detail="KUBEOPS_API_TOKEN is not set; refuse to serve secrets without auth",
        )
    provided = _extract_bearer(authorization) or (token.strip() if token else None)
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


def check_request_token(request: Request) -> None:
    """Non-dependency form for StaticFiles-style handlers."""
    auth = request.headers.get("authorization")
    q = request.query_params.get("token")
    require_api_token(authorization=auth, token=q)
