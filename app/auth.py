"""Authentication strategies for talking to the Atlassian Remote MCP server.

Two modes are supported, picked at startup from `AUTH_MODE`:

  - `oauth`     — OAuth 2.1 authorization code + PKCE + Dynamic Client
                  Registration. Browser-based, best for interactive use.
  - `api_token` — Atlassian Cloud API token (created at
                  id.atlassian.com/manage-profile/security/api-tokens).
                  Headless, but the site admin must enable API-token
                  authentication for the Rovo MCP server first.

Both strategies return an `httpx.Auth` instance, which `streamablehttp_client`
accepts directly — that's why the rest of the app doesn't need to know which
mode is active.
"""

from __future__ import annotations

import asyncio
import os
import webbrowser
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import httpx
from mcp.client.auth import OAuthClientProvider
from mcp.shared.auth import OAuthClientMetadata

from app.token_storage import FileTokenStorage


class AuthMode(str, Enum):
    OAUTH = "oauth"
    API_TOKEN = "api_token"

    @classmethod
    def from_env(cls, value: str | None) -> "AuthMode":
        raw = (value or cls.OAUTH.value).strip().lower()
        try:
            return cls(raw)
        except ValueError as exc:
            allowed = ", ".join(m.value for m in cls)
            raise RuntimeError(
                f"Invalid AUTH_MODE={raw!r}. Expected one of: {allowed}."
            ) from exc


@dataclass(frozen=True)
class AuthConfig:
    mode: AuthMode
    server_url: str
    cache_dir: Path
    # OAuth-only
    redirect_uri: str | None = None
    client_name: str | None = None
    scopes: str | None = None
    # API-token-only
    email: str | None = None
    api_token: str | None = None

    @classmethod
    def from_env(cls, server_url: str, cache_dir: Path, redirect_uri: str) -> "AuthConfig":
        return cls(
            mode=AuthMode.from_env(os.getenv("AUTH_MODE")),
            server_url=server_url,
            cache_dir=cache_dir,
            redirect_uri=redirect_uri,
            client_name=os.getenv("CLIENT_NAME", "Atlassian MCP POC (local)"),
            scopes=(os.getenv("SCOPES", "").strip() or None),
            email=(os.getenv("ATLASSIAN_EMAIL", "").strip() or None),
            api_token=(os.getenv("ATLASSIAN_API_TOKEN", "").strip() or None),
        )


# ---------------------------------------------------------------------------
# OAuth callback bridge
# ---------------------------------------------------------------------------
# The MCP SDK awaits `callback_handler()` while the user authorizes in a
# browser. The browser redirects to FastAPI's /callback route. These globals
# pass the code from that route back to the awaiting handler.

_callback_event = asyncio.Event()
_callback_data: dict[str, str | None] = {"code": None, "state": None}


def deliver_oauth_callback(code: str | None, state: str | None) -> None:
    """Called by the FastAPI /callback route. Wakes the OAuth flow."""
    _callback_data["code"] = code
    _callback_data["state"] = state
    _callback_event.set()


async def _redirect_handler(authorization_url: str) -> None:
    print(f"\n[OAuth] Open this URL to authorize:\n  {authorization_url}\n")
    try:
        webbrowser.open(authorization_url, new=1)
    except Exception:
        pass


async def _callback_handler() -> tuple[str, str | None]:
    await _callback_event.wait()
    _callback_event.clear()
    code = _callback_data["code"]
    state = _callback_data["state"]
    _callback_data["code"] = None
    _callback_data["state"] = None
    if not code:
        raise RuntimeError("OAuth callback resolved without an authorization code")
    return code, state


def _build_oauth(cfg: AuthConfig) -> OAuthClientProvider:
    if not cfg.redirect_uri or not cfg.client_name:
        raise RuntimeError("OAuth mode requires redirect_uri and client_name")
    metadata = OAuthClientMetadata(
        client_name=cfg.client_name,
        redirect_uris=[cfg.redirect_uri],  # type: ignore[arg-type]
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",  # public client + PKCE
        scope=cfg.scopes,
    )
    return OAuthClientProvider(
        server_url=cfg.server_url,
        client_metadata=metadata,
        storage=FileTokenStorage(cfg.cache_dir),
        redirect_handler=_redirect_handler,
        callback_handler=_callback_handler,
    )


def _build_api_token(cfg: AuthConfig) -> httpx.Auth:
    if not cfg.email or not cfg.api_token:
        raise RuntimeError(
            "AUTH_MODE=api_token requires ATLASSIAN_EMAIL and ATLASSIAN_API_TOKEN. "
            "Generate a token at https://id.atlassian.com/manage-profile/security/api-tokens"
        )
    # Atlassian Cloud uses HTTP Basic auth with the user's email + API token.
    # The MCP server (when API-token auth is enabled by the site admin) honors
    # the same scheme.
    return httpx.BasicAuth(cfg.email, cfg.api_token)


_BUILDERS = {
    AuthMode.OAUTH: _build_oauth,
    AuthMode.API_TOKEN: _build_api_token,
}


def build_auth(cfg: AuthConfig) -> httpx.Auth:
    """Return the `httpx.Auth` implementation for the configured mode."""
    return _BUILDERS[cfg.mode](cfg)
