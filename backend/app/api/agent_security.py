"""Authorization boundary for the FastAPI agent task API (HTTP and WebSocket).

KiteHut has no user identity system yet, so the agent API fails closed:

* ``AGENT_API_TOKEN`` — when set, requests must send
  ``Authorization: Bearer <token>`` (HTTP) or the same header/``?token=``
  (WebSocket).  Comparison is constant-time.
* When no token is configured the API is disabled unless
  ``AGENT_API_ALLOW_LOCAL=true`` is set explicitly.  Local mode only accepts
  loopback clients (and the in-process ASGI test client).
* ``AGENT_ALLOWED_REPOSITORIES`` — comma-separated absolute repository roots.
  Every task repository must resolve inside one of these roots.  An empty
  allowlist denies all repositories (fail closed).

These values are trusted server configuration and can never be supplied by a
request body.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Optional

from fastapi import Header, HTTPException, Request, WebSocket, status

from app.core.config import settings

_LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


def _bearer_token(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    scheme, _, credentials = authorization.partition(" ")
    if scheme.strip().lower() != "bearer":
        return None
    token = credentials.strip()
    return token or None


def _token_matches(provided: Optional[str], configured: str) -> bool:
    if provided is None:
        return False
    return secrets.compare_digest(provided.encode("utf-8"), configured.encode("utf-8"))


def _is_local_host(host: Optional[str]) -> bool:
    return (host or "").strip().lower() in _LOCAL_HOSTS


def _failure(detail: str, code: int = status.HTTP_401_UNAUTHORIZED, headers: Optional[dict] = None) -> HTTPException:
    return HTTPException(status_code=code, detail=detail, headers=headers or {})


def authenticate_agent_authorization(
    authorization: Optional[str], client_host: Optional[str]
) -> str:
    """Authenticate an HTTP request; return a principal label or raise."""
    configured = settings.agent_api_token
    if configured is not None:
        provided = _bearer_token(authorization)
        if not _token_matches(provided, configured):
            raise _failure(
                "Valid agent API credentials are required.",
                status.HTTP_401_UNAUTHORIZED,
                {"WWW-Authenticate": "Bearer"},
            )
        return "agent-api-token"

    if settings.agent_api_allow_local:
        if _is_local_host(client_host):
            return "agent-api-local"
        raise _failure(
            "Local agent API mode only accepts loopback clients.",
            status.HTTP_403_FORBIDDEN,
        )

    raise _failure(
        "Agent API is disabled: no server-side token is configured. "
        "Set AGENT_API_TOKEN (and AGENT_ALLOWED_REPOSITORIES) or explicitly "
        "enable AGENT_API_ALLOW_LOCAL=true for loopback-only use.",
        status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def require_agent_api_access(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> str:
    """FastAPI dependency: authorize agent task HTTP endpoints."""
    host = request.client.host if request.client else None
    return authenticate_agent_authorization(authorization, host)


def authorize_agent_websocket(websocket: WebSocket) -> Optional[str]:
    """Authorize a WebSocket connection using the same policy as HTTP.

    Returns an error message on failure, or ``None`` when authorized.
    """
    authorization = websocket.headers.get("authorization")
    if not authorization:
        token = websocket.query_params.get("token")
        if token:
            authorization = f"Bearer {token}"
    host = websocket.client.host if websocket.client else None
    try:
        authenticate_agent_authorization(authorization, host)
    except HTTPException as exc:
        return str(exc.detail)
    return None


def authorize_agent_repository(repository_path: str) -> Path:
    """Resolve ``repository_path`` and require it inside an authorized root."""
    roots = settings.allowed_agent_roots
    if not roots:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "No repositories are authorized for the agent API on this server. "
                "Set AGENT_ALLOWED_REPOSITORIES."
            ),
        )
    try:
        requested = Path(repository_path).resolve()
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Repository path is not authorized.",
        )

    requested_key = os.path.normcase(str(requested))
    for root in roots:
        root_key = os.path.normcase(str(root))
        if requested_key == root_key or requested_key.startswith(root_key + os.sep):
            break
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Repository path is not authorized.",
        )

    if not requested.exists() or not requested.is_dir():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Repository path '{repository_path}' does not exist or is not a directory.",
        )
    return requested
