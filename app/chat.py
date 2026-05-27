"""LangGraph ReAct agent bridged to the Atlassian Remote MCP server.

The agent gets the live MCP tool catalog (filtered by the same safety gate as
the HTTP `/tools/{name}` endpoint, so the LLM literally cannot call a
destructive tool when WRITE_ENABLED is false) and runs a chat turn driven
by an OpenAI chat model.

We open a fresh MCP session per chat turn — same pattern as the REST
endpoints — because OAuth/API-token state lives in the auth provider, and
keeping a session open across requests would complicate cancellation.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_mcp_adapters.tools import load_mcp_tools
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import create_react_agent
from mcp import ClientSession

from app.safety import is_destructive, is_write_enabled


_SYSTEM_PROMPT_TEMPLATE = """You are an assistant connected to the Atlassian Remote MCP server.
You can call the listed tools to answer questions about the user's Atlassian site
(Jira issues, Confluence pages, Bitbucket repos, the Teamwork Graph, etc.).

{cloud_id_hint}

Guidelines:
- When the user asks about specific Atlassian data, USE the tools — don't guess.
- For Teamwork Graph: first call `getTeamworkGraphContext` to find ARIs, then `getTeamworkGraphObject` on the ARIs you care about.
- Keep responses short and structured. When you used a tool, mention which one and the key arguments you passed.
- If a tool returns an error, surface the error text — don't paper over it.
"""


def _system_prompt(cloud_id: str | None) -> str:
    if cloud_id:
        hint = (
            f"The user's Atlassian site is **{cloud_id}** — use this verbatim as the "
            "`cloudId` argument for every tool call that requires one. Do NOT ask the "
            "user for the cloudId."
        )
    else:
        hint = (
            "If a tool requires a `cloudId` and the user hasn't provided one, ask them "
            "once for their Atlassian site hostname (e.g., 'company.atlassian.net') "
            "and reuse it for the rest of the conversation."
        )
    return _SYSTEM_PROMPT_TEMPLATE.format(cloud_id_hint=hint)


async def _resolve_cloud_id(session: ClientSession, tool_names: set[str]) -> str | None:
    """Pick the cloudId in priority order:
    1. ATLASSIAN_CLOUD_ID from env (explicit override)
    2. MCP server's `getAccessibleAtlassianResources` if the token has the scope
    3. None — the agent will ask the user.
    """
    env_val = os.getenv("ATLASSIAN_CLOUD_ID", "").strip()
    if env_val:
        return env_val
    if "getAccessibleAtlassianResources" not in tool_names:
        return None
    try:
        result = await session.call_tool("getAccessibleAtlassianResources", {})
    except Exception:
        return None
    for block in getattr(result, "content", None) or []:
        if getattr(block, "type", None) != "text":
            continue
        try:
            data = json.loads(block.text)
        except (ValueError, TypeError):
            continue
        if isinstance(data, list) and data:
            first = data[0]
            return first.get("id") or first.get("cloudId") or first.get("url")
    return None


def _load_openai_api_key() -> str:
    key = os.getenv("OPENAI_API_KEY")
    if key:
        return key
    raise RuntimeError("OPENAI_API_KEY not set.")


async def _build_agent(session: ClientSession):
    all_tools = await load_mcp_tools(session)
    tools = (
        all_tools
        if is_write_enabled()
        else [t for t in all_tools if not is_destructive(t.name)]
    )
    tool_names = {t.name for t in tools}
    cloud_id = await _resolve_cloud_id(session, tool_names)
    model = ChatOpenAI(
        model=os.getenv("OPENAI_MODEL", "gpt-4o"),
        api_key=_load_openai_api_key(),
        temperature=0,
    )
    agent = create_react_agent(model, tools, prompt=_system_prompt(cloud_id))
    return agent, [t.name for t in tools], cloud_id


def _history_to_messages(history: list[dict[str, str]] | None) -> list[BaseMessage]:
    out: list[BaseMessage] = []
    for h in history or []:
        role = h.get("role")
        content = h.get("content", "")
        if role == "user":
            out.append(HumanMessage(content=content))
        elif role == "assistant":
            out.append(AIMessage(content=content))
    return out


async def chat_turn(
    session: ClientSession,
    message: str,
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    agent, bound_tool_names, cloud_id = await _build_agent(session)
    prior = _history_to_messages(history)
    result = await agent.ainvoke({"messages": prior + [HumanMessage(content=message)]})
    final_messages: list[BaseMessage] = result["messages"]

    # Collect any tool calls the agent made during this turn (everything after the prior history).
    tool_calls: list[dict[str, Any]] = []
    for msg in final_messages[len(prior) + 1 :]:
        for tc in getattr(msg, "tool_calls", None) or []:
            tool_calls.append({"name": tc.get("name"), "args": tc.get("args")})

    reply = final_messages[-1].content if final_messages else ""
    if isinstance(reply, list):
        # OpenAI may return content as a list of parts; flatten to text.
        reply = "".join(
            part.get("text", "") for part in reply if isinstance(part, dict)
        )

    return {
        "reply": reply,
        "tool_calls": tool_calls,
        "bound_tool_count": len(bound_tool_names),
        "bound_tool_names": bound_tool_names,
        "cloud_id_used": cloud_id,
    }
