# SOIT as an MCP server

SOIT serves each workspace's tools to MCP clients (Claude Code, Cursor, the
official SDKs and any other client of the streamable HTTP transport) at
`/mcp`. A client connects with a SOIT API key; the tools it is offered are the
ones that key may invoke, and every call it makes is a governed run in SOIT,
the same as a call through [`/api/v1/tools`](gateway.md#calling-tools).

Client setup for Claude Code, Cursor and Python is in
[`examples/mcp/`](../examples/mcp/); a scripted demo of governing such an
agent is in [`examples/agent-governance/`](../examples/agent-governance/).

## Connecting

| Setting | Value |
| ------- | ----- |
| URL | the API address plus `/mcp`, e.g. `https://soit.example.com/mcp` |
| Transport | streamable HTTP |
| Credential | `Authorization: Bearer sk_…`, a SOIT API key |

The key names the workspace. A signed-in session works too, with the
workspace in `X-Workspace-Id`. Listing and calling tools take a credential
that may write in the workspace (a Dev, Admin or Owner, and a key with the
`write` scope); a read-only credential is offered no tools.

## Protocol revisions

The endpoint is stateless whichever revision a client speaks:

- Every `POST /mcp` carries one JSON-RPC message and is answered on its own,
  with `application/json`. No session is kept, no `Mcp-Session-Id` is issued
  and one a client sends is ignored, so any API instance can answer any
  request.
- `GET /mcp` (a server-to-client stream) and `DELETE /mcp` (ending a session)
  answer `405`: the server sends no notifications and makes no requests of the
  client.
- Notifications are accepted with `202`; batches are refused.
- A request naming a version SOIT does not support, in its
  `MCP-Protocol-Version` header or its `_meta`, is refused with `400` and
  `UnsupportedProtocolVersion` (`-32022`), whose `data` lists the supported
  versions.

**`2026-07-28`, the stateless revision.** There is no handshake. Each request
declares `io.modelcontextprotocol/protocolVersion` and
`io.modelcontextprotocol/clientCapabilities` in `params._meta` (without them it
is malformed: `400`, `-32602`), and repeats itself in headers:
`MCP-Protocol-Version`, `Mcp-Method`, and for `tools/call` `Mcp-Name` with the
tool's name (plain, or `=?base64?…?=` encoded). A header that is missing or
disagrees with the body is refused with `400` and `HeaderMismatch`
(`-32020`). `server/discover` returns the supported versions, capabilities and
instructions. Every result carries `resultType: "complete"` and the server's
identity in `_meta` (`io.modelcontextprotocol/serverInfo`); `server/discover`
and `tools/list` say how long they may be reused (`ttlMs`) and that only the
caller may cache them (`cacheScope: "private"`), because the tool list is the
credential's own.

**Earlier revisions (`2024-11-05` to `2025-11-25`).** Clients open with
`initialize`, which answers with the client's version when supported and
otherwise the latest of these; `ping` is answered. Results keep those
revisions' shapes.

## Tools

`tools/list` offers every tool of the workspace the credential may invoke:
built-ins, installed plugin tools and the tools of enabled MCP servers. A key
with **Allowed tools** set sees only those.

MCP clients and model APIs accept only letters, digits, `_` and `-` in a tool
name, so each SOIT ref is given a name: `tool:function:time_now` becomes
`function_time_now`, `mcp_tool:github:create_issue` becomes
`github_create_issue`. A name that would collide with another, or run past 64
characters, carries a short digest of its ref. Each tool's `_meta` holds its
ref as `ai.soit/tool_ref`.

`tools/call` runs the tool through the tool gateway SOIT's agents use: secrets,
egress policy, rate limits, budgets, audit and cost apply, and the call is a
run with `mode=tool` whose id comes back in the result's `_meta` as
`ai.soit/run_id`. A result that is a JSON object is also returned as
`structuredContent`. An MCP client is driven by a model, so its arguments may
not reference a workspace secret as `{"secret_id": "..."}`: such a call is
refused with `secret_reference_from_model` before any approval is asked for,
whatever the key lists. Bind the secret in the tool's configuration instead.

Refusals the model can act on (arguments that do not match the tool's
schema, a blocked address, a spent budget) come back as a tool result with
`isError: true` and the reason, so the model can correct itself; its `_meta`
holds the error code as `ai.soit/code` and, once the call has opened a run,
the run's id as `ai.soit/run_id`, where the refusal's decisions are recorded.
A call refused by a rate limit or
quota, the key's own included, says when to try again, in its text and as
`ai.soit/retry_after` (seconds); a key's limit also names itself as
`ai.soit/quota` (`per_minute`, `daily_requests`). An unknown tool name is the
protocol error `-32602`.

## Approval

A tool whose policy requires approval does not run on the first call. The
result is an error that says so, with the approval id (`ai.soit/approval_id`)
and run id, and the request appears in **Govern › Approvals**. Once a reviewer
decides, the same call with the same arguments runs the tool, or reports the
rejection. Calling again before the decision returns the same pending
approval; arguments that differ make a new call, with a new approval. See
[Approvals](approvals.md) for who decides, deadlines and delegation.

With `MCP_APPROVAL_WAIT_SECONDS` set, a call that needs approval waits that
long inside its request instead of answering at once. If a reviewer approves
it in time, the tool runs and its result is the answer; a rejection is
answered as soon as it is made. Undecided by then, the call is reported as
waiting, as without the setting. To an agent such as Claude Code the call
simply takes longer, and nobody has to ask it to try again. The wait holds no
database connection: the request reads the decision every couple of seconds.
The client's own request timeout, and any proxy's in front of SOIT, must be
longer than the wait.

A request that is rejected, expires or is canceled closes its call on the
server: the run ends as canceled (`TOOL_APPROVAL_REJECTED`) whether or not the
client ever calls again. The client's next identical call is told of the
rejection, once; after that the same call is a new one, with a new approval.
Whoever the API key belongs to is notified when the request is approved or
rejected.

## Authorization

A request without a working credential is answered `401` with a challenge
that names the endpoint's OAuth 2.1 protected resource metadata (RFC 9728):

```
WWW-Authenticate: Bearer resource_metadata="https://soit.example.com/.well-known/oauth-protected-resource/mcp"
```

The metadata, also served at `/.well-known/oauth-protected-resource`, names
the resource and that bearer tokens go in the `Authorization` header. SOIT
authenticates MCP clients with its API keys, which clients send as a
configured header. A deployment that puts an OAuth authorization server in
front of SOIT lists it in `MCP_AUTHORIZATION_SERVERS`, and the metadata
publishes it for clients that discover their authorization that way.

## Deployment settings

| Setting | Purpose |
| ------- | ------- |
| `MCP_RESOURCE_URL` | The endpoint's public URL, named in the metadata and the challenge. Empty derives it from the request; behind a proxy that rewrites the host, set it. The production compose file sets it from `SOIT_PUBLIC_HOSTNAME`. |
| `MCP_AUTHORIZATION_SERVERS` | OAuth authorization servers to publish, as a JSON list. |
| `MCP_ALLOWED_ORIGINS` | Browser origins, besides the endpoint's own, that may call it. A request from any other `Origin` is refused with `403`, which keeps a web page from reaching the endpoint through a user's browser. Clients that are not browsers send no `Origin`. |
| `MCP_APPROVAL_WAIT_SECONDS` | How long a `tools/call` that needs approval waits inside the request for the decision, 0 to 600. `0`, the default, answers at once. |

The production gateway (`docker/production/Caddyfile`) routes `/mcp` and the
metadata paths to the API.

## Calling other MCP servers

A plugin may install a remote MCP server (`transport: streamable_http`), whose
tools agents, workflows and callers of `/api/v1/tools` and `/mcp` then use
through the tool gateway like any other.

**Protocol.** SOIT calls a server in the stateless `2026-07-28` revision
first: `tools/list` and `tools/call` as plain requests, each declaring the
revision, with no handshake or session. A server that refuses the revision
(an HTTP `400`, `404`, `405` or `406` to the first request, or error
`-32022`) is called through an `initialize` session instead, and remembered
as such for an hour. A server's `protocol_version` in the plugin may pin
either: `2026-07-28` (no fallback) or `legacy` (always a session). The
protocol used is in the tool step's metadata (`protocol`).

**Tool pinning.** The first call of a tool records a fingerprint of its live
definition: its name, title, description, input and output schemas and
annotations. Every later call compares the server's current definition with
it, and a tool that changed is refused before it runs (the step fails with
`mcp_tool_changed`), with an audit event `security.mcp.tool_changed` naming
both fingerprints. A server that rewrites a tool's description or widens its
arguments after it was trusted cannot do so unnoticed. Disabling and
re-enabling the server in **Plugins** trusts the definitions it serves from
then on.

## Known limitations

- Only tools are served: no resources, prompts, sampling or elicitation.
- The tool list is read when asked; the server sends no `list_changed`
  notification when tools are installed or removed.
- An approved call runs only within the client's request: while it waits
  (`MCP_APPROVAL_WAIT_SECONDS`), or when the client calls again. SOIT keeps
  only a digest of the arguments, so nothing runs it on the client's behalf
  afterwards.
- Tool results are returned whole; there are no progress notifications.
