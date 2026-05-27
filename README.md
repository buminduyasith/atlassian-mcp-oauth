# Atlassian MCP POC

A tiny FastAPI app that connects to the **Atlassian Remote MCP server** (`https://mcp.atlassian.com/v1/mcp`) using the official MCP Python SDK, completes the OAuth 2.1 + Dynamic Client Registration flow, and exposes a few HTTP endpoints to inspect what your Atlassian account looks like through MCP.

> 📑 **For leads / decision-makers:** see [RESEARCH.md](RESEARCH.md) — sourced explanation of why an API-token client sees only 2 tools when the catalog has 46+, and what each auth mode actually unlocks.

## ⚠️ Safety — read this first

This POC is designed to be safe to point at a **real company Atlassian site**:

1. **`WRITE_ENABLED=false` by default.** Any tool whose name starts with a destructive verb (`create`, `update`, `edit`, `delete`, `add`, `transition`, `bulk`, etc.) is refused with HTTP 403 before the request leaves the box. You have to explicitly set `WRITE_ENABLED=true` in `.env` to mutate anything.
2. **OAuth scopes default to read-only.** The shipped `SCOPES` value asks Atlassian for `read:jira-work`, `read:confluence-content.summary`, `read:me`, etc. Even if you trip the local gate, Atlassian itself will reject any write attempt unless you broaden the scopes.
3. **`GET /tools` annotates each tool** with `"destructive": true|false` and `"blocked": true|false` so you can see at a glance what's safe to call.

The classification is in [app/safety.py](app/safety.py) — auditable and tweakable.

## Why this exists

We want a clean, first-principles answer to: *"Can a custom Python client talk to Atlassian's official remote MCP server using a real Atlassian account, and what does it actually return?"* — without any framework magic getting in the way.

## What it does

- Supports **two authentication strategies**, picked at startup from the `AUTH_MODE` env var:
  - `oauth` — Registers this app with Atlassian on first run via **DCR (RFC 7591)**, runs the **PKCE-protected authorization code flow** in your browser, and persists tokens under `.token_cache/`.
  - `api_token` — Headless: uses your Atlassian account email + an API token from <https://id.atlassian.com/manage-profile/security/api-tokens>. The site admin must enable API-token auth for the Rovo MCP server first.
- Opens an **MCP session over Streamable HTTP** (the recommended transport; the legacy `/sse` endpoint is being removed after 30 June 2026).
- Lets you list tools, call any tool, and convenience-call `getAccessibleAtlassianResources` to see which Atlassian sites the signed-in account can reach.

## Prereqs

- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/) installed (`brew install uv` or `curl -LsSf https://astral.sh/uv/install.sh | sh`)
- An Atlassian Cloud account where you can authorize a new app

## Setup

```bash
cd atlassian-mcp-poc
cp .env.example .env          # edit AUTH_MODE and (for api_token) ATLASSIAN_EMAIL/ATLASSIAN_API_TOKEN
uv sync                       # creates .venv and installs deps
```

### Choosing an auth mode

Edit `.env`:

```
AUTH_MODE=oauth        # default; interactive, no admin setup required
# or
AUTH_MODE=api_token
ATLASSIAN_EMAIL=you@example.com
ATLASSIAN_API_TOKEN=...
```

## Run

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Then open <http://127.0.0.1:8000/> in a browser.

## First-time flow

**OAuth mode:**
1. Open <http://127.0.0.1:8000/connect>. The request blocks while the SDK does DCR + opens an Atlassian authorization page in a new browser tab.
2. Sign in to Atlassian, pick the site, approve the requested scopes.
3. Atlassian redirects to `http://127.0.0.1:8000/callback?code=…`. The `/connect` request completes with `{"status": "connected", ...}`.
4. Hit <http://127.0.0.1:8000/tools> to see what's exposed, and <http://127.0.0.1:8000/accessible-resources> to see which Cloud sites the token is good for.

After the first successful auth, tokens live in `.token_cache/tokens.json`. Subsequent requests reuse them silently.

**API-token mode:**
1. Generate a token at <https://id.atlassian.com/manage-profile/security/api-tokens>.
2. Put your email and the token in `.env`.
3. Hit <http://127.0.0.1:8000/connect> — no browser dance, just an HTTP Basic auth header on the wire.
4. If the request fails with a 401, your site admin has not enabled API-token authentication for the Rovo MCP server.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/` | Status page with links |
| GET | `/connect` | Force a fresh MCP `initialize` (triggers OAuth if no cached tokens) |
| GET | `/callback` | OAuth redirect target — do not call manually |
| GET | `/tools` | `tools/list` — every tool the server exposes for this account |
| GET | `/accessible-resources` | Calls `getAccessibleAtlassianResources` |
| POST | `/tools/{name}` | Call any tool. JSON body is the `arguments` object. |
| GET/POST | `/reset` | Delete cached tokens and DCR client registration |

### Example: search Jira issues

```bash
curl -X POST http://127.0.0.1:8000/tools/searchJiraIssuesUsingJql \
  -H "content-type: application/json" \
  -d '{
    "cloudId": "<your cloud id from /accessible-resources>",
    "jql": "assignee = currentUser() ORDER BY updated DESC",
    "fields": ["summary", "status"]
  }'
```

## Notes

- `token_endpoint_auth_method` is `"none"` because we're a **public client** relying on PKCE — that is what the MCP spec requires for desktop/CLI clients.
- The redirect URI is hardcoded to `http://127.0.0.1:8000/callback`. If you change `HOST`/`PORT` in `.env`, restart and re-authorize.
- The Atlassian Rovo MCP server enforces site-level admin policy: an admin can disable MCP for a site, restrict which tools are exposed, or require an additional API-token gate. If you see permission errors, that's almost always the cause.
- To wipe state (forget the DCR registration and tokens) and start over: `curl -X POST http://127.0.0.1:8000/reset` then re-`/connect`.

## Layout

```
atlassian-mcp-poc/
├── app/
│   ├── __init__.py
│   ├── main.py             # FastAPI app — auth-agnostic
│   ├── auth.py             # AuthMode enum + factory for oauth | api_token
│   ├── safety.py           # destructive-tool gate (WRITE_ENABLED)
│   └── token_storage.py    # on-disk TokenStorage for the OAuth path
├── pyproject.toml          # uv-managed dependencies
├── .env.example
└── README.md
```
