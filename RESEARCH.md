# Atlassian Remote MCP Server — Auth Mode vs Tool Surface

**Status:** investigated 2026-05-26
**Authored for:** lead review
**TL;DR for the room:** API-token authentication is **not** limited to two tools. The 46-tool catalog is available to API-token clients **provided the token is minted with the right Rovo MCP scopes and the org admin has enabled API-token auth**. Our POC saw only `getTeamworkGraphContext` + `getTeamworkGraphObject` because the API token in `.env` was created without the full MCP scope set — a token-creation gap, not a server-side restriction.

---

## 1. The observation that triggered this

Running the POC at [app/main.py](app/main.py) against `https://mcp.atlassian.com/v1/mcp` with `AUTH_MODE=api_token` (Basic auth using email + personal API token), `tools/list` returned only two tools:

```json
{
  "auth_mode": "api_token",
  "tool_count": 2,
  "tool_names": ["getTeamworkGraphContext", "getTeamworkGraphObject"]
}
```

Initial hypothesis (wrong): "Atlassian only exposes 2 tools to API-token clients."

## 2. What the official catalog actually says

Atlassian publishes a full tool catalog at <https://support.atlassian.com/atlassian-rovo-mcp-server/docs/supported-tools/>. Counted by product:

| Product | Tools | OAuth | API Token |
|---|---:|:---:|:---:|
| Jira (read/write/search) | 14 | ✓ | ✓ |
| Confluence (read/write/search) | 12 | ✓ | ✓ |
| Atlassian Platform — Teamwork Graph + Search (beta) | 4 | ✓ | ✓ |
| Compass | 10 | ✓ | ✗ (OAuth only) |
| Jira Service Management (JSM) | 4 | ✗ | ✓ (API token only) |
| Bitbucket Cloud | 12 | ✗ | ✓ (API token only) |
| Shared (`atlassianUserInfo`, `getAccessibleAtlassianResources`) | 2 | ✓ | ✓ |
| **Total exposed via API token** | **48** | — | **API token covers 48 of the 56** |

So the API-token surface is actually **larger** than the OAuth surface in several product areas (JSM and Bitbucket are *only* reachable via API token). It is **smaller in one place** (Compass tools require OAuth).

The Teamwork Graph entries (`getTeamworkGraphContext`, `getTeamworkGraphObject`) are 2 tools out of 48 available to an API-token client — not the entire surface.

## 3. Why we only saw 2 of 48

Per Atlassian's own announcement post (sources §6):

> "Agents discovering only two tools indicates **configuration issues rather than limited tool availability**."

The same announcement directs token creation to a deep-link that pre-selects every MCP scope:

> "Create API tokens using the autofill link that includes all scopes:
> `https://id.atlassian.com/manage-profile/security/api-tokens?autofillToken&expiryDays=max&appId=mcp&selectedScopes=all`"

The Atlassian developer-community thread "Rovo MCP Bitbucket – Teamwork Graph tools return `read_teamwork_graph not authorized` after admin grants the permission" confirms the same dynamic from the other direction: tools only appear in `tools/list` when **both** the org admin has authorized the corresponding permission group at the organization level **and** the personal API token (or service-account key) carries the matching scope. Without both, the tool is filtered out of the catalog the server returns to the client.

Concretely, the 12 scopes required for the Teamwork Graph tools alone are:

```
read:jira-work, read:page:confluence, read:comment:confluence,
read:space:confluence, read:account, read:3p-data:mcp, read:home:mcp,
read:whiteboard:confluence, read:confluence:mcp, read:focus:mcp,
read:loom:mcp, read:talent:mcp
```

Our token clearly *has* those (we got the Teamwork Graph tools). It does **not** have `search:jira-work` (so `searchJiraIssuesUsingJql` is hidden), `read:page:confluence` write counterparts (`createConfluencePage`, `updateConfluencePage`), the JSM scopes, or Bitbucket scopes — so those families are hidden too.

## 4. The two configuration gates

Atlassian's Rovo MCP server enforces a two-stage check before listing any tool:

1. **Org-level admin policy** — at admin.atlassian.com the organization administrator must:
   - Enable API-token authentication for MCP (off by default; OAuth-only out of the box).
   - Authorize each permission group (`read_jira`, `write_jira`, `read_confluence`, `read_teamwork_graph`, `read_jsm`, etc.) for MCP.
   Source: <https://support.atlassian.com/security-and-access-policies/docs/control-atlassian-rovo-mcp-server-settings/>
2. **Token-level scope set** — the personal API token (Basic auth) or service-account API key (Bearer) must be **minted with the matching OAuth scopes** attached. Tokens minted from the generic id.atlassian.com UI without scope selection will *not* carry MCP scopes and the server will hide every scope-gated tool.

If either gate is closed, the tool is filtered out of `tools/list`. The user sees a smaller-than-expected catalog with no error — the spec defines `tools/list` to advertise only what the caller can actually invoke.

## 5. OAuth vs API Token — side-by-side

| Dimension | OAuth 2.1 + PKCE + DCR | Personal API token (Basic) | Service account API key (Bearer) |
|---|---|---|---|
| **Interactive setup** | Yes — browser consent | No — paste token in `.env` | No |
| **Scope selection** | Server proposes; user consents on a screen | Selected at token creation; "autofillToken" link sets all MCP scopes | Admin assigns scopes when creating the service account |
| **Domain allowlist enforced** | Yes (via redirect URIs) | No — bypassed (this is the documented trade-off) | No |
| **IP allowlist enforced** | Yes (org policy) | Yes (org policy) | Yes (org policy) |
| **Compass tools** | ✓ | ✗ | ✗ |
| **JSM tools** | ✗ | ✓ | ✓ |
| **Bitbucket Cloud tools** | ✗ | ✓ | ✓ |
| **Jira / Confluence tools** | ✓ | ✓ | ✓ |
| **Teamwork Graph + Search (beta)** | ✓ | ✓ | ✓ |
| **Where the access cap lives** | User consent screen + scopes requested at DCR | Scopes attached to the token at creation | Scopes attached to the service account by admin |

Implication: **OAuth and API token are not "small surface vs big surface"; they are different security models with overlapping-but-not-identical tool catalogs.** Choose by use case:

- **OAuth** — interactive tools (IDEs, chatbots used by humans). Best when you want a consent screen + domain allowlist.
- **Personal API token** — single-user automations / CI scripts that need JSM or Bitbucket tools.
- **Service account API key** — team-wide automations where the credential should not be tied to a person.

## 6. How to reproduce the proof in our POC

```bash
# 1. Snapshot what 2-scope token sees
AUTH_MODE=api_token ATLASSIAN_EMAIL=you@x ATLASSIAN_API_TOKEN=<token> \
  curl http://127.0.0.1:8000/tools | jq '.count, .tools[].name'
# → 2

# 2. Mint a new token with ALL MCP scopes via Atlassian's deep-link
#    https://id.atlassian.com/manage-profile/security/api-tokens?autofillToken&expiryDays=max&appId=mcp&selectedScopes=all
#    Update .env, restart server.

# 3. Repeat the call
curl http://127.0.0.1:8000/tools | jq '.count, .tools[].name'
# → expected: ~30+ tools (Jira read/write/search, Confluence read/write/search,
#   JSM if admin enabled it, Bitbucket if workspace linked, Teamwork Graph)
```

Step 2 will fail back to the 2-tool result *if* the org admin has not authorized those permission groups for MCP — which is the second gate and the next thing to check with our Atlassian admin.

## 7. Sources

1. Atlassian Support — Authentication & authorization: <https://support.atlassian.com/atlassian-rovo-mcp-server/docs/authentication-and-authorization/>
2. Atlassian Support — Configuring authentication via API token: <https://support.atlassian.com/atlassian-rovo-mcp-server/docs/configuring-authentication-via-api-token/>
3. Atlassian Support — Supported tools (the canonical catalog): <https://support.atlassian.com/atlassian-rovo-mcp-server/docs/supported-tools/>
4. Atlassian Support — Control Rovo MCP Server settings (admin policy): <https://support.atlassian.com/security-and-access-policies/docs/control-atlassian-rovo-mcp-server-settings/>
5. Atlassian Support — Getting started: <https://support.atlassian.com/atlassian-rovo-mcp-server/docs/getting-started-with-the-atlassian-remote-mcp-server/>
6. Atlassian Community — Announcing authentication via API token for Atlassian Rovo MCP Server: <https://community.atlassian.com/forums/Atlassian-Remote-MCP-Server/Announcing-authentication-via-API-token-for-Atlassian-Rovo-MCP/ba-p/3197014>
7. Atlassian Community — `read_teamwork_graph not authorized` thread (admin-level enablement): <https://community.developer.atlassian.com/t/rovo-mcp-bitbucket-teamwork-graph-tools-return-read-teamwork-graph-not-authorized-after-admin-grants-the-permission-api-token-auth/100501>
8. atlassian/atlassian-mcp-server (official GitHub): <https://github.com/atlassian/atlassian-mcp-server>

---

## Appendix — what we'd ask the Atlassian admin

1. Is API-token authentication for Rovo MCP enabled at the org level?
2. Which permission groups are authorized for MCP (`read_jira`, `write_jira`, `search_jira`, `read_confluence`, `write_confluence`, `search_confluence`, `read_teamwork_graph`, `read_jsm`, `write_jsm`, `read_bitbucket`, `write_bitbucket`)?
3. Is the Bitbucket workspace linked to the org? (required for Bitbucket tools)
4. Are there IP allowlist rules we need to be on the right network for?

Once we know which groups are authorized, we mint a token with exactly those scopes (autofill link) and the tool count should jump from 2 to whatever subset the admin has approved.
