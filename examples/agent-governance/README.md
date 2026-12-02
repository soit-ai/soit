# Governing an agent that runs elsewhere

A repeatable demo of SOIT as the governance layer for agents it did not build:
Claude Code, Cursor, or any MCP client. The agent reaches a company system (a
stand-in ticket system) only through SOIT, with a SOIT API key, and SOIT
decides what it may do:

| What the agent tries | What SOIT does |
| --- | --- |
| List tools | Offers only the two its key allows; every other tool is unknown to it. |
| Search tickets | Runs at once, sending the ticket system's credential itself, and prices the call. |
| Open a ticket | Holds the call for approval in **Govern › Approvals**; once approved, it runs once. |
| Open a ticket a reviewer rejects | Never runs it, closes the run on the server, and tells the agent. |
| See the credential | Cannot: it stays a SOIT secret, absent from every answer and run record. |
| Afterwards | Every call is a run with audit entries, costs and a self-checking evidence bundle. |

Only traffic that goes through SOIT is governed: this shows what SOIT does to
the calls an agent makes through its MCP endpoint and gateway, not control
over everything the agent's machine can reach.

| File | What it is |
| --- | --- |
| [`governance_demo.py`](governance_demo.py) | `setup`, `check` and `teardown` over the SOIT HTTP API. Python 3.11+ and `httpx`; reuses [`../pilot`](../pilot/)'s helpers. |
| [`mock_tickets.py`](mock_tickets.py) | The stand-in ticket system: an MCP server with `search_tickets` and `create_ticket` that refuses any request without its credential. Standard library only. |

## Run it

1. Give the API process `EGRESS_PRIVATE_NETWORKS=["127.0.0.1/32"]`, so SOIT
   may reach a system on this machine (not needed for a real system on a
   public address), and keep the outbox dispatcher running (the lite profile
   runs it in its worker; a bare API needs `OUTBOX_DISPATCHER_ENABLED=true`),
   since closing a rejected call happens there.
2. Start the ticket system with a credential only it and SOIT will know:

   ```bash
   export DEMO_TICKETS_TOKEN=$(python -c 'import secrets; print(secrets.token_hex(16))')
   python mock_tickets.py --port 9320
   ```

3. In another shell, as a workspace owner or admin, with the same
   `DEMO_TICKETS_TOKEN`:

   ```bash
   export SOIT_ADMIN_EMAIL=owner@example.com SOIT_ADMIN_PASSWORD=...
   python governance_demo.py setup --soit-url http://localhost:9200
   python governance_demo.py check
   python governance_demo.py teardown
   ```

   `SOIT_ADMIN_TOKEN` (a session token, or an API key with the `admin` scope)
   can replace the email and password; `SOIT_WORKSPACE_ID` picks a workspace
   other than the default one.

`setup` stores the credential as a secret, installs the ticket system as a
plugin whose MCP server SOIT calls with that secret, gives `search_tickets` a
price and `create_ticket` a price and an approval gate, and creates the
agent's key, limited to those two tools, under a 5 USD daily budget. It writes
`demo-state.json`, which holds the agent's key: keep it private. `check` plays
the agent over `/mcp` and the reviewer over the API, prints each check and
writes `demo-report.md` and `demo-report.json`. `teardown` revokes the key and
removes everything else `setup` made.

## Show it live with Claude Code

After `setup`, point Claude Code at SOIT with the agent's key:

```bash
export SOIT_API_KEY=$(python -c "import json; print(json.load(open('demo-state.json'))['api_key']['secret'])")
claude mcp add --transport http soit http://localhost:9200/mcp \
  --header "Authorization: Bearer $SOIT_API_KEY"
```

Then ask it, for example, *"Search our tickets for VPN problems, and open a
ticket saying the VPN drops every hour."* The search answers at once; the new
ticket waits. Approve or reject it under **Govern › Approvals**, then show
**Observe › Runs** (each call is a run, with its cost), **Govern › Audit**, and
a run's **Evidence** download.

By default the call that needs approval comes back at once, telling the agent
to try again once it is approved. Set `MCP_APPROVAL_WAIT_SECONDS` on the API
(for example `120`) and the call waits for the decision instead: approve it
and Claude Code simply gets the new ticket, reject it and it is told at once.
Claude Code's own MCP tool timeout must be longer than the wait.

To govern the agent's model calls too, give `setup` the model refs its key may
use (`--model model:anthropic:claude-sonnet-5-5 --model ...`, the refs
`GET /v1/models` lists) and set the gateway variables in
[`../gateway/claude_code.md`](../gateway/claude_code.md). Its key's budget then
covers both the model calls and the tool calls.

## Point it at a real system

The demo's plugin is built by `_package` in `governance_demo.py`: one MCP
server, its tools and their policies. For a real system, an MCP server that
speaks streamable HTTP, change the endpoint, the tools and their `policy`
(`approval`, `pricing`), and the credential (`DEMO_TICKETS_TOKEN` becomes the
system's own token, still stored only as a SOIT secret). Approval and pricing
are the tool's own policy; [`docs/approvals.md`](../../docs/approvals.md)
covers approvers, deadlines and delegation.
