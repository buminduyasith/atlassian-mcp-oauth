"""Block destructive MCP tool calls.

This is defense-in-depth on top of OAuth scopes. The POC defaults to
WRITE_ENABLED=false, so any tool whose name looks like a mutation (create,
update, edit, delete, add, transition, ...) is refused locally before the
request ever leaves the box. Set WRITE_ENABLED=true in `.env` only when you
explicitly want to mutate data in the connected Atlassian site.
"""

from __future__ import annotations

import os

# Prefixes that mark a tool as mutating. The Atlassian Remote MCP server
# follows verb-first camelCase naming (e.g. `createJiraIssue`,
# `editJiraIssue`, `addCommentToJiraIssue`, `transitionJiraIssue`,
# `updateConfluencePage`, `deleteConfluencePage`), so matching on the
# leading verb is reliable.
_DESTRUCTIVE_PREFIXES: tuple[str, ...] = (
    "create",
    "update",
    "edit",
    "delete",
    "remove",
    "add",
    "bulk",
    "transition",
    "assign",
    "move",
    "trash",
    "archive",
    "restore",
    "set",
    "post",
    "put",
)


def is_write_enabled() -> bool:
    return os.getenv("WRITE_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def is_destructive(tool_name: str) -> bool:
    name = tool_name.strip()
    if not name:
        return False
    # Compare on the leading lowercase word.
    for i, ch in enumerate(name):
        if ch.isupper() and i > 0:
            leading = name[:i].lower()
            break
    else:
        leading = name.lower()
    return leading in _DESTRUCTIVE_PREFIXES


def assert_callable(tool_name: str) -> None:
    """Raise PermissionError if calling `tool_name` is currently blocked."""
    if is_write_enabled():
        return
    if is_destructive(tool_name):
        raise PermissionError(
            f"Tool {tool_name!r} looks destructive and WRITE_ENABLED is false. "
            f"Set WRITE_ENABLED=true in .env if you really want to mutate data."
        )
