"""On-disk token storage for the Atlassian MCP OAuth flow.

The MCP Python SDK calls into a TokenStorage implementation to persist:
  - the OAuth tokens (access + refresh) so we don't re-auth every restart
  - the Dynamic Client Registration result (client_id / client_secret) so
    Atlassian doesn't re-register us as a new app on every restart.
"""

from __future__ import annotations

import json
from pathlib import Path

from mcp.client.auth import TokenStorage
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken


class FileTokenStorage(TokenStorage):
    def __init__(self, cache_dir: Path) -> None:
        self._cache_dir = cache_dir
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._tokens_path = self._cache_dir / "tokens.json"
        self._client_path = self._cache_dir / "client.json"

    async def get_tokens(self) -> OAuthToken | None:
        if not self._tokens_path.exists():
            return None
        return OAuthToken.model_validate(json.loads(self._tokens_path.read_text()))

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._tokens_path.write_text(tokens.model_dump_json(indent=2))

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        if not self._client_path.exists():
            return None
        return OAuthClientInformationFull.model_validate(
            json.loads(self._client_path.read_text())
        )

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._client_path.write_text(client_info.model_dump_json(indent=2))
