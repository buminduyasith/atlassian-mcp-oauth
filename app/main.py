"""FastAPI POC that talks to the Atlassian Remote MCP server.

Auth mode is picked at startup from the `AUTH_MODE` env var (see `app.auth`):
  - oauth     — interactive OAuth 2.1 + PKCE + Dynamic Client Registration
  - api_token — Atlassian email + API token (headless)

Run:
  uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

Then visit http://127.0.0.1:8000/ in a browser.
"""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from app.auth import AuthConfig, AuthMode, build_auth, deliver_oauth_callback
from app.chat import chat_turn
from app.safety import assert_callable, is_destructive, is_write_enabled

load_dotenv()

MCP_URL = os.getenv("ATLASSIAN_MCP_URL", "https://mcp.atlassian.com/v1/mcp")
HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8000"))
REDIRECT_URI = f"http://{HOST}:{PORT}/callback"
CACHE_DIR = Path(__file__).resolve().parent.parent / ".token_cache"

AUTH_CONFIG = AuthConfig.from_env(server_url=MCP_URL, cache_dir=CACHE_DIR, redirect_uri=REDIRECT_URI)


@asynccontextmanager
async def _mcp_session():
    """Open a fresh MCP session using whichever auth mode is configured."""
    auth = build_auth(AUTH_CONFIG)
    async with streamablehttp_client(url=MCP_URL, auth=auth) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[startup] MCP endpoint = {MCP_URL}")
    print(f"[startup] auth mode    = {AUTH_CONFIG.mode.value}")
    if AUTH_CONFIG.mode is AuthMode.OAUTH:
        print(f"[startup] redirect_uri = {REDIRECT_URI}")
        print(f"[startup] token cache  = {CACHE_DIR}")
    else:
        masked = (AUTH_CONFIG.api_token or "")[:4] + "…" if AUTH_CONFIG.api_token else "<missing>"
        print(f"[startup] email        = {AUTH_CONFIG.email or '<missing>'}")
        print(f"[startup] api_token    = {masked}")
    yield


app = FastAPI(title="Atlassian MCP POC", lifespan=lifespan)


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    mode = AUTH_CONFIG.mode.value
    extra = ""
    if AUTH_CONFIG.mode is AuthMode.OAUTH:
        tokens_present = (CACHE_DIR / "tokens.json").exists()
        client_present = (CACHE_DIR / "client.json").exists()
        extra = (
            f"<p><b>DCR client registered:</b> {client_present}</p>"
            f"<p><b>OAuth tokens cached:</b> {tokens_present}</p>"
            "<li><a href=\"/reset\">/reset</a> — wipe cached tokens / client registration</li>"
        )
    else:
        extra = (
            f"<p><b>Email:</b> {AUTH_CONFIG.email or '<i>missing</i>'}</p>"
            f"<p><b>API token:</b> {'set' if AUTH_CONFIG.api_token else '<i>missing</i>'}</p>"
        )
    write_badge = (
        "<span style='color:#a40000'><b>WRITE_ENABLED=true — destructive tools can be called</b></span>"
        if is_write_enabled()
        else "<span style='color:#1a7f37'><b>read-only (destructive tools blocked locally)</b></span>"
    )
    return f"""
    <html><body style="font-family: system-ui; max-width: 720px; margin: 2rem auto;">
      <h1>Atlassian MCP POC</h1>
      <p><b>Endpoint:</b> <code>{MCP_URL}</code></p>
      <p><b>Auth mode:</b> <code>{mode}</code></p>
      <p><b>Safety:</b> {write_badge}</p>
      {extra}
      <h3>Try it</h3>
      <ul>
        <li><a href="/chat-ui">/chat-ui</a> — chat with an OpenAI-driven LangGraph agent that has the MCP tools</li>
        <li><a href="/connect">/connect</a> — initialize MCP session</li>
        <li><a href="/tools">/tools</a> — list tools the server exposes</li>
        <li><a href="/accessible-resources">/accessible-resources</a> — which Atlassian sites can we reach</li>
      </ul>
      <p>To call a tool: <code>POST /tools/{{name}}</code> with a JSON body of arguments.</p>
    </body></html>
    """


@app.get("/connect")
async def connect() -> dict[str, Any]:
    async with _mcp_session() as session:
        result = await session.list_tools()
        return {
            "status": "connected",
            "auth_mode": AUTH_CONFIG.mode.value,
            "server": MCP_URL,
            "tool_count": len(result.tools),
            "tool_names": [t.name for t in result.tools],
        }


@app.get("/callback", response_class=HTMLResponse)
async def callback(request: Request) -> str:
    if AUTH_CONFIG.mode is not AuthMode.OAUTH:
        return "<h1>/callback is only used in OAuth mode.</h1>"
    code = request.query_params.get("code")
    state = request.query_params.get("state")
    error = request.query_params.get("error")
    if error:
        return f"<h1>OAuth error</h1><pre>{error}: {request.query_params.get('error_description', '')}</pre>"
    if not code:
        return "<h1>Missing authorization code</h1>"
    deliver_oauth_callback(code, state)
    return "<h1>Authorized — you can close this tab.</h1>"


@app.get("/tools")
async def list_tools() -> dict[str, Any]:
    async with _mcp_session() as session:
        result = await session.list_tools()
        return {
            "count": len(result.tools),
            "write_enabled": is_write_enabled(),
            "tools": [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.inputSchema,
                    "destructive": is_destructive(t.name),
                    "blocked": is_destructive(t.name) and not is_write_enabled(),
                }
                for t in result.tools
            ],
        }


@app.get("/accessible-resources")
async def accessible_resources() -> Any:
    async with _mcp_session() as session:
        result = await session.call_tool("getAccessibleAtlassianResources", {})
        return _serialize_tool_result(result)


@app.post("/tools/{name}")
async def call_tool(name: str, arguments: dict[str, Any] | None = None) -> Any:
    try:
        assert_callable(name)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    async with _mcp_session() as session:
        try:
            result = await session.call_tool(name, arguments or {})
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _serialize_tool_result(result)


@app.post("/chat")
async def chat(body: dict[str, Any]) -> dict[str, Any]:
    message = (body or {}).get("message")
    if not message:
        raise HTTPException(status_code=400, detail="missing 'message'")
    history = (body or {}).get("history") or []
    async with _mcp_session() as session:
        try:
            return await chat_turn(session, message, history)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc


@app.get("/chat-ui", response_class=HTMLResponse)
async def chat_ui() -> str:
    return """
<!doctype html>
<html><head><meta charset="utf-8"><title>Atlassian MCP chat</title>
<style>
  body { font-family: system-ui; max-width: 820px; margin: 1rem auto; padding: 0 1rem; }
  #log { border: 1px solid #ccc; border-radius: 6px; padding: .75rem; height: 60vh; overflow-y: auto; background: #fafafa; }
  .msg { padding: .5rem .75rem; border-radius: 8px; margin: .35rem 0; max-width: 88%; }
  .user { background: #d6e9ff; margin-left: auto; }
  .assistant { background: #f0f0f0; }
  .meta { color: #777; font-size: .75rem; margin-top: .25rem; }
  form { display: flex; gap: .5rem; margin-top: .75rem; }
  textarea { flex: 1; padding: .5rem; border: 1px solid #ccc; border-radius: 6px; font: inherit; resize: vertical; min-height: 3em; }
  button { padding: .5rem 1rem; }
  pre { white-space: pre-wrap; word-break: break-word; margin: 0; font: inherit; }
</style></head>
<body>
  <h1>Atlassian MCP — chat</h1>
  <p><a href="/">← back</a> · backed by OpenAI + LangGraph + Atlassian Remote MCP. WRITE-blocked tools are hidden from the agent.</p>
  <div id="log"></div>
  <form id="f">
    <textarea id="m" placeholder="e.g. List my accessible Atlassian sites" autofocus></textarea>
    <button>Send</button>
  </form>
<script>
const log = document.getElementById('log');
const form = document.getElementById('f');
const inp = document.getElementById('m');
const history = [];
function add(role, text, meta) {
  const d = document.createElement('div');
  d.className = 'msg ' + role;
  const pre = document.createElement('pre');
  pre.textContent = text;
  d.appendChild(pre);
  if (meta) { const m = document.createElement('div'); m.className = 'meta'; m.textContent = meta; d.appendChild(m); }
  log.appendChild(d);
  log.scrollTop = log.scrollHeight;
}
form.addEventListener('submit', async (e) => {
  e.preventDefault();
  const message = inp.value.trim();
  if (!message) return;
  add('user', message);
  inp.value = '';
  add('assistant', '…thinking', 'calling MCP');
  const thinkingNode = log.lastChild;
  try {
    const res = await fetch('/chat', {
      method: 'POST',
      headers: {'content-type': 'application/json'},
      body: JSON.stringify({message, history}),
    });
    const data = await res.json();
    thinkingNode.remove();
    if (!res.ok) {
      add('assistant', 'ERROR: ' + (data.detail || res.statusText));
      return;
    }
    const toolMeta = (data.tool_calls || []).map(t => t.name).join(', ');
    add('assistant', data.reply || '(no reply)', toolMeta ? ('tools: ' + toolMeta) : null);
    history.push({role: 'user', content: message});
    history.push({role: 'assistant', content: data.reply || ''});
  } catch (err) {
    thinkingNode.remove();
    add('assistant', 'ERROR: ' + err.message);
  }
});
</script>
</body></html>
"""


@app.api_route("/reset", methods=["GET", "POST"])
async def reset() -> dict[str, Any]:
    if AUTH_CONFIG.mode is not AuthMode.OAUTH:
        return {"removed": [], "note": "Nothing to reset in api_token mode."}
    removed = []
    for name in ("tokens.json", "client.json"):
        path = CACHE_DIR / name
        if path.exists():
            path.unlink()
            removed.append(name)
    return {"removed": removed}


def _serialize_tool_result(result: Any) -> JSONResponse:
    payload: dict[str, Any] = {"isError": getattr(result, "isError", False), "content": []}
    for block in getattr(result, "content", []) or []:
        block_type = getattr(block, "type", "unknown")
        if block_type == "text":
            text = getattr(block, "text", "")
            try:
                payload["content"].append({"type": "text", "json": json.loads(text)})
            except (ValueError, TypeError):
                payload["content"].append({"type": "text", "text": text})
        else:
            payload["content"].append({"type": block_type, "raw": str(block)})
    structured = getattr(result, "structuredContent", None)
    if structured is not None:
        payload["structuredContent"] = structured
    return JSONResponse(payload)
