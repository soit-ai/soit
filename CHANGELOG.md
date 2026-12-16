# Changelog

All notable changes to SOIT Community are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Release notes with database compatibility ranges, upgrade guidance, and release
evidence requirements live under [`docs/releases/`](./docs/releases/). Entries
here are a user-facing summary; per-release notes remain the authoritative
record for operators.

## [Unreleased]

### Added

- A refused tool call names the run it opened: as `run_id` in the error body
  of `/api/v1/tools`, and as `ai.soit/run_id` in the `_meta` of an MCP
  refusal, so the caller can find the decisions that refused it.
- **Govern › Gateway** shows who calls the workspace from outside: every API
  key or signed-in user, per entry (OpenAI, Anthropic, MCP, tools API), with
  calls, failures, refusals, pending approvals, sessions, spend and last
  call over the last day, week or month. Each caller opens its own runs,
  which **Observe › Runs** now also filters by entry. The page lists the
  connection addresses, now including the Anthropic base URL, and links to
  the keys, virtual models, budgets, policies and gateway spend that govern
  these calls.
- Runs an outside caller opens record the interface it came through as
  `entry`: `openai`, `anthropic`, `mcp` or `tools_api`. `GET /api/v1/runs`
  filters by it, and `GET /api/v1/runs/gateway/callers` counts a window's
  outside traffic per entry and caller (key, or user without one): runs,
  failures, policy refusals, waiting approvals, sessions, end users and
  spend. Earlier runs keep no entry. The ledger contract is now `1.3`, which
  adds `entry` to run records.
- Budgets can limit caller sessions (`scope_kind: session`): with a
  `scope_id` one session, without one each session on its own, counting the
  runs that carry its `X-SOIT-Session-Id`. Holds and threshold alerts are
  kept per session, so one runaway task is stopped while the caller's other
  sessions go on. **Govern › Budgets** offers the new scope.
- `GET /api/v1/security/policies/effective` lists every rule a workspace's
  gateways decide under in one document: deployment egress and content
  safety settings, the tenant and workspace policy bundles, the workspace's
  PII actions and unpriced-call policy, ToolSpec policies, active API keys'
  allowed tools and models, and active budgets. Each rule is named by the
  policy its decisions record and carries the reference they cite, and the
  document has a digest that changes whenever any rule does.
- Each tenant's audit ledger is a hash chain. A sealer gives every new audit
  row the next position in its tenant's chain and a SHA-256 over the
  previous position's hash and the row's ledger record, and
  `GET /api/v1/security/audit-chain` recomputes the chain for tenant admins,
  reporting the tip and the first row changed or removed after sealing.
  The sealer runs wherever the outbox dispatcher does
  (`AUDIT_CHAIN_SEAL_INTERVAL_SECONDS`, default 60).
- Run evidence bundles are signed. `manifest.sig` is the deployment's
  Ed25519 signature of `manifest.json` and `signing.json` names the key,
  which `GET /api/v1/runs/evidence/signing-key` publishes, so a reviewer
  can verify with OpenSSL that a bundle came from the deployment unaltered.
  The key is `EVIDENCE_SIGNING_KEY`, or derived from `SECRET_KEY` when unset.
  Bundles are now version `1.1`.
- Policy decisions are records of their own. When a gateway applies egress
  policy, a key's tool or model list, the secret-reference rule, content
  safety, a budget, the unpriced-call policy or an MCP tool pin, it records
  a `policy.decision` audit event on the run and step it decided for: the
  policy, the decision, its subject, a reason code and the rule. Run detail
  lists them as `policy_decisions`, evidence bundles carry
  `policy_decisions.jsonl`, and the governance matrix gains a
  `policy_decisions` row and reads its egress row from them. The format is
  `policy_decision_spec`.
- Remote MCP servers are called in the stateless `2026-07-28` revision when
  they speak it, with no handshake or session per call, and through an
  `initialize` session otherwise; `protocol_version` in the plugin pins
  either.
- Gateway callers can be held to the functions they may offer a model. An
  API key's allowed tools may name client functions as `function:<name>`;
  a key that names any may declare only those in `tools`, and a request
  offering another is refused with `403` before a run opens. Keys whose list
  holds only tool refs are unaffected.
- Calls group into the caller's sessions and are attributed to the end users
  they serve. `X-SOIT-Session-Id` on gateway, MCP and API calls is recorded
  on every run they open as `session_id`, so one external agent's model and
  tool calls list together (`GET /api/v1/runs?session_id=`).
  `X-SOIT-End-User`, OpenAI's `user` and Anthropic's `metadata.user_id` are
  recorded as `end_user_id`, also a filter. Both appear in run traces and in
  the ledger contract, now 1.2. Migration `20261209130000` adds the columns.
- `examples/agent-governance`, a scripted demo of governing an agent that
  runs elsewhere, such as Claude Code: a stand-in ticket system served over
  MCP, a key limited to its two tools, a credential only SOIT holds, a priced
  read, a write gated by approval and closed on rejection, and the audit
  trail and evidence bundle afterwards. `setup`, `check` and `teardown` run
  over the HTTP API and write a report.
- `MCP_APPROVAL_WAIT_SECONDS` lets an MCP `tools/call` that needs approval
  wait inside its request for the decision, up to 600 seconds. Approved in
  time, the tool runs and its result is the answer; a rejection is answered
  as soon as it is made; undecided, the call is reported as waiting, as
  before. To an agent such as Claude Code the call just takes longer. The
  default, `0`, answers at once.
- A request that is approved or rejected notifies whoever opened it, with the
  reviewer's note, unless they decided it themselves. For a direct or MCP
  tool call that is the member its API key belongs to. Closing approval
  events carry `resolved_by`.
- The console opens the link an invitation mail carries
  (`/accept-invitation`), which used to land on a missing page. Signed in, it
  accepts on a click and switches to the invited workspace, which may be in
  another organization; signed out, it offers sign-in, which comes back to
  it, or sign-up, which carries the invitation so the new account opens in
  that workspace. Sign-up names an organization only when it founds one, and
  says so when the deployment admits new accounts by invitation only. The
  workspace switcher shows each workspace's organization when they span more
  than one.
- The lite profile runs in production against a Vault you operate.
  `ENVIRONMENT=production` now accepts pgvector (`VECTOR_BACKEND=pgvector`),
  and tracing, a model provider key in the environment and plugin signing
  keys are optional; the API logs a warning at startup for each of those
  choices. Secrets sealed in PostgreSQL (`SECRETS_BACKEND=sealed`) stay
  refused in production, by the settings and by the container: a database
  dump and `SECRET_KEY` together would open every one. `docker/init.sh
  --domain` (`init.ps1 -Domain`) therefore requires `--vault-url`
  (`-VaultUrl`), writes `SECRETS_BACKEND=vault`, and takes the token from
  `VAULT_TOKEN` in its environment, never from the command line.
  Production also takes its only accepted value for inline execution, the
  durable worker and plugin signature and digest checks when they are left
  unset, so they no longer have to be spelled out. Explicitly unsafe values
  and the lite profile's default `SECRET_KEY` are still refused.
- `docker/init.sh` (and `docker/init.ps1`) writes `docker/.env` for the lite
  profile with a random `SECRET_KEY`, database password and admin password;
  `--domain` also sets `ENVIRONMENT=production` and serves HTTPS on that name
  with a certificate Caddy obtains. It never overwrites `docker/.env` and
  refuses to run over an existing lite database.
- `docker/docker-compose.lite.build.yml`, an overlay that builds the lite
  profile from the checkout.

- Two metrics for what SOIT adds to a model call:
  `soit_llm_pre_provider_seconds` (by `operation`) is the time a call spends
  in admission, routing, credentials and pricing before its provider request,
  and `soit_gateway_first_chunk_seconds` is the time from a streamed
  `/v1/chat/completions` request to the provider's first chunk.

### Changed

- **Breaking:** a call to a model or tool with no price configured is now
  refused by default while a hard-stop budget applies to it
  (`unpriced_call_policy` defaults to `refuse_when_budgeted`), since such a
  call counts against no budget and would otherwise pass a hard stop
  unseen. Workspaces with no hard-stop budget are unaffected. `allow` is
  now stored as an explicit choice; workspaces that relied on the old
  default and want it back set **Calls with no price** to `allow`, or give
  their local models an explicit zero price.
- A Community deployment is one organization (`SINGLE_ORGANIZATION=true`,
  the default). The first account founds it; every later sign-up joins it as
  a member with a personal workspace of its own, where each used to found a
  tenant of its own that nobody else could be added to without mail. Members
  of one organization can be added to each other's workspaces by user id.
  `POST /api/v1/tenants` is refused while the setting is on, and the
  bootstrap admin joins an existing organization as an owner. Tenants that
  earlier sign-ups founded stay as they are; new sign-ups join the oldest.
  With public registration on, anyone who can reach the sign-up page becomes
  a member and can read knowledge shared organization-wide, so set
  `ALLOW_PUBLIC_REGISTRATION=false` on a deployment others can reach.
  `SINGLE_ORGANIZATION=false` restores one organization per sign-up.
- Signing up with an invitation (`invitation_token` in `POST /api/v1/register`)
  joins the inviting organization as a member and the invited workspace at
  the offered role, even with `ALLOW_PUBLIC_REGISTRATION=false`. The
  invitation must be addressed to the new account's email.
  `GET /api/v1/auth/capabilities` also reports `public_registration` and
  `sign_up_founds_organization`. An invitation that is spent, revoked or
  expired is refused with 400 rather than 401, which told the console that
  the caller's own session had ended and signed them out.
- Tenant roles are Owner, Admin and Member. Dev and Viewer were workspace
  roles that tenants borrowed; at the tenant level they granted nothing, and
  their only effect was to place a person in the tenant's first workspace at
  that role when they signed in without one. A member who belongs to no
  workspace now gets a personal workspace instead of a role in a shared one,
  and only an owner can add another owner. The migration turns every Dev and
  Viewer tenant membership into Member; `POST /api/v1/tenants/{id}/members`
  refuses Dev and Viewer. Workspace roles are unchanged.
- The audit listing (`GET /api/v1/runs/audits`) filtered by `gateway_type`
  or `step_type` reads one page from the database, as it already did without
  those filters, instead of loading every audit event in the workspace and
  looking up each one's step. Its total is a single count. Entries with the
  same creation time are ordered by id, so pages no longer overlap.
- The observe dashboard computes its figures in the database: run, step,
  tool and knowledge counts, latency medians, trend buckets, cost per run and
  currency, and each group's latest run come from grouped queries, where it
  used to load every run, step, ledger entry and response in the window and
  aggregate them in Python. What it reads grows with the agents, nodes, tools
  and knowledge bases it shows rather than with the window's traffic; run
  summaries are built only for the ten recent runs it lists. Its joins look
  rows up by key, so a workspace that grew since PostgreSQL last analyzed
  the tables does not get a plan that compares every step with every run.
  An agent's `last_error` is now its latest failed run's; it was whichever
  failed run the database returned last.
- The runs list reads an index on workspace and creation time instead of
  sorting every run in the workspace for each page. Migration
  `20261126100000` adds `ix_runs_scope_created`; on PostgreSQL it is built
  concurrently, so `runs` stays writable while it builds. The downgrade drops
  it.
- Model provider calls reuse pooled HTTP connections. The OpenAI, Anthropic
  and Gemini adapters share one client per event loop instead of opening one
  per call, so a call no longer pays a fresh TCP and TLS handshake, and the
  OpenAI adapter no longer leaves an unclosed client behind on every call.
  `LLM_HTTP_MAX_CONNECTIONS` (200), `LLM_HTTP_MAX_KEEPALIVE_CONNECTIONS` (50)
  and `LLM_HTTP_KEEPALIVE_EXPIRY_SECONDS` (30) size the pool per process.
- Pooled PostgreSQL connections start with timeout backstops: a statement is
  cancelled after `DATABASE_STATEMENT_TIMEOUT_MS` (two minutes), a session left
  idle inside a transaction is ended after
  `DATABASE_IDLE_IN_TRANSACTION_TIMEOUT_MS` (five minutes), and a lock wait
  gives up after `DATABASE_LOCK_TIMEOUT_MS` (30 seconds). `0` disables one.
  See [database connections](docs/operations/database-connections.md).
- The Milvus vector adapter runs its blocking client calls on a worker thread
  instead of the event loop, so a knowledge search no longer stalls every
  other request and execution in the process, and it loads a collection once
  per process instead of before every search.
- Password hashing and checking run on a worker thread. Each costs a few
  hundred milliseconds of CPU by design, and on the event loop every sign-in,
  sign-up, password change and MFA disable stalled the whole API process.
- Rate limit checks send their Redis script by digest (`EVALSHA`) and fall
  back to the full text only when Redis has not cached it yet, instead of
  sending the whole script on every model and tool call.
- pymilvus is 2.6.18. The embedded Milvus Lite engine behind
  `MILVUS_MODE=lite`, a local debugging switch, is now the optional
  `milvus-lite` extra (`uv sync --extra milvus-lite`) instead of being
  installed everywhere, which also drops pyarrow and faiss from the images.
- A resolved secret value is reused in process for up to
  `SECRET_VALUE_CACHE_SECONDS` (60; `0` disables), so a model call no longer
  goes to Vault for its provider credential every time. Rotating or editing a
  secret takes effect at once, and every resolution is still audited.
- A streamed chat reply checks for cancellation at most every 250 ms instead
  of reading the response row on every provider chunk, and stores reasoning
  in batched events the way it stores text, instead of one event row per
  chunk. A cancel still stops reading the model within that interval.

- The server and knowledge worker images resolve dependencies in a build
  stage and run on `python:3.12-slim` with only the virtualenv and the
  application, instead of the full Python image with its compilers. The
  server image is about 250 MB compressed. The Dockerfile no longer needs
  BuildKit, and a `--target runtime` build no longer builds the knowledge
  worker's dependencies first.

- The web image serves the built app with Caddy and proxies `/api`, `/v1`,
  `/mcp` and the MCP OAuth metadata to the API on the same origin, instead of
  a Node process with the full `node_modules` (about 80 MB instead of
  1.4 GB). The app calls the API at the relative `/api/v1`, so one published
  image works under any hostname. `SOIT_SITE_ADDRESS` (`:5000`) sets what it
  listens as; a hostname there serves HTTPS with a certificate Caddy obtains.
  `SOIT_API_UPSTREAM` (`api:9200`) names the API.

- The lite profile pulls the released images instead of building from
  source, and `web` is its single entry point: it serves the app and
  proxies the API, the gateway and MCP, and the API's port is published on
  the host's loopback only. The bootstrap job refuses the documented default
  admin password in production.
- Shell scripts and the Caddyfile keep LF line endings on every checkout
  (`.gitattributes`), so an image built from a Windows checkout no longer
  fails on its first `set -e`.

- torch and torchvision install from PyTorch's CPU index. On Linux, PyPI's
  torch carried the CUDA runtime, several gigabytes in the knowledge worker
  image, which runs document OCR on CPU. Install a CUDA build by hand where
  a GPU is wanted for `local-embedding`.

### Fixed

- A tool call refused over MCP or the tool invocation API keeps its policy
  decision on its run. The refusal rolled back everything the call had
  written, the decision included, so a budget, unpriced-call, key or
  secret-reference refusal left the failed run with no record of why.
- `alembic check` on PostgreSQL no longer reports the regression reports'
  baseline index: a migration renames it to the name the model gives it.
- Cost breakdowns by day, subject, mode, provider and model left sandbox
  (regression rehearsal) runs in while the cost summary they break down left
  them out, so the two disagreed. Breakdowns now leave them out too, and
  take `include_sandbox` like the summary.
- A direct or MCP tool call whose approval was rejected, expired or was
  canceled is closed on the server: the call is rejected and its run
  canceled as `TOOL_APPROVAL_REJECTED`. Before, it stayed waiting for
  approval until the caller sent it again, and for good if it never did. The
  caller's next identical call is still told of the rejection, once, and an
  expired request now says it expired.
- The observe dashboard's approval counts cover every approval in the
  workspace. They counted only the 500 newest, so older pending approvals
  were missing from the pending total.
- A person who belongs to more than one tenant can reach every workspace
  they are a member of. Sign-in always picked their oldest tenant and the
  workspace switcher listed only that tenant's workspaces, so someone with a
  tenant of their own who accepted an invitation to another could never open
  the workspace they were invited to. A request now acts in the tenant of the
  workspace it names, still requiring membership of both, and
  `GET /api/v1/me/workspaces` lists workspaces in every tenant with
  `tenant_id` and `tenant_name`. API keys stay bound to their own tenant.
- A schedule whose agent or workflow was deleted pauses itself at its next
  occurrence, with `last_error` naming the deleted target, instead of failing
  at every occurrence indefinitely. A target that still exists but cannot run,
  such as a workflow with no published version, is still retried.
- The production reference kept artifacts and uploads inside the API
  container. It set `STORAGE_BACKEND=s3`, which nothing reads, and never set
  `STORAGE_URL`, so storage fell back to a local directory that every
  container recreate wiped. The compose file now requires `STORAGE_URL`
  (`docker/.env.production.example` shows `s3://soit-artifacts`), and
  production settings refuse to start without one. The lite profile already
  sets it to its mounted volume.
- A workflow running branches in parallel stops the other branches when one
  fails. With `on_error: fail_fast` the run was marked failed while its other
  nodes kept running, and with `on_error: compensate` cancelling a running
  branch ended the run as cancelled without running the compensation nodes.
  Running branches are now cancelled and recorded as `canceled` before the
  run fails or compensates, and also when the run itself is cancelled or hits
  a limit.
- Granting access to a resource takes effect at once even when the
  permission cache cannot be cleared. Invalidation used to scan Redis for
  matching keys and silently ignore any error, so a denial cached just before
  the grant could stand for up to five minutes. Cached decisions now carry a
  per-workspace and per-user generation, invalidation bumps it in one write
  with retries, and a failure is logged as an error.
- Knowledge bases with more than 10,000 chunks are indexed and deleted in
  full. Building, rebuilding and deleting an index, and deleting a document
  or a knowledge base, read only the first 10,000 chunks, so the rest were
  never embedded and their vectors were left behind on delete. Chunks are now
  read and embedded in batches of 500 until none are left, and an index's
  chunk, vector and document counts are the totals of its indexed chunks
  rather than the size of the last build.
- The production reference's `outbox-dispatcher` service set
  `OUTBOX_DISPATCHER_ENABLED=true`, which asks for a dispatcher inside the
  API process and which production refuses, so the service exited at
  startup and no outbox event was delivered. The flag is no longer set; the
  service's script is the dispatcher.
- An outbox consumer that failed on a database error, such as a statement
  timeout, on PostgreSQL no longer stalls event delivery. The error used to
  abort the dispatcher's batch transaction, so the retry was never recorded
  and the same event came back first on every tick, holding back every event
  behind it. Each consumer now runs in a transaction of its own; a failed one
  rolls back only its own writes before its retry is recorded, so a
  notification whose delivery failed after it claimed its idempotency slot is
  delivered on the retry instead of being skipped.
- Schedules fire when the full topology runs from released images. The images
  overlay had no `scheduler` image, so `up --no-build` could not start it,
  and the quickstart, README and bootstrap commands did not name the service.
  Both are fixed; `scheduler` is now in every full-topology command.
- Building the full topology or the production reference from source builds
  the API image for the API, migrate, bootstrap, dispatcher, scheduler and
  response worker. Without a target, `docker compose build` picked the
  Dockerfile's last stage, the knowledge worker: a much larger image with
  document OCR, and a plain `docker build ./server` gave an image whose
  default command started a Python prompt and exited.
- Console controls that did nothing now work or say they are unavailable.
  Agents and workflows can be imported from a file (`soit agent export`
  YAML or JSON; a workflow DSL); a workflow's detail page publishes its
  current version, saves its name and description, and archives it; run
  artifacts download; Notification rules on Approvals opens the workspace
  notification settings; and the Appearance settings switch theme and
  language. Validate, Migrate, Run test, Review update and the Access export,
  which have no endpoint yet, are disabled with a note, and the workflow
  settings tab no longer offers invented triggers and policy bundles.
- Switching the interface language takes effect at once. Screens read their
  copy without subscribing to language changes, so a new language showed only
  after something else re-rendered them. The document's `lang` follows the
  choice, and the locale files load in parallel instead of one after another
  before the first render.
- The sign-in, sign-up and password reset screens are translated, in
  Simplified Chinese as well. A sign-in, code or reset refused for too many
  attempts says how long to wait instead of calling the password wrong.
  Sign-up asks for at least 8 characters, as the server does, rather than 6
  and a generic refusal for 6 or 7.
- A run or task page refreshes itself while the run or task is still going,
  polling from every 2 seconds back to every 15, and stops once it ends.
  Before, it kept the snapshot it opened with.
- The audit log, pending approvals and the agent, workflow and knowledge
  lists page past their first 50 entries. They showed the first page and
  nothing beyond it; the audit log even reported how many entries matched
  while showing only the first 50. Filters and search on the agent, workflow
  and knowledge lists apply to the page shown.
- The plugin, schedule and secret lists page as well. Schedules and secrets
  showed at most the first 200; the secrets total tile reports how many have
  been paged through, with a "+" while more follow.
- The console is translated into Simplified Chinese. Choosing Simplified Chinese
  in Settings → Appearance used to change little beyond a few legacy screens,
  because the console's copy had no Chinese version. Stat tile subtitles that
  were written into the pages in English are translated as well.
- The navigation counts and the context panel refresh after any change made
  in the console, instead of up to a minute later.
- Form fields in the console are labelled for assistive technology: 110
  labels are now tied to their input, select or text area, so a screen
  reader names the field and clicking a label focuses it. Clickable rows,
  cards and version lists can be reached with Tab and activated with Enter
  or Space.
- Deleting an installed plugin uninstalls it first. Deleting used to remove
  only the installation row, so the plugin's MCP servers and skills stayed
  enabled in the tool catalog. Its projected artifacts and version rows are
  now removed with it; its release history is kept.

### Removed

- Milvus. Community stores knowledge vectors in PostgreSQL through pgvector,
  which is now the default `VECTOR_BACKEND`; the quickstart's `postgres`
  service runs `pgvector/pgvector:pg15` (the same PostgreSQL 15, so its data
  volume opens unchanged) and the `milvus` and `etcd` services are gone. The
  Milvus adapter, `pymilvus`, the `milvus-lite` extra and the `MILVUS_*`
  settings move to SOIT Enterprise, which registers `VECTOR_BACKEND=milvus`
  through a new extension point (`app/wiring/vector_backends.py`). A backend
  name nothing registered is refused rather than answered from pgvector,
  which would hold none of the vectors. Upgrading a Community install that
  ran Milvus: rebuild each knowledge base's index after upgrading, so its
  vectors are written to pgvector, or run SOIT Enterprise and keep
  `VECTOR_BACKEND=milvus`.
- Workspace credits: the credit balance, ledger and grants
  (`/api/v1/billing/credits/*`), the deduction priced from recorded costs,
  the low-balance alert, the `credit_rates_json`,
  `credit_enforcement_enabled` and `credit_low_balance_threshold` settings,
  and the `credit_ledger_entries` table (migration `20261209120000`).
  Prepaid credit is a hosted-service concern; Community governs spend with
  budgets, in the currency costs are recorded in. Settings › Billing now
  shows the workspace's budgets and what they have spent this period, and
  budget alerts keep the `alert` notification category.
- Agent memory. Nothing wrote a memory (only tests created one), so every
  recall an agent made came back empty. The memory module, the agent's
  recall step and the `memories` table (migration `20261209100000`) are
  removed, along with `memory_spec.schema.json`. New agent versions carry no
  `memory` section; `memory_strategy` and `memory_top_k` are still accepted
  when creating a version, so older clients keep working, but are ignored.
- Product feedback: the in-app tracker at `/feedback`, its rail button, the
  `/api/v1/feedback` API, the `open_feedback` diagnostics count and the
  `product_feedbacks` table (migration `20261209110000`). It tracked issues
  with the product itself and had no part in running or governing agents;
  run feedback is unaffected.
- The console's translation catalogue keeps only the namespaces it reads.
  Twelve namespaces left over from the earlier console (agent, knowledge,
  plugin, run, safe, task, tools, observe, layout, login, store, register)
  were loaded on every start and never read, and `billing` and `custom`
  were not loaded at all; `common` and `model` keep the few keys still in
  use. About 9,600 lines of locale files go, and each start loads eight
  namespaces instead of twenty. Unused components (`BoxShell`,
  `BoxToolbar`, `BoxAlert`, `BoxPageHeader`, `PagePlaceholder`,
  `ToggleGroup`) are gone too.
- `tenants.plan`, and `plan` in `POST /api/v1/tenants` and its response.
  Nothing in the runtime read it; plans and subscriptions belong to the cloud
  control plane, which grants features through entitlements. The migration
  drops the column.
- Server dependencies nothing imports: `python-magic` (and the `libmagic1`
  package the image installed for it), `oss2`, `cos-python-sdk-v5`,
  `google-cloud-storage`, `aioredis`, `aiofiles`, `emails`,
  `restrictedpython`, `sse-starlette` and the explicit `pandas`, `openpyxl`,
  `jinja2`, `pluggy`, `pytz`, `tiktoken` and `setuptools` pins, 43 packages
  in all with what they pulled in. The `local-embedding` extra
  (`sentence-transformers`, `langchain-huggingface`, `transformers`) is gone
  too; no code loaded it. Object storage other than S3 and local files still
  works through fsspec once its implementation, such as `gcsfs`, is
  installed.
- Celery, its OpenTelemetry instrumentation and the `operations` extra
  (Flower). Nothing in SOIT ran on Celery: background work runs in the
  asyncio worker processes.

### Security

- **Breaking:** an outside caller may no longer name any workspace secret in
  tool arguments. An MCP client's arguments count as a model's, so a
  `{"secret_id": ...}` reference in them is refused with
  `secret_reference_from_model`, whatever its key lists. A caller of
  `/api/v1/tools` may reference only the secrets its API key lists in the new
  `allowed_secrets` (**Settings › API › Limits**), which only a workspace owner
  or admin may add to; others are refused with `403` and `secret_not_allowed`,
  and a caller without a key may reference none. Both refusals come before
  any approval is asked for and are recorded on the run. To migrate, bind the
  secret in the tool's configuration, or have an admin list it on the key.
- Processes that call a model no longer fetch LiteLLM's model price map
  from GitHub when LiteLLM first loads, a request no egress policy saw.
  LiteLLM uses the map bundled with the locked version; SOIT prices calls
  from its own table either way. Set `LITELLM_LOCAL_MODEL_COST_MAP=False`
  to fetch again.
- SOIT pins the tools of remote MCP servers. The first call of a tool records
  a fingerprint of its definition; a later call to a tool whose description,
  schemas or annotations changed is refused as `mcp_tool_changed` and
  audited as `security.mcp.tool_changed`, so a server cannot rewrite a
  trusted tool unnoticed. Re-enabling the server trusts its current tools.
- Egress policy now covers tool arguments addressed by any protocol, not only
  HTTP. A `wss://`, `ftp://`, `redis://`, `postgres://` or other `scheme://`
  value is decided on its host by the same allow and block lists, and one
  that names no host, such as `file:///etc/passwd`, is refused as
  `scheme_not_allowed`. Before, the pre-check let every non-HTTP address
  through to the tool.
- A tool call no longer hands back the secrets it was sent. A value the
  gateway injected from `{"secret_id": "..."}` and the tool echoed (a
  reflected header, an error quoting its request) reads `[secret:<id>]` in
  the result, the run's record and every replay. Arguments an agent's model
  writes may not reference a secret at all; such a call fails with
  `secret_reference_from_model`. Tool results, MCP servers' included, are
  now inspected by content safety as inbound content: credentials are
  redacted by default, and the finding is recorded on the tool step.
- Production refuses a dev-mode Vault. The settings refuse the bundled dev
  server's root token (`soit-vault-root`), and the API and every worker ask
  Vault's unauthenticated `sys/seal-status` at startup: a server that keeps
  values in memory (`inmem`, any dev server, whatever its token), one that is
  not initialized or still sealed, or one that cannot be reached stops the
  process before it serves, rather than at the first secret it touches. The knowledge ingest
  and schedule workers now also run the production settings check, which
  they skipped.
- Content safety judges the tool calls a model makes, not only its text. A
  call's arguments are inspected before the caller sees them, through the
  OpenAI- and Anthropic-compatible gateways and SOIT's own agents alike: a
  secret in a shell command is redacted, or the call refused, by the same
  policy as the reply. Earlier calls sent back in the history are inspected
  on the way in. Each model step records the ids and names of the calls it
  made (`tool_calls` in its metrics); arguments follow the run's content
  capture. With outbound inspection on (the default), a streamed reply's
  tool calls now arrive whole with its last chunk instead of fragment by
  fragment.
- Queued work is admitted again before it runs. A durable agent interaction
  (a queued or approval-resumed run, a retried task, a schedule's firing)
  used to run on the request context recorded when it was accepted, so a run
  queued by an API key kept running after the key was revoked or expired,
  and one queued by a member after they left the workspace. The worker now
  refuses those, and the run fails before anything executes. Otherwise the
  run takes the lower of the recorded and the current workspace role, and
  the key's current scopes, tool and model allowlists and limits.
- A scheduled run spends the workspace's LLM and tool rate limits and daily
  quotas, as any run in the workspace does. It used to run with none.
- A workflow HTTP node and a registry-backed node that runs a tool now wait
  for approval when the tool's policy, or the approval checkpoint, requires
  it, as a tool node does. They called the tool gateway directly, so a tool
  marked `approval.mode: required` ran from them unapproved. They also record
  their call in the tool-call ledger now, like a tool node's. Every path that
  runs a tool (the tool API and MCP, agents and workflows) now decides on
  approval in one place.
- A tenant's LLM and tool rate limits and daily quotas are now a ceiling for
  its workspaces. A workspace value used to replace the tenant's, so a
  workspace admin could set a higher limit than the tenant allowed; the
  stricter of the two now applies, and a workspace with no value of its own
  still takes the tenant's.
- Sign-in is rate limited. After `AUTH_MAX_FAILED_ATTEMPTS` (10) wrong
  passwords for an address, or wrong second-factor codes for an account,
  further attempts are refused with `429 RATE_LIMIT_EXCEEDED` for
  `AUTH_LOCKOUT_SECONDS` (15 minutes) from the first failure, even with the
  right password. Signing in again for a fresh challenge no longer resets the
  guesses at a six-digit code. The same cap applies to password reset mails
  per address. Counting needs Redis; without it attempts are let through and
  a warning is logged.
- An authenticator code signs in once; replaying it within its validity
  window is refused.
- Sign-in no longer reveals which addresses are registered or disabled: an
  unknown address is checked against a password hash like a known one, so the
  response time does not differ, and a disabled account is reported only to a
  caller who gave its password.
- Workspace notification endpoints no longer follow HTTP redirects. The
  egress policy approved the configured URL, but Apprise followed a 3xx to
  wherever it pointed, so an endpoint could forward a delivery to a private
  address or a cloud metadata service. A `redirect=yes` in the URL no longer
  turns it back on.
- Plugin packages are bounded: an upload over `PLUGIN_PACKAGE_MAX_BYTES`
  (50 MiB) is refused with 413 without being read in full, and an archive
  that would unpack to more than `PLUGIN_PACKAGE_MAX_EXTRACTED_BYTES`
  (200 MiB) or hold more than `PLUGIN_PACKAGE_MAX_ENTRIES` (5000) entries is
  refused before anything is written, so a small compressed archive can no
  longer fill the disk. Unpacking and hashing a package run off the event
  loop, so an install no longer stalls other requests.
- Knowledge uploads are bounded by `KNOWLEDGE_UPLOAD_MAX_BYTES` (100 MiB).
  An upload over it is refused with 400 before a document is created for it,
  and a stream that runs past it is cut off and its partial object removed.
  Previously a text upload of any size was stored and later read whole into
  memory by the ingest worker. An ingest task's `max_retries` is capped at 10.
- HTTP tools and plugin runtimes stop reading a response past
  `TOOL_MAX_RESPONSE_BYTES` (10 MiB) and fail the call, instead of reading
  the whole body into memory. A tool pointed at a very large or endless
  response, for example by a prompt-injected URL, could exhaust the API or
  worker process.
- CORS is configurable with `CORS_ALLOWED_ORIGINS`. The API read a setting
  that did not exist, so every origin was allowed with credentials and
  Starlette echoed back whatever Origin asked. The default `["*"]` now
  allows any origin without credentials, which the console and API clients
  do not use; naming origins restricts cross-origin calls to them.

## [1.8.0] - 2026-11-14

### Added

- `POST /api/v1/images/decompositions` splits an image into a base image and
  transparent layers, each with its bounding box on the base image, and can return
  the recognized text with its approximate style. It is served by Volcengine
  Ark models (`litellm_provider` `volcengine`, with a `base_url`) that have
  the new `image_decompose` capability, which no preset grants; other routes
  are refused with `MODEL_CAPABILITY_UNAVAILABLE` before a run opens. Billed
  per returned image, the base included, under the `decompose_image`
  operation. Artifact and asynchronous jobs also write a `layers.json` run
  artifact placing each layer. See [Layer decomposition](./docs/gateway.md#layer-decomposition).
  A provider moderation refusal answers `403` `FORBIDDEN` with `categories`,
  a request the provider rejects `400` `VALIDATION_ERROR` with its reason,
  and a provider failure or lost connection `502` `MODEL_PROVIDER_FAILED`.
- A workspace can stop requesters approving their own approval requests.
  `forbid_self_approval` on `PATCH /api/v1/workspaces/{id}` (and **Settings ›
  Security**), set by a workspace Owner or Admin, refuses whoever opened a
  request with `403` when they approve it, on every path including the chat
  client's resume; they may still reject or cancel it. Approval responses
  carry `can_approve` for the caller.
- Undecided approval requests remind their approvers once before the
  deadline: `APPROVAL_REMINDER_LEAD_SECONDS` (an hour) before it, or half-way
  through a shorter request, through the approval sweeper and a new
  `approval.due_soon` event and notification. Migration `20261003110000` adds
  `workspaces.forbid_self_approval` and `approval_requests.remind_at`;
  requests opened before it are not reminded.
- **Settings › Security** has the self-approval setting, Govern › Approvals
  and a task's page offer Approve only where the caller may approve, and a
  request's details say when another approver is needed.

### Changed

- Dependencies flagged by the security audits are upgraded. Server: Pillow
  13.0.0, LiteLLM 1.103.1, MCP 1.30.0, setuptools 84.2.1, OpenTelemetry 1.45.2,
  aiohttp 3.14.5 and other transitive packages; the knowledge worker moves to
  Docling 2.150.0, which accepts Pillow 13. Console: the AG-UI
  client 1.0.4 with `@assistant-ui/react-ag-ui` 0.1.10 and
  `@assistant-ui/react` 0.15.36, zod 4.6.6, qs 6.17.1 and Vite 8.3.8.
  CLI: certifi 2026.10.23, which drops the distrusted emSign roots.
  The server now needs Python 3.11.5 or later (it was 3.11), which Soup Sieve 4
  requires.

## [1.7.0] - 2026-10-03

### Added

- Approval requests can name who decides them. `assignee_user_ids` and
  `assignee_roles` (Owner, Admin or Dev) on `POST /api/v1/observe/approvals`
  limit the decision to those members or the current holders of those roles;
  a request with neither keeps the rule so far, any member who can write.
  Roles are read when the decision is taken, so a member who lost the role or
  left the workspace can no longer decide, and the chat client's resume obeys
  the same rule. Anyone else is answered `403`; the requester and the
  workspace's Owners and Admins may still cancel. An approver can hand a
  request to another member who can decide with `POST
  /api/v1/observe/approvals/{id}/delegate`, and `GET
  /api/v1/observe/approvals/{id}/decisions` returns its history: every
  decision, closing and delegation with who took it, their role, the note,
  and the approvers before and after. Requests also take an `expires_at`.
  Migration `20261003100000` adds the columns and the `approval_decisions`
  table; existing requests stay unassigned.
- A ToolSpec's `policy.approval` takes `approvers` (`users` and `roles`) and
  `timeout_seconds` (60 seconds to 30 days). Every request the tool opens, from
  an agent, a workflow node, a direct call or MCP, is assigned to those
  approvers and carries `expires_at` that many seconds after it was opened.
- Approval requests expire. The approval sweeper closes a pending request
  whose `expires_at` passed as `expired`, recorded against `system`, and sends
  `approval.expired`; an expired request counts as a rejection everywhere, so
  the call it asked about never runs, and a task waiting on it fails with
  `approval_expired`. Deciding or delegating a request past its deadline
  answers `409` and closes it as expired. Nothing approves a request on its
  own. See [Approvals](docs/approvals.md).
- A workflow run that stopped for approval continues on the server once the
  request is decided, as the member who started it: an approved call runs, a
  rejected, canceled or expired one ends its node as `APPROVAL_REJECTED`.
  Resuming is a claim, so the decision event delivered twice, or a member
  resuming the run by hand at the same moment, still continues it once; the
  loser of the claim gets `409`. A run whose starter left the workspace keeps
  waiting for a resume by hand. Workflow runs now record the context of the
  member who started them.
- Approval requests notify the people who have to act on them: an opened
  request notifies its assigned members and the holders of its assigned roles
  (with nobody assigned, the Owners and Admins other than whoever opened it)
  and the workspace's channels; a delegated request notifies the member it was
  handed to; an expired one notifies whoever opened it. They use the `task`
  notification category. Approval events now carry the request's assignees,
  deadline and requester, and delegation sends `approval.delegated`.
- Govern › Approvals shows who may decide each request and when it is due,
  filters to the requests assigned to you, offers Approve and Reject only on
  the ones you may decide, and opens a request's details: what it would do,
  its approvers, deadline and history, with delegation and cancellation. The
  decided view includes expired requests, and a task's page shows the
  approvers and deadline of the request it waits on. Approval responses carry
  `can_decide`, `can_cancel` and `assigned_to_me` for the caller. Status chips
  inside console dialogs are now styled.

## [1.6.1] - 2026-10-03

### Fixed

- A workflow run that stopped for approval resumed whatever the decision:
  resuming skipped the tool node's approval gate, so a call a reviewer
  rejected, or nobody had decided yet, ran once anyone allowed to run the
  workflow resumed it. Resuming now reads the request the run waits on: a
  pending or missing request answers `409` and the run keeps waiting; a
  rejected, canceled or expired call ends its node as `APPROVAL_REJECTED`
  without calling the tool, and the node's retry policy does not apply;
  only an approved call runs.
- Two decisions on one approval request could both be taken.
  `POST /api/v1/observe/approvals/{id}/resolve` read the request and wrote
  it without a lock, so an approval and a rejection sent together could both
  commit and both resume the run, and the same decision sent twice failed
  with `500`. The request is now locked while it is decided: exactly one
  decision is taken, the same decision again returns the request unchanged
  and sends no second event, and a different decision on a closed request
  answers `409` (it was `400`).
- A canceled approval request left its task waiting for ever, and canceling a
  task, a workflow run or a response left its requests pending. Canceling a
  request now sends `approval.canceled`, which releases a waiting task as a
  rejection does (error code `approval_canceled`). A new approval sweeper
  (`APPROVAL_SWEEPER_ENABLED`, `APPROVAL_SWEEPER_INTERVAL`, on in the compose
  files and `.env.example`) closes pending requests whose run has ended as
  `canceled`, recorded against `system`.

## [1.6.0] - 2026-10-02

### Added

- Cost rows can be checked against a provider's bill.
  `GET /api/v1/runs/costs/entries` filters by the run's API key, principal
  and source and by the row's model, provider, tool, port, operation,
  currency and pricing status, and each row now carries its run's
  `api_key_id`, `user_id` and `run_source`, its `pricing_status` (`priced`,
  `estimated`, `free` or `unpriced`) and, when unpriced, its
  `unpriced_reason`. `GET /api/v1/runs/costs/reconciliation` answers, for a
  half-open window and the same filters, the priced total per currency with
  its estimated part, the rows per status, the unpriced rows per reason, and
  with `group_by` the same per model, provider, tool, key, principal, source,
  operation or day. Unpriced rows are never counted as zero and currencies
  are never added together. See
  [Checking costs against a bill](docs/ledger.md#checking-costs-against-a-bill).
- Observe › Costs in the console: the ledger's spend for the last 24 hours,
  7 or 30 days or this month, one figure per currency with the estimated part
  apart, the unpriced entries counted and listed by reason, and a table
  grouped by model, provider, tool, API key, principal or day, filtered by
  pricing status and source, that exports as CSV to set beside a provider's
  bill. The page says the bill itself has not been checked.

- Cost rows of model calls keep the provider's own ids: `upstream_id`, the
  response's id (`chatcmpl-…`, `msg_…`, Gemini's `responseId`), and
  `upstream_request_id`, the request id from the provider's response headers.
  The OpenAI, Anthropic, Gemini and LiteLLM adapters read them for chat,
  streams, embeddings, reranking and images, and drop ids LiteLLM made up.
  `/api/v1/runs/costs/entries` returns and filters by both, and the ledger
  contract moves to 1.1 with the two optional fields. Migration
  `20261002100000` adds the columns, nullable and not unique, since
  self-hosted servers and caching proxies repeat ids.

- A workspace decides what calls with no price do. A model or tool with no
  price configured is recorded without an amount, so no budget counted it
  and a hard-stop budget could not stop it. **Calls with no price** in
  Settings › Security (`unpriced_call_policy` on the workspace) is `allow`
  (as before), `refuse_when_budgeted` or `refuse`. A refused call is
  answered `403` with code `PRICING_NOT_CONFIGURED` (`permission_error` on
  `/v1`) before the provider or the tool is called, and is audited as
  `billing.unpriced.blocked`; a virtual model moves on to a priced target.
  Migration `20261002110000` adds the column; existing workspaces allow.
  A refused model call gives back the budget hold its budget check took,
  instead of keeping it until the hold expired.

- A gateway pilot kit in `examples/pilot`: `pilot_acceptance.py setup`
  creates a pilot's provider, priced, failing and unpriced models, a failover
  virtual model, a limited API key and a small daily budget over the HTTP API;
  `check` verifies an allowed and a streamed call, refusals for an invalid
  key, a model outside the key's list, an exhausted budget and an unpriced
  call, failover, an idempotent tool call, the cost reconciliation and an
  evidence bundle's SHA-256, and writes a report; `teardown` removes it all.
  A standard-library mock provider rehearses it without credentials, and a
  pilot record template keeps onboarding time, failures and effort.

- Documents of a knowledge base can be restricted. A restricted document is
  readable only by the workspace's Owners and Admins, the knowledge base's
  creator and holders of a `knowledge_document` read grant; everyone else
  meets it nowhere: not in the document listing, not as the document, its
  content, download, chunks or versions (`404`), and not in retrieval by any
  strategy or the keyword fallback, so not in an agent's RAG, a workflow's
  retrieve node, the `knowledge_query` tool or MCP either. A restriction is
  kept per document key, so new versions and connector syncs stay restricted,
  and it takes effect at once. `GET` and `PUT
  /api/v1/knowledge/{id}/document-restrictions` list and change them (Owners,
  Admins and the base's creator; audited), and the retrieval step records how
  many documents it left out. The keyword fallback now also answers from the
  latest version of each document only. Migration `20261002120000` adds the
  table; nothing is restricted until someone restricts it. See
  [Knowledge access](docs/knowledge-access.md).
- **Access** on each document of a knowledge base in the console restricts
  the document or lifts the restriction, marks restricted documents in the
  list, and grants and revokes read on a restricted one for a member.
- Knowledge content kept in runs, responses and threads is read back by the
  reader's access now. Citations, `knowledge_query` results, source events,
  thread message citations and tool results, tool result downloads and a
  repeated tool call answered from its stored result leave out documents
  the reader may not read: restricted from them, in someone else's private
  knowledge base, or in a base not shared with their workspace. Stored
  records are not changed.
- Knowledge text kept whole is withheld from a reader who may not read the
  document it came from: a step's output summary (step list, run detail,
  Observe replay, evidence bundle, workflow event stream) and an agent's
  retrieved context and conversation in a task's approval checkpoint (task
  detail, task list, handling drawer). Workflow steps now record the
  documents their output named in a `knowledge_documents` metric; older
  steps are judged by the knowledge base they queried. See
  [Knowledge access](docs/knowledge-access.md#copies-kept-in-runs-responses-and-threads).

### Fixed

- Costs in different currencies are no longer added together. The Overview
  spend tile, from the Observe dashboard's `total_cost_usd` card, summed every
  amount and called it USD; it now shows one figure per currency, names the
  currency in its label when there is one, and gives a change against the
  previous window only when both windows are in the same currency. A run's
  dashboard cost (`cost_usd`, `latest_run_cost_usd`) is left out when the run
  is priced in more than one currency, and the run detail page totals each
  currency apart instead of showing every sum in dollars. Unpriced entries
  add nothing, so a run with only those shows a dash, not zero.

## [1.5.2] - 2026-10-02

### Security

- Granting or revoking access to a resource (`POST` and `DELETE
  /api/v1/resource-grants`) takes a workspace Owner or Admin. Workspace write
  permission was enough, so any developer could grant themselves every
  action on a private knowledge base, agent or workflow.
- A knowledge document's `file_id` must name a file uploaded to the same
  knowledge base. Any other storage key was taken as given, so a member who
  could update one knowledge base could point a document at another base's
  file, a private one included, and download it.

## [1.5.1] - 2026-10-01

### Changed

- The `soit` command line is published to PyPI as `soit-cli`, not
  `soit-ai-cli`: install it with `uv tool install soit-cli` or
  `pipx install soit-cli`. The command and the `soit_cli` import package are
  unchanged. v1.5.0 announced `soit-ai-cli`, but its upload did not run, so
  nothing was ever published under that name.

## [1.5.0] - 2026-10-01

### Added

- The gateway serves the Anthropic Messages API: `POST /v1/messages`, whole
  or streamed in Anthropic's named events, and `POST /v1/messages/count_tokens`,
  so Claude Code and the Anthropic SDKs can be pointed at SOIT with
  `x-api-key` or a Bearer key. A call is an ordinary governed gateway run
  (`source=gateway`) through the same policy chain as `/v1/chat/completions`,
  on whichever provider the model ref names. Text, images, `tool_use` and
  `tool_result` blocks, `system`, `tools` and `tool_choice` are carried;
  `thinking`, `cache_control`, `top_k` and `metadata` are accepted and not
  sent; a content block or server tool SOIT cannot carry is refused with
  `400` by name. Refusals under `/v1/messages` use Anthropic's error body.
  `count_tokens` is an estimate that calls no model. `GET /v1/models` now
  also carries Anthropic's `type`, `display_name`, `created_at` and the
  list's `has_more`, `first_id` and `last_id` beside OpenAI's fields. The
  official Anthropic Python SDK runs against the route in CI. See
  [Anthropic Messages](docs/gateway.md#anthropic-messages).
- `soit dataset list|export|import` and `soit eval run` in the command line.
  `dataset list` shows each dataset's revision, case count and latest report;
  `dataset export` writes one as JSONL (by id, or by name for one agent) and
  `dataset import FILE` adds a JSONL file's cases all or none, listing every
  bad line as `FILE:LINE: message` and exiting 1 if any is refused, with
  `--create --agent ID` to create the dataset first. `eval run AGENT_ID`
  runs a dataset (`default` unless `--dataset`) on the published version, or
  `--version`, optionally on `--model`, and prints each case's result and
  the report it records; `--fail-on-regression` exits 3 when a case that
  passed in the baseline fails now and `--fail-on-failure` when any case
  fails, so a CI job can evaluate every change against a dataset kept in the
  repository. `soit eval MODEL_REF` still replays on a model.
- Observe › Evaluations in the console. It lists the workspace's datasets
  with the agent, revision, case count and how the latest report went (and
  whether the dataset has changed since it ran), and **New dataset** creates
  one for an agent, optionally seeded from a JSONL file in the same step. A
  dataset opens to three tabs: **Cases** (add, edit and remove a case, with
  an editor for required output terms, a latency ceiling, a cost ceiling
  and an LLM-judge rubric, and import and export of JSONL), **Reports**
  (pass rate per report over time, and for the report picked each case's
  result with the ones that regressed or were fixed against its baseline and
  the judge's score) and **Versions** (each revision's size, content hash,
  and cases added, removed and changed, with the cases it held). **Run
  evaluation** runs the dataset on the published version, or a version
  named, optionally on another model, and opens the report it records. An
  archived dataset can be exported and restored but not run or edited.
- Evaluation datasets. An agent's regression set is now an object of its
  own: `POST /api/v1/evaluations/datasets` creates a named dataset, and
  cases are added, edited and removed through `/datasets/{id}/cases`
  instead of only being frozen from a run. Every change advances the
  dataset's revision, stamps the cases it touched and keeps a snapshot, so
  `/datasets/{id}/versions` shows each revision's size, content hash and how
  many cases were added, removed or changed, and a report is read against the
  cases it actually ran (removing a case now starts a new baseline, which
  the case revisions alone never showed). `POST /datasets/{id}/import` takes
  a JSONL file, one `{name, input, expected_features}` case per line
  validated against `kernel/specs/v1/dataset_case_spec`, all or nothing:
  a file with any invalid line imports nothing and answers every bad line
  with its number (at most 1,000 lines and 2 MB); `GET /datasets/{id}/export`
  writes the same format back. `GET /api/v1/evaluations/reports` lists
  reports by agent, dataset and outcome and `/reports/{id}` reads one with
  every case's result; reports and cases now also show their dataset,
  dataset revision and baseline. Cases and datasets are never deleted:
  removing a case or archiving a dataset takes it out of every run, the
  publish gate included, and keeps the row so history that names it still
  reads. Dataset, import, export and case changes are written to the audit
  ledger as `evaluation.dataset.*` and `evaluation.case.*`. Migration
  `20261001100000` adds `regression_datasets` and
  `regression_dataset_versions`, creates a dataset for every agent and
  dataset name that already has cases, and lets `source_run_id` be empty for
  cases that were not frozen from a run. A dataset names one agent and its
  name cannot be changed.
- A knowledge base can stay in step with an external system. Sources under
  `/api/v1/knowledge/{id}/sources` read an S3-compatible bucket (AWS S3,
  MinIO, R2; credentials come from a secret holding JSON) or crawl a website
  (same-host links, depth and page caps, `robots.txt` obeyed, no
  credentials). A sync lists the remote, ingests new items, saves changed
  ones as a new version of the same document, skips what is unchanged by
  ETag or by content hash, and, when the source says so, deletes documents
  whose items disappeared, but never from a listing that failed or hit a
  cap. A source syncs on demand (with a connection test and cancel) or on a
  cron schedule, in the ingest worker; one failing item makes a run
  partial instead of failing it, and a failed run shows in Observe dead
  letters as `knowledge_sync`, where redrive queues a fresh run. Requests
  go through the egress policy, so a private endpoint needs its network in
  `EGRESS_PRIVATE_NETWORKS`. `GET /api/v1/knowledge/connectors` lists the
  kinds and their settings, and a knowledge base's new Sources tab in the
  console creates, tests, schedules, runs and inspects them. Per-document
  access mapping and OAuth sources are not part of this release.
- A DeepSeek provider now has a model catalog: refreshing it lists the
  models DeepSeek's OpenAI-compatible `/models` answers, at the provider's
  base URL (`https://api.deepseek.com` or its `/v1` address), and the
  provider healthcheck uses the same call. The listing carries ids only, so
  context and output limits stay unset. DeepSeek offers no embeddings
  endpoint: the embeddings test and the runtime `embed` and `rerank` calls
  now say so instead of asking the API and reporting its 404.
- The `soit` command line is published to PyPI as `soit-ai-cli` by the
  release workflow, through PyPI trusted publishing from the same
  `v*.*.*` tag as the images, so it installs with
  `uv tool install soit-ai-cli` or `pipx install soit-ai-cli`; installing
  from the repository (`uv tool install ./cli`) still works. The
  distribution name is `soit-ai-cli` because `soit` and `soit-cli` belong to
  unrelated projects on PyPI; the command stays `soit`. The release check
  now also requires `cli/pyproject.toml` and `soit_cli.__version__` to match
  the tag.
- An agent's regression set runs on demand: `POST /api/v1/evaluations/run`
  runs every case of a dataset on the published version, or on a named
  draft, and records the report the publish gate would record, compared to
  the last comparable one; `regression-reports/latest` and the trend read
  it afterwards. With `model_ref` the cases run on that model instead: the
  report says so in its summary and is never taken as a baseline. Runs
  that would exceed `max_cases` or have no cases are refused first.
- An agent moves in and out as a file. `GET /api/v1/agents/{id}/export`
  answers the agent's fields and its published (or current) version's
  specification in the shape a new version is created from, without ids;
  `POST /api/v1/agents/import` creates an agent, and its version as a
  draft, from such a document, through the same validation and binding
  resolution as creating them by hand, so a re-created version has the
  exported version's checksum. `soit agent export ID [-o FILE]` writes the
  document as YAML and `soit agent import FILE [--name NAME]` reads YAML
  or JSON. The model, tool and knowledge refs a file names must exist in
  the importing workspace.
- `GET /api/v1/runs/trace/{trace_id}/otlp` exports a trace, the runs sharing
  the id and their steps, as an OTLP/JSON `ExportTraceServiceRequest` an
  OpenTelemetry collector, Jaeger or Tempo can ingest: one span per run and
  per step with stable ids, parent links, nanosecond timings, statuses and
  numeric metrics, and no run content. The contract is
  `kernel/specs/v1/otlp_trace_spec`, each download is audited as
  `trace.otlp_exported`, and **Export OTLP** on the console's trace page
  downloads it.
- Each run on `GET /api/v1/runs` and `GET /api/v1/runs/{run_id}` carries
  `cost_amount` and `cost_currency`: the sum of its priced cost entries in
  their currency, or null when nothing was priced or the entries span more
  than one currency, which are never added together. The agent and workflow
  detail pages show it in the cost column of their recent runs instead of a
  dash.
- The Workflows list shows each workflow's node count and its recent run
  outcomes. `GET /api/v1/workflows/workbench` rows carry `node_count`, the
  number of nodes in the current version's graph (null for a workflow with
  no version), and `recent_outcomes`, the statuses of the workflow's last
  28 runs oldest first, so the console's outcome strip reads real history.

### Changed

- The agent detail page drops the inputs that saved nothing: the Trigger
  select, the Output schema chip with its Edit schema button, the
  Governance preview rail, the budget Alert at select, and the Rate limit,
  Retry and On failure settings. The agent record and its version spec
  carry none of those fields; the cost ceiling and timeout stay, since
  `spec.limits.budget` and `spec.limits.timeout_ms` are real.
- The server moves to LiteLLM 1.103.0 and the OpenAI SDK 2.54.0 (LiteLLM
  still caps the SDK below 3), with the image route table checked against
  the new library. Image edits routed to OpenAI, Azure OpenAI, a LiteLLM
  proxy or Azure AI's FLUX Kontext now carry `output_format`; Azure AI's
  FLUX 2 carries a count and a size on generations and an `output_format`
  and `seed` on edits; Black Forest Labs generations carry `output_format`;
  and Qwen Cloud and Qwen AI Platform generations and vLLM-Omni edits
  (`hosted_vllm`) have routes of their own. Azure AI's MAI edits no longer
  take `n` or `size`: the endpoint answers one image whatever the count and
  LiteLLM now refuses a size, so both are refused before the call instead
  of billing an image that ignored them.
- The server moves to SQLModel 0.0.47. Every timestamp a model reads is now
  an aware UTC datetime, from a `timestamp` column and a `timestamptz` one
  alike, and a model refuses a naive datetime instead of storing it as it
  stands. The columns and the values in them are unchanged, so there is no
  migration.
- The web console moves to assistant-ui 0.15 (`@assistant-ui/react`
  0.15.22 with its 0.3 internals, `react-ag-ui` 0.0.62, `react-markdown`
  0.14.17), `@ag-ui/client` 0.0.59 and `@hookform/resolvers` 5.9.1. A chat
  message whose attachment fails to upload now comes back to the composer
  with its text and the file, marked "Upload failed", and sending again
  uploads it again; before, the file was dropped and had to be picked
  again. The overrides that held assistant-ui's internals at 0.2 for the
  old behaviour are gone; an override lets the resolvers' optional valibot
  peer take the 1.x the router already installs. The console chat's
  attachment handling is covered by its own end-to-end tests.
- Passwords are hashed and checked with bcrypt 5 directly instead of
  through passlib, which is no longer maintained and held bcrypt at 4.0.1.
  Stored hashes verify unchanged, a password past bcrypt's 72 bytes is cut
  there as passlib cut it, and new hashes keep the same cost. pymilvus
  moves to 2.5.18, the newest client for the Milvus 2.5 server the compose
  files run.

- A virtual model's image call moves on to its next target when a target's
  route cannot carry an option the call asks for (a `seed`, a mask, more
  than one image, a size) or the target declared the trait missing, instead
  of being refused by its first available target; the last target's
  refusal is the caller's, and each passed-over target is recorded on the
  run step as an attempt naming the option in `param`. The check before an
  asynchronous job is accepted walks the targets the same way.

- `/api/v1/images/*` results name the run artifact holding an image as
  `artifact_id`. `attachment_id` keeps carrying the same id for callers
  written against it: the field never named an attachment.

### Fixed

- The enable switch in a table row, such as a knowledge source's, now has its
  28 by 16 pixel size; as an inline element it had collapsed to a thin line.
- A request to `/v1/messages` that fails validation now says which field,
  such as `max_tokens: Field required`, as Anthropic's API does, instead of
  only "Request validation failed".
- Running an evaluation on an archived dataset now answers that the dataset is
  archived and must be restored, with `details.reason` `dataset_archived`,
  instead of saying there are no cases to run.
- Retrying a task of a type nothing can re-execute answered a generic
  `409 CONFLICT` saying the re-execution "is not implemented", and a
  retry that reached the outbox without a driver marked the task failed
  with `TASK_TYPE_NOT_DRIVABLE`, reporting a failure that never happened.
  The retry API now refuses with `TASK_NOT_RERUNNABLE`, naming the
  `task_type` in the details, and the task keeps its terminal status. A
  retry records the status it left; when the outbox finds no driver it
  returns the task to that status, sets the same error code and reason,
  and records a `task.retry_refused` event instead of failing it.
- Rotating an API key that has an expiry answered `500` on PostgreSQL: the
  expiry read back with its offset and the creation time without one, so
  the lifetime the new key carries over could not be computed.
- An image generation routed to Vertex AI's Imagen sent the provider's
  `vertex_project` and `vertex_location` in the request body, among
  Imagen's own parameters beside `sampleCount`. They now reach only the
  endpoint URL built from them. The connection-settings wire tests now
  cover Vertex AI's and Bedrock's generations, edits and embeddings, with
  and without an `api_base`, and check that Bedrock still signs with its
  keys in its region.

### Removed

- The pre-rebuild route tree (`web/app/routes_old/`) and the Playwright
  specs that drove it (`web/e2e/legacy/`) are gone. They were kept for one
  release after the console took the root so anything it had not absorbed
  was recoverable from the working tree; the console's routes are now the
  only routes, and the old ones remain in history.

## [1.4.0] - 2026-09-29

### Added

- Opt-in anonymous telemetry, off unless `TELEMETRY_ENABLED` is set: the API
  process sends one report a day about the day before (a random
  installation id, version, edition, how the deployment is built, counts of
  governed runs, gateway calls, metered calls, active workspaces and
  principals, and the enabled feature keys) to `TELEMETRY_ENDPOINT`, once
  across replicas. `GET /api/v1/diagnostics/telemetry` shows a tenant admin
  the exact report. See `docs/telemetry.md`.

- Gemini providers can use a native adapter (`adapter_backend: native`) that
  calls the Gemini API directly: chat, streaming, tool calls declared with
  their JSON Schema and returned with their thought signatures, structured
  output, inline `data:` URL images and embeddings. LiteLLM stays the
  default and still serves Gemini's image generation, so a Gemini provider
  no longer depends on LiteLLM for chat, tools or retrieval.

- `SOIT_ROLE=gateway` runs a process that serves only the gateway: `/v1`,
  `/mcp` and its discovery metadata, `/api/v1/tools`, and health and
  metrics, with none of the background work, so the gateway can be scaled
  and exposed apart from the console's API. A process with the default role
  (`all`) runs beside it. `/v1/models` now reads the model list through a
  kernel port, and an import contract keeps the gateway entry points off the
  domain modules.

- The runtime reads a signed Enterprise license. With
  `ENTERPRISE_LICENSE_PATH` and `ENTERPRISE_LICENSE_PUBLIC_KEY_PATH` set, a
  license that verifies (Ed25519, the Enterprise issuer's format) and has not
  expired makes the process Enterprise with the feature keys it grants that
  an installed package defines; an expired, tampered or unreadable one leaves
  it Community and logs why, and a license that lapses while running drops
  it to Community at the daily `license.heartbeat`, which also logs the
  month's metered calls, active principals and API keys. Extension packages
  add their feature registries and mount themselves through the
  `soit.feature_registries` and `soit.extensions` entry points. Diagnostics
  and **Settings › About** show the edition and the license. See
  `docs/editions.md`.

- Image calls take `quality` and price it. `/api/v1/images/generations` and
  `/edits` accept a `quality` (a lowercase word such as `low`, `medium`,
  `high` or `hd`), and `/v1/images/*` now sends one instead of refusing it;
  `auto` and `standard` are still taken unsent. It reaches the provider on
  the routes that carry it (OpenAI, Azure OpenAI and Azure AI, the LiteLLM
  proxy, OpenAI-compatible providers, Xinference, CometAPI and ModelScope
  generations, OpenAI-style edits and Bedrock Nova Canvas edits) and is
  refused with `422` `route_cannot_carry` on the others. A model's
  `pricing_json` can list `image_variants`, prices by quality, size or both;
  the variant a call fits prices it, including a timed-out call and one the
  image job reaper charges, and its cost row names the variant.

- A tool can declare what one call costs in its ToolSpec policy, as
  `"pricing": {"currency": "USD", "call": "0.002"}`. Every successful call
  of it, through `POST /api/v1/tools/{ref}/invoke`, MCP `tools/call`, an
  agent or a workflow, then writes a priced cost row that counts against
  budgets and deducts credits like a model call. Calls that are not charged
  keep an unpriced row whose `pricing_snapshot.reason` says why:
  `tool_pricing_not_declared`, `tool_call_failed` (a failed call is not
  charged), `unsupported_pricing_config` (an MCP server's price SOIT cannot
  read; a plugin ToolSpec with one is refused at install), or
  `tool_pricing_not_resolved` (a workflow calling a tool of an MCP server).
  `"call": "0"` is an explicit free price. Earlier versions refuse a ToolSpec
  with `pricing`, and their plugin loader skips such a tool, so once a
  plugin declares a price, do not roll back past this release.

- An agent's call to a tool of an enabled MCP server now follows the tool's
  policy from the workspace catalog, as a direct call does: its approval
  rule (a tool that requires approval now waits for it when an agent calls
  it) and its declared price. Agents resolved such tools with no policy.

- `POST /api/v1/images/generations` accepts `background` (`transparent`,
  `opaque`) and `output_format` (`png`, `webp`), as the edit endpoint
  already did, and sends them to the provider only when set. A model whose
  `capabilities_json.image` declares `transparent_background: false` refuses
  a transparent request before anything is billed; a model that declares
  nothing is sent both where its route carries them, and refused where it
  does not (see Changed).

- `POST /v1/images/generations` honours OpenAI's `background` and
  `output_format` (`png`, `jpeg`, `webp`), which it ignored, and
  `POST /v1/images/edits` accepts `background: auto` and `output_format:
  jpeg` in its form, which it refused although the OpenAI SDKs send them;
  whether an edit's format reaches the provider depends on its route (see
  Changed). `background: auto` is the provider's default and is not sent; a
  transparent background with `jpeg` output is refused before a run opens.

- A model's `capabilities_json.image.response_format_param` declares whether
  its image endpoints take `response_format`: one value for both, or
  `{"generate": ..., "edit": ...}`, since the constraint is the endpoint's.
  An endpoint declared `false` is sent none, and a caller asking it for `url`
  is refused with `VALIDATION_ERROR` before the provider is called.
  Undeclared, the gpt-image and chatgpt-image families are sent none, and
  any other model is sent it where its LiteLLM route takes it (see Fixed).
  Only those name prefixes decided before, so an endpoint that refuses the
  parameter under
  another name failed at the provider on every call with nothing to
  configure.

### Changed

- The web console moves to React 19.3, React Router 8.4, Vite 8.3, Tailwind
  CSS 4.3.3, Playwright 1.63 and current releases of its other libraries.
  The assistant-ui packages stay at 0.14, where the pinned internals keep a
  failed attachment's retry working, and `@hookform/resolvers` stays at 5.4
  until its optional peers resolve.
- The server moves to SQLAlchemy 2.0.54, pandas 2.3.3, PyYAML 6.0.3, Apprise
  1.13.1, ag-ui-protocol 0.1.22 and Docling 2.123.1. SQLModel stays at 0.0.24,
  since 0.0.4x stores every datetime field as a timezone-enforcing column and
  needs a migration of its own; pymilvus stays at 2.5 to match the Milvus
  2.5 server the compose files run; bcrypt stays at 4.0.1 for passlib; and
  LiteLLM and the OpenAI SDK keep their pins until the image route table is
  checked against a newer LiteLLM.

- A budget hold is released as soon as the call's cost is committed instead
  of lasting a minute, so a busy workspace is no longer refused near its
  limit for calls that already finished. Checking a budget and holding it
  are now one Redis step, so two concurrent callers can no longer both take
  the last slot; a failed call's hold is released when its run ends, and a
  hold that nothing releases lasts the call's timeout and a minute, so a long
  image call keeps its budget held to the end; and while
  Redis is unreachable, holds are kept in the process instead of skipped.

- The content-free runs documentation, README and settings copy now say
  what `metadata_only` capture covers: the run records (runs, steps, step
  metrics, audit, tool calls, trace spans), and so every `/v1`,
  `/api/v1/tools` and `/mcp` call. They also list what keeps content so the
  product works (conversations and their messages, responses and their event
  streams, task results, approval requests, workflow inputs and, until a
  run succeeds, its finished nodes' outputs, image artifacts, and
  attachments, knowledge and memories people add), and what the mode
  changes: a tool call whose tool answered is refused with
  `TOOL_RESULT_WITHHELD` when sent again or reached by a workflow retry or
  redrive, and retries, replays, regression cases and search built on a
  run's text find none. They had said prompts and outputs stay out of
  storage.

- Every unpriced cost row now says why in `pricing_snapshot.reason`:
  `no_price_source` unless its port names the cause, such as
  `pricing_not_configured` for a model with no configured price. And
  `pricing_snapshot.priced` always matches whether the row has an amount; a
  caller's snapshot can no longer mark an unpriced row as priced. An amount
  of `0` with a currency stays an explicit zero price.

- `POST /api/v1/images/generations` and `/edits` now answer `400`
  `VALIDATION_ERROR` to a field they do not take, naming each one in
  `details.errors`, where they answered `201` (`202` with `async`) and
  ignored it; nothing opens a run or bills. A `seed`, `strength`,
  `negative_prompt`, `quality` or `steps` sent to generations, or a
  `quality` or `steps` sent to an edit,
  was dropped while the image was billed as if it had been honoured.
  Generations does not take the first three yet. An OpenAI-shaped body is
  refused for fields such as `user` and `style` too, which `/v1` handles by
  its own rules; the fields each endpoint takes are those in its OpenAPI
  schema.

- `POST /v1/images/generations` and `/edits` now answer `400` naming the
  parameter to a value of an OpenAI image parameter SOIT does not send,
  where they ignored it: `quality`, `style`, `moderation`,
  `output_compression`, `partial_images` and `stream` on generations, and
  `quality`, `input_fidelity`, `output_compression`, `partial_images` and
  `stream` on edits. The image came back and was billed as if the value
  had been applied, and a `stream: true` caller got plain JSON where its SDK
  expected events. Each parameter's OpenAI default, and `quality`
  `standard`, is still accepted and not sent. Fields outside OpenAI's image
  API are still ignored.

- An image option the model's route cannot deliver is refused with `422`
  `MODEL_IMAGE_CAPABILITY_UNAVAILABLE` on `/api/v1/images` and `/v1/images`,
  for an asynchronous job too, before a run opens or anything is admitted
  or billed, where the call answered `201` or `202` while LiteLLM dropped
  it, or failed with `500`. SOIT now records which of `background`,
  `output_format`, `seed`, `strength`, `negative_prompt`, `mask`, `size` and
  more than one image each LiteLLM image route carries, and CI checks the
  record against the requests LiteLLM sends. The `/v1` error names the
  option in `param`; on `/api/v1`, `details` name it in `param` and
  `capability`, with `reason` `route_cannot_carry` and the LiteLLM `route`,
  which is informational. On an OpenAI edit, for example, `seed`,
  `strength`, `negative_prompt` and a `webp` or `jpeg` `output_format` are
  refused. `size` `auto` and `output_format` `png` are accepted and not
  sent where a route has no place for them, and the provider answers in its
  own format. This supersedes, for what a route can carry, the 1.1.0 note that
  only declared traits are enforced: declaring a trait such as
  `supports_seed: true` cannot make a route carry it, and a refusal of a
  declared trait now says `reason` `declared`, and is answered before the
  `202` for an asynchronous job too. A virtual model is judged against the
  target the call would take. docs/gateway.md lists what each route carries.

- An image edit that names no `output_format` is no longer sent `png` on
  `/api/v1/images/edits` or `/v1/images/edits`: the provider answers in its
  default format, the routes that carry a format still answer in PNG, and
  the OpenAPI default is now null. `meta_json.requested_format` is recorded
  only when the caller asked for a format.

### Fixed

- A budget threshold is announced even when the outbox dispatcher runs
  behind. A threshold was judged against the spend when the cost event was
  handled, so costs recorded meanwhile could carry spend past a lower
  threshold before its event was read, and that threshold was never
  announced. Each cost is now judged against the spend as of that cost.

- `/health/ready` answers within about two seconds when the vector store
  cannot be reached, reporting `vector: unavailable`. The Milvus probe used to
  block the event loop for as long as DNS and the connection took, over thirty
  seconds for a host that does not exist, so a compose healthcheck never
  passed and `web`, which waits for a healthy `api`, never started. The probe
  now runs off the event loop and one runs at a time.

- A model server, tool or MCP server on a private or loopback address can be
  reached once its network is listed in `EGRESS_PRIVATE_NETWORKS` (CIDR) and
  the target is allowlisted. Before, every non-public address was refused
  whatever the configuration, even with the egress policy off, so a local
  Ollama or an on-premises model server could not be used although the docs
  said an allowlist entry was enough. The list is empty by default, which
  keeps refusing every non-public address; `0.0.0.0/0` is refused at startup.

- An asynchronous image job (`async: true` on `/api/v1/images/generations`
  or `/edits`) no longer loses its images. Without a `response_format`, or
  with `b64_json` or `url`, the job billed the images and closed its run as
  succeeded while keeping them nowhere the caller could fetch them. An async
  job now returns its images as run artifacts: without a `response_format` it
  means `artifact`, and `b64_json` or `url` with `async` is refused with
  `VALIDATION_ERROR` before a run opens or anything is billed. An artifact
  job that cannot keep every image it was billed for (the provider sent one
  as neither bytes nor a link, or as bytes that do not decode) now fails
  with `IMAGE_UNDELIVERABLE`, its cost kept, instead of succeeding with fewer
  images than it charged: a synchronous call answers `502`, and an async
  job's run records it as its `error_code`. A failed image run on
  `/api/v1/images` now records the failure's SOIT error code, where it has
  one, rather than always `IMAGE_ERROR`.
- An image job that returns run artifacts no longer loses the images a
  provider answers with a hosted URL instead of bytes. Each such image is now
  kept on the run as a JSON link artifact (`meta_json.kind` `image_url`,
  `inspected` `false`), with the URL in the stored object rather than in the
  metadata run listings show, so every billed image has an artifact to
  fetch. The link lives as long as the provider keeps it.
- An image edit's options reach the providers LiteLLM can hand them to. They
  were sent in `extra_body`, which LiteLLM never sends on an image edit, so a
  transparent edit came back opaque and was billed, and a seed reached no
  provider. They now go as plain arguments, and each LiteLLM edit reads the
  ones it knows: OpenAI-style edits read `background` only; Bedrock's
  Stability models read `seed`, `strength`, `negative_prompt` and
  `output_format`; Stability reads the first three and is always asked for
  PNG; Black Forest Labs reads `seed` and `output_format`; Nova Canvas reads
  `seed`. An option the routed edit does not read is now refused (see
  Changed).
- An image edit's mask selects the region the caller drew on a provider
  routed to Stability through `runtime_config_json.litellm_provider`. The
  mask was converted for the provider kind rather than for where LiteLLM
  sends the edit, so an `openai` or `openai_compatible` provider set to
  `stability` sent OpenAI's alpha mask, which Stability reads as all black,
  selecting nothing. The mask now follows the LiteLLM route: OpenAI, Azure,
  Azure AI and LiteLLM proxy routes get the alpha mask (transparent marks the
  edit); Stability, Bedrock's Stability models and Vertex Imagen get SOIT's
  white-is-edit mask. Black Forest Labs' LiteLLM edit carries no mask, so a
  masked edit there is refused (see Changed).
- An image artifact is named and typed after the bytes the provider
  returned (PNG, WebP or JPEG), not after the requested `output_format`. A
  provider that ignored the request no longer leaves PNG bytes labelled
  `image/webp`; `meta_json.requested_format` records what was asked for.
- `size: auto` on `POST /v1/images/generations` and `/edits` works as
  documented. The gateway's capability check read it as a malformed size,
  so the call failed with `Invalid image size: auto` after its run opened.
- Image calls no longer fail with `500` on routes where LiteLLM refuses a
  parameter SOIT always sent. `n` now goes only to routes that take a
  count, so Bedrock's SDXL and SD3 generations, Black Forest Labs edits and
  Vertex AI Gemini edits work without `drop_params`; `response_format` goes
  only where the route takes it, so DashScope, Gemini, OpenRouter, Vertex
  AI, Bedrock, Black Forest Labs, Azure AI and LiteLLM proxy generations
  work without declaring `response_format_param: false`. A model whose
  route LiteLLM cannot generate or edit with at all, or a provider on the
  native adapter, which serves no images, is refused as a missing
  capability (`MODEL_CAPABILITY_UNAVAILABLE`, `reason` `no_litellm_route`
  or `native_adapter`) when its route is chosen, so a virtual model moves
  on to its next target instead of failing.
- An image call that times out is now charged. It recorded no cost, although
  the provider does not cancel the work when SOIT stops waiting and may
  still make and bill every image. It is now charged the images it asked
  for, at its route's per-image price, flagged `usage_estimated` on the
  step and in the cost row's pricing snapshot (whose
  `usage_estimate_basis` is `requested_images`). Before the provider is
  asked, the step now records how many images the call asks for, the
  model asked for and the provider serving it (`requested_images`,
  `model`, `model_ref` and `provider_*` in its metrics), so the charge
  can be told even if the process making the call is lost.
- An image job lost with the process that ran it no longer stays `queued`
  or `running` for good. An image call in progress, asynchronous or not,
  now marks its run alive every `IMAGE_JOB_HEARTBEAT_SECONDS` (30), and the
  image job reaper, off by default and enabled with
  `IMAGE_JOB_REAPER_ENABLED` (set in the shipped compose files and
  `.env.example`), fails a run left unmarked for
  `IMAGE_JOB_ORPHAN_AFTER_SECONDS` (600) with `IMAGE_JOB_INTERRUPTED`. A
  provider call the job left in flight is charged the images it asked for
  as an estimate, at its route's price when the reaper runs, or unpriced
  (`route_not_resolved`) if the route is gone; a job lost before it asked
  the provider is not charged. Its first sweep also fails image runs left
  open by earlier versions, without a charge. During a rolling upgrade,
  enable it only once every replica is upgraded: earlier versions send no
  heartbeat.
- A file download that is JSON is returned as the file. Run artifacts,
  attachments and knowledge documents of type `application/json` were
  wrapped in the API's `{success, code, message, data}` envelope on
  download, so the bytes no longer matched the recorded SHA-256 and a saved
  file held the envelope. Any response sent as a file (`Content-Disposition`)
  is now left as it is.
- A workspace provider whose `connection_config_json` sets no `timeout_ms`
  no longer holds every call to 60 seconds. Its chat calls now get
  `llm_timeout_seconds` (180) and its image calls `llm_image_timeout_seconds`
  (300), timeouts they could never reach: an image model needing more than
  a minute failed with `LLM image request timed out after 60.0 seconds`,
  while the provider may still have made, and billed, the image. A provider
  that sets `timeout_ms` keeps it for every call type. Native Anthropic
  providers follow the same rules; their adapter held every call to 60
  seconds of its own, whatever the provider or the call type allowed. A timed-out chat call
  is retried (`retry_policy.max_retries`, 3 by default), so a hung call on
  such a provider can now take four times 180 seconds before it fails or a
  virtual model moves on; set `timeout_ms` to keep the old bound. A
  `timeout_ms` that is saved must be a positive number of milliseconds; a
  stored value that is not is ignored with a warning instead of failing
  calls. A model test call from the console is held to a minute in all,
  retries included, or to the provider's `timeout_ms` when that is longer,
  and reported as failing past it.
- A streamed chat call that reached the provider is now always charged.
  Before, a `/v1/chat/completions` client that disconnected before the final
  chunk left the model step `running` with no cost, so the call escaped
  credits, budgets and the key's daily token quota; a stream that failed part
  way (an idle timeout, a provider error, an outbound content-safety block)
  recorded no cost either; and a backend that never sends usage was booked
  at zero tokens. SOIT now closes the provider stream, ends the step
  (`canceled` with `STREAM_ABANDONED` when the consumer left first) and
  records a cost from the provider's usage or, when it never came, an
  estimate from the prompt and the text generated, flagged
  `usage_estimated`. An AG-UI interaction canceled mid-stream settles its
  model call the same way, and a whole chat answer refused by outbound
  inspection is charged the usage the provider reported.
- Knowledge retrieval run by an agent's RAG, the `knowledge_query` tool or a
  workflow's retrieve node now hangs under the run it serves
  (`parent_run_id`) and takes its rehearsal flag, so a rehearsal's retrieval
  no longer counts as production usage in Observe and the daily aggregates.
  An agent's retrieval now counts toward the agent run's own cost limit and
  toward agent budgets, which count, enforce and announce thresholds for it.
  A workflow an agent runs through its bindings is still a run of its own
  and does not count toward the agent's budget.
- An agent whose knowledge retrieval meets a spent budget, an empty credit
  balance or a rate limit now ends with that refusal instead of answering
  without its knowledge. Any other refused or failed retrieval is recorded
  on the RAG step with its own code (a policy, a model the API key may not
  use) rather than a generic `rag_retrieval_failed`, and the agent answers
  without that knowledge base. Retrieval now runs under the calling key, so
  a key limited to some models must also allow the embedding and rerank
  models of its agents' knowledge bases.
- A knowledge query refused by a budget, the credit balance, a rate limit or
  a policy now fails with that refusal. It used to answer from keyword
  matching instead, so a caller got weaker results with no sign that a
  limit had stopped the embedding call. Through the API it answers with the
  refusal's status; the `knowledge_query` tool reports it as a failed tool
  result carrying the refusal's message.
- A knowledge query now commits its run and the usage its model calls
  recorded when the run settles, whether it succeeded, failed or was
  canceled. The `knowledge_query` tool and agent RAG run queries on a
  session they never commit, so their priced embedding and rerank costs
  were rolled back and the query run stayed `running`; a query through the
  API lost them the same way when it failed after the embedding call.
- In a workflow an agent runs through its bindings, retrieve nodes that run
  at once (`semantics.concurrency` above 1) now each query knowledge on
  their own node session, as they already did in a workflow run directly.
  They shared the agent's session, so two of them could fail with a
  concurrent-operations error, and one query settling its run could commit
  or roll back what the other node or the agent had staged.
- A function or plugin tool now receives an argument named `query`, `url`,
  `method`, `headers` or `body` when its input schema declares one. The tool
  router treated those names as HTTP envelope keys for every tool that was
  not an HTTP tool, dropping them (or, for `body`, replacing all arguments
  with its value), so the builtin `knowledge_query` tool never received its
  query.
- Errors that describe a caller's mistake, or a state the caller can change,
  answer 4xx instead of 500, so their messages reach callers outside
  development too:
  - 400: `EGRESS_INVALID_TARGET`, `STORAGE_INVALID_KEY`
  - 404: `INDEX_NOT_FOUND`, `NO_CONTENT`, `STORAGE_NOT_FOUND`
  - 409: `AGENT_RUN_CANCELED`, `INVALID_STATUS`, `NO_INDEX`,
    `MODEL_PROVIDER_CREDENTIAL_REQUIRED`,
    `MODEL_PROVIDER_EGRESS_TARGET_REQUIRED`
  - 422: `CRAWLER_INVALID_REDIRECT`, `CRAWLER_TOO_MANY_REDIRECTS`,
    `EGRESS_DNS_FAILED`, `NO_FILE`
- The rate limiter counts every request. It recorded each under its
  timestamp alone, so requests made in the same instant counted as one and a
  burst could pass a limit. A refusal's `retry_after` (and `Retry-After`) now
  says when a slot frees: when the oldest request leaves the window, or, for
  a limit lowered below what the window holds, when enough have left. It
  gave the moment the last one would, so a key's 24-hour quota answered
  close to a day even when a slot freed within the hour.
- A direct tool call sent again with the same `Idempotency-Key` while it
  was still running, under the same `X-Request-Id`, ran the tool a second
  time: the call's lease belonged to the request id the caller chose. Each
  request now holds the call under a lease of its own, and such a repeat is
  refused as in flight (`409`).
- A tool call refused by the member's tool rate limit, the daily tool quota,
  the credit balance or a budget no longer records a failed outcome. The
  tool gateway checked them only after it had claimed the call, so a direct
  call sent again with the same `Idempotency-Key` replayed the refusal as a
  failed call, and an approved call refused as it resumed could never run:
  its key replayed the failure and an MCP client sending the same call again
  opened a new approval. The gateway now checks them before it claims the
  call. A refused new call still answers `429` (or the credit or budget
  refusal) and fails its run, and the same key starts it afresh once the
  limit allows; an approved call goes back to `waiting_approval` and runs
  when sent again, under the same run and approval. An agent or workflow
  tool call refused this way fails as before.
- An approved tool call resumed by two requests at once, with the same
  `Idempotency-Key` on `POST /api/v1/tools/{ref}/invoke` or as the same
  call sent again over MCP `tools/call`, could run the tool twice: the
  second request read the call as still waiting for approval after the
  first had claimed it, and claimed it again. The claim now reads the call
  afresh under its row lock, so the second request is refused as in flight
  (`409`) and leaves the run to the first, and the tool runs once. A resume
  refused by the member's tool limits while another request runs the call
  now leaves the run alone too: it failed the run, so the request running
  the tool could not close it as succeeded.

### Security

- The workflow and run event streams no longer put an exception's text in
  their `error` events. A failure the caller can act on (a missing workflow,
  invalid inputs, a spent budget) keeps its message; any other failure is
  logged with its traceback and the event carries a generic message, the
  error code when there is one, and the request id.

- An image generation through the LiteLLM adapter sent a provider's
  `azure_ad_token`, `extra_headers` and `project` from its `litellm_params`
  as fields of the request body, the Azure AD token in clear: LiteLLM copies
  a keyword it does not know into the body for OpenAI, Azure and the
  providers it treats as OpenAI-compatible, and OpenRouter, DashScope and
  Vertex AI did the same. An Azure generation was sent no `Authorization`
  header, so an AD token could not authenticate it. The adapter now hands
  these settings over in a form LiteLLM never puts in a body: the headers as
  request headers, `organization` and `project` as the `OpenAI-Organization`
  and `OpenAI-Project` headers on routes that speak OpenAI's API, and the AD
  token as a token provider, which LiteLLM turns into the `Authorization`
  header when the provider has no API key. An image edit, which dropped the
  headers, organization and project, now sends them as headers too. A
  generation through LiteLLM's generic image handler for a provider other
  than Gemini or Stability, such as OpenRouter or DashScope, is sent no
  custom headers, since there LiteLLM would copy them into the body.
- An embedding through the LiteLLM adapter sent an OpenAI, Azure or
  OpenAI-compatible provider's `azure_ad_token` and `project` as fields of
  the request body, the Azure AD token in clear beside the `Authorization`
  header it also set. An embedding now hands them over as image calls do,
  and sends the `organization`, which it used to drop, as the
  `OpenAI-Organization` header.
- A tool call whose URL was injected from a secret, such as a webhook URL
  kept as one, put that secret into the evidence of its refusal when egress
  policy refused it, in every capture mode: the `security.egress.blocked`
  audit event, the error's message and details and the failed step's error
  details named the URL's host, and held all of a URL with no host. The
  refusal now cites the secret's reference, `secret:<secret_id>`, in place
  of the URL and names no domain. The policy still decides on the URL's
  real host.
- A call that workspace egress policy allowed but the tool's own
  `policy.egress.allow` refused reported the whole URL it refused, path and
  query included, in the error's details, which the failed step's error
  details and the tool call's audit event carry. That URL arrives with
  secret values already injected, either as the URL itself or rendered into
  the tool's `http.url` template. The refusal now names only the tool; the
  step's recorded arguments still show the URL, or the secret reference it
  came from. The allowlist still decides on the real URL.
- An outbound request refused by egress policy was recorded by its URL's
  origin, except a URL with no host, which was recorded whole. A
  content-free workspace now withholds such a URL as well.
- A content-free workspace's evidence bundle no longer hands out content that
  its rows still hold from before the workspace went content-free, or from
  fields not covered until now: run and step summaries and error text, step
  metrics, audit payloads, tool call metadata and the URLs in
  `governance.json` are withheld in the bundle as a content-free run would
  record them. The rows themselves are unchanged.
- Under content-free capture a failed workflow node's `workflow.node.failed`
  event, which the ledger export carries, no longer holds the error text.
- Under content-free capture the tool call ledger keeps no values either. A
  call's record kept its arguments and result (a large result was written
  to object storage), its error text, and a tool's own metadata was spread
  into the step's metrics, where an MCP tool's output sat; a failed tool
  call's trace span kept the exception text. The record now keeps the
  argument names, whether a result came back and the ids a child run is
  found by, and the span names the failure only. A tool call whose tool
  answered in such a workspace has no result or error text to hand back:
  sent again with the same `Idempotency-Key` it is refused with `409`
  `TOOL_RESULT_WITHHELD`, and a workflow node retried, resumed or
  redriven, or an agent's tool call recovered after a crash, fails at that
  call instead of replaying it. A call that failed before its tool answered
  replays that failure as before.
- Under content-free capture a failed model call's trace span ends as an
  error named by its code or type, without the provider's message, which
  can echo the prompt.
- Under content-free capture a task's status events record only the phase
  and action of its progress, not a copy of the conversation checkpoint a
  task paused for approval keeps, and a finished task no longer keeps that
  checkpoint.
- Content-free runs (`metadata_only`) keep tool content out of the run
  ledger too. A step's tool call metrics (arguments, results, metadata,
  error text) and gateway audit payloads were stored as they came, and an
  audit too large to keep inline was written whole to object storage; tool
  calls through `/api/v1/tools` and `/mcp` left their arguments and results
  there. They now keep their structure, identifiers (run, tool call, child
  workflow run, secret references) and a URL's origin, with every other
  value replaced by its length and a hash; nothing spills to storage.
  What a call handled is withheld whatever its keys are called, so an
  argument named `code` or a result field named `status` is not kept as an
  identifier. Other step metrics keep their counts, timings and the model,
  provider and knowledge base they name, and withhold any other text, such
  as a retrieval's query. Content-safety findings keep their category, not
  text a classifier echoed.
- An API key's calls-per-minute and 24-hour request limits now count the
  tool calls made with it through `POST /api/v1/tools/{ref}/invoke` and
  `/mcp` `tools/call`, which spent neither, lifting a limitation v1.3.0
  documented. Model and tool calls share one budget. Every tool request
  spends the per-minute rate, a poll or a replay with the same
  `Idempotency-Key` included, before anything is recorded; a call spends the
  24-hour quota once, when it starts, and a refusal then fails its run.
  Running a call once approved spends no more of the quota, and a refusal
  by the key's limits never voids an approval. The model calls a tool makes
  on the call's behalf, such as `knowledge_query` embedding its query, spend
  none of the key's request limits again; their tokens count. A refusal is
  `429` with `Retry-After`, and `details.quota` names the limit
  (`per_minute`, `daily_requests`); over MCP it is a tool result whose
  `_meta` carries `ai.soit/retry_after` and `ai.soit/quota` and whose text
  says when to retry. A key that has these limits and also calls tools will
  reach them sooner. Tool calls an agent or a workflow makes inside a run
  still do not count.
- A knowledge query searched whatever index it named. The query checked the
  caller's permission on the knowledge base it named, then searched the
  `index_id` (or, with `strategy: multi_index`, the `index_ids`) it was given
  without checking that the index belonged to that knowledge base. Anyone
  who could query one knowledge base could read another's content, private
  ones included, by naming its index, through the API, the `knowledge_query`
  tool, MCP or an agent. An index of another knowledge base is now refused
  as not found, and retrieval returns only chunks of the knowledge base it
  was asked about.
- The builtin `knowledge_query` tool took the caller's roles from its own
  arguments: the router handed it only the tenant, workspace and user, and
  the tool filled in `workspace_role` and `tenant_role` from whatever the
  call named. A member, an API key or a prompt-injected agent could name
  `Owner` and query knowledge bases their own role could not, private ones
  included. The tool now runs under the caller's whole request context
  (roles, scopes, API key, content capture), and an argument that is not in
  its input schema is refused with `400`, identity arguments such as
  `workspace_id` or `workspace_role` included. Retrieval by the tool and by
  agent RAG is now also attributed to the calling API key, counts toward its
  limits, and follows its content capture setting.
- An unexpected server error no longer puts the exception's text or type in
  the response when `ENVIRONMENT=development`; the traceback stays in the
  server log under the request id, as it already did in production.
- Unless `ENVIRONMENT` is `development`, a server error whose code has no
  HTTP status of its own (it answers 500) no longer carries its message or
  details: some carried the text of the exception they wrapped, from the
  secret store, file storage or a vector database. This includes the lite
  profile, whose default is `local`. The response keeps the error code and
  the request id, and the server log keeps the message and traceback. Errors
  with a status of their own keep their messages.

## [1.3.0] - 2026-09-27

### Added

- The `soit` command line (`cli/`, installable with `uv tool install ./cli`
  or `pipx`): `soit login` checks an API key and stores it for the user
  alone (or reads `SOIT_API_URL` and `SOIT_API_KEY`), `soit run` runs an
  agent's published version, `soit eval` replays regression sets on a
  candidate model and can fail a CI step on regressions (exit 3), and
  `soit export` saves a run's evidence bundle after checking its SHA-256, or
  ledger records for a window. It runs against the real API in the
  compatibility suite, and has its own CI job.
- Model replays: `POST /api/v1/evaluations/model-replays` runs agents'
  regression sets on a candidate model next to the model their published
  versions use, and compares pass rate, average latency and cost, with the
  cases that regressed and those fixed, per agent and dataset and in total.
  Both sides run now, as rehearsals (tools are not called, spend is not
  counted), judged as a publish gate judges them. A replay larger than its
  `max_cases` (at most 200) is refused before anything runs, and a model
  that cannot serve stops it. Replays are kept apart from regression reports
  and never become a publish baseline. Build › Models › Regression replays
  starts one and shows past replays by agent. Migration `20260927190000`
  adds the table. See `docs/model-replays.md`.
- SOIT is an MCP server. `POST /mcp` serves a workspace's tools over the
  streamable HTTP transport, statelessly (JSON answers, no session, no server
  stream), in the `2026-07-28` revision (no handshake: version and
  capabilities in each request's `_meta`, `Mcp-Method` and `Mcp-Name`
  headers checked against the body, `server/discover`, `resultType` and
  cache hints on results, the revision's error codes) and in the earlier ones
  that open with `initialize`.
  Clients connect with a SOIT API key as a bearer token; `tools/list` offers
  the tools the credential may invoke (none to a read-only one, only its
  allowed tools to a limited key), under names MCP clients and model APIs
  accept, and `tools/call` goes through the same governed path as the tools
  API, so each call is a run. A call that needs approval returns an error
  saying so, and the same call once approved runs. A request without a
  working credential gets a `401` challenge naming the endpoint's OAuth 2.1
  protected resource metadata, served at
  `/.well-known/oauth-protected-resource/mcp` (RFC 9728). Browser origins
  other than the endpoint's own are refused unless listed in
  `MCP_ALLOWED_ORIGINS`; `MCP_RESOURCE_URL` and `MCP_AUTHORIZATION_SERVERS`
  set what the metadata says. The production gateway routes `/mcp` and the
  metadata, and sets `MCP_RESOURCE_URL` from `SOIT_PUBLIC_HOSTNAME`.
  Settings › API lists where clients connect, with the Claude Code command.
  Examples for Claude Code, Cursor and the MCP Python SDK are in
  `examples/mcp/`, and the SDK's own client runs against `/mcp` in CI. See
  `docs/mcp.md`.
- Direct tool calls: `POST /api/v1/tools/{ref}/invoke` calls one tool of
  the workspace by reference, with the same API keys and sessions as `/v1`,
  and `GET /api/v1/tools` lists the tools a caller may invoke (built-ins,
  plugin tools, tools of enabled MCP servers) with their argument schemas and
  whether they need approval. A call goes through the tool gateway agents
  use (secret injection, egress policy, rate limits, budgets, audit, cost)
  and is a run with `mode=tool`, `source=gateway`, named in `x-soit-run-id`.
  An `Idempotency-Key` makes a call safe to retry: the same key returns the
  recorded outcome without calling again, and a key reused with another tool
  or other arguments is `409`. A tool that requires approval answers `202`
  with an approval id; once decided, the same call with the same key runs it
  or reports the rejection, and only the approved arguments can run.
  Observe › Runs filters by the `tool` mode. See `docs/gateway.md`.
- API keys can be limited to some tools: `allowed_tools` on
  `POST`/`PATCH /api/v1/api-keys`, and Allowed tools in Settings › API. A
  limited key sees only those tools, and neither direct calls nor runs it
  starts can invoke others (`403`, reason `tool_not_allowed`). Migration
  `20260927180000` adds the column; existing keys allow every tool.
- Run evidence bundles: `GET /api/v1/runs/{run_id}/evidence` returns one
  run's evidence as a zip: the run, its steps, costs and audit events in the
  ledger contract, its tool calls, approvals, citations, content safety
  findings, the policy bundle ids its decisions were made under, and the
  governance matrix, with a manifest and `SHA256SUMS` over every file. The
  bundle keeps no more content than the workspace records, and withholds it
  when the mode cannot be told. It is deterministic, so its digest
  (`X-SOIT-Evidence-SHA256`) identifies the evidence; each download is
  audited as `run.evidence_exported`. The run detail's Evidence bundle button
  downloads it instead of saving the page's JSON. See `docs/ledger.md`.
- Ledger exports: `GET /api/v1/exports/{runs|steps|costs|audit|events}`
  streams one kind of record created in a window of up to 92 days, oldest
  first, as JSON Lines (each line a contract envelope) or CSV (the contract's
  fields as columns), with the contract version in
  `X-SOIT-Ledger-Schema`. Records are read in keyset batches, so a large
  window streams without being held in memory. Exports take a workspace
  owner or admin and are themselves written to the audit ledger
  (`ledger.exported`). The audit export covers every audit event of the
  workspace, in runs or not. In the console, Export on Observe › Runs and
  Govern › Audit downloads the current window as CSV.
- A ledger contract, `kernel/specs/v1/ledger_spec.schema.json` (version
  1.0): the one shape in which runs, run steps, cost entries, audit entries
  and outbox events leave SOIT, each record wrapped with the contract version
  it was written in. Timestamps are UTC with a `Z`, amounts are decimal
  strings, and outbox delivery state stays inside. A contract test fails when
  a ledger table gains a column the contract does not account for.
- Tenant-wide knowledge sharing. A knowledge base with `tenant` visibility,
  which only a workspace owner or admin may set, is readable from every other
  workspace of the tenant: `GET /api/v1/knowledge/shared` lists what other
  workspaces share, and it can be opened, its documents listed and queried
  there, never changed. A read runs in the owning workspace as a Viewer, or
  as a Dev for members who may run retrieval at home, so the run it records
  and its audit land with the data's owners. Build › Knowledge has a Shared
  with us tab that queries them. Until now `tenant` behaved as `workspace`.
- A workspace can set what the built-in content safety rules do with
  personal data entering the runtime (prompts, retrieved text) and leaving it
  (model answers, tool arguments), apart from the deployment's
  `CONTENT_SAFETY_PII_ACTION`: `observe`, `redact` or `block`, per direction
  (`pii_action_inbound`, `pii_action_outbound` on
  `PATCH /api/v1/workspaces/{id}`, and Settings › Security in the console).
  Null follows the deployment, which the workspace reports as
  `pii_action_default`. Workspace owners and admins may handle personal data
  more strictly than the deployment; handling it more loosely takes a tenant
  admin. Credentials keep the deployment's action, and the override applies
  to the built-in provider, not to an external classifier. Migration
  `20260927170000` adds the columns; existing workspaces follow the
  deployment.

### Fixed

- Agents and workflows can call the tools of MCP servers again: the tool
  gateway now hands MCP tools the session they resolve their server with,
  where they failed with "MCP tool invocation requires db and ctx".
- A tool step that fails records what the tool raised instead of the retry
  wrapper around it (`RetryError[...]`).
- The API builds its service container at startup, so workspace content
  capture and PII actions are registered before the first request instead of
  falling back to defaults until something else touched the container.
- The API names `Content-Disposition`, `X-SOIT-Ledger-Schema` and
  `X-SOIT-Run-Id` in `Access-Control-Expose-Headers`, so a browser on
  another origin can read a download's file name and a gateway call's run.
- Querying a knowledge base whose index is missing or not ready answers 409
  with what is missing instead of a 500.

## [1.2.0] - 2026-09-27

### Added

- Ollama is a first-class provider. Syncing its catalog lists the server's
  models from `/api/tags` with context length and capabilities (chat,
  embeddings, tools, vision) from `/api/show`, so a model that supports tools
  is offered for tool calls and an embedding model is typed as one. The
  healthcheck probes `/api/version`, chat and embedding tests go through the
  server's OpenAI-compatible `/v1`, and the native adapter backend can call
  that `/v1` too. The base URL may be the server root or its `/v1` address;
  no credential is needed, and one is sent as a bearer token for a server
  behind an authenticating proxy. The provider dialog reminds operators to
  allow the address for egress.
- Gateway examples for curl, the OpenAI Python and Node SDKs, LangChain and
  the OpenAI Agents SDK (`examples/gateway/`), and a compatibility suite that
  drives the OpenAI Python SDK against `/v1` in CI (`server/tests/compat`):
  completions, streams, tool calls, structured output, base64 embeddings,
  model listing, image generation and edits, and error classes.
- Console: Settings › Notifications lists the workspace's team channels with
  the alerts each receives, and lets owners and admins add, test and delete
  them; other members are told who manages them. The budget row now switches
  the member's own budget and credit alerts (the `alert` category) instead of
  showing inert checkboxes, and a category a stored preference predates reads
  as on, as the server treats it.
- Console: Build › Models has a Virtual models tab that lists each
  `vmodel:` name with its targets in failover order, and creates, edits,
  disables and deletes them. Targets are picked from the model library or
  typed as a `model:` ref, and reordered in place; the slug callers use stays
  fixed.
- Console: Govern › Budgets lists every budget with its spend in the current
  period against the limit, its forecast, when it resets and what happens at
  the limit, flags the ones at risk, spent or on course to overrun, and
  creates, edits, disables and deletes them. A budget for one key, member,
  service principal or agent names it. `GET /api/v1/billing/budgets/statuses`
  returns every budget's status in one call.
- Console: Settings › API shows what bounds each key and edits its limits
  (calls per minute and per 24 hours, tokens per day, allowed addresses and
  models, and whether its runs record content), sets them when a key is
  created, and issues keys to service principals. The same page lists the
  workspace's service principals with their role, owner and active keys, and
  creates, disables and deletes them. Settings › Security switches the
  workspace between recording run content and metadata only.
- Runs report the entry they came through and the key that started them
  (`source`, `api_key_id`), and the run list (`GET /api/v1/runs`), its CSV
  export and every cost breakdown under `/api/v1/runs/costs` filter by both,
  so gateway traffic and its spend can be read on their own or per key. In
  the console, Observe › Runs has an Entry filter and a key filter that
  Settings › API links each key to, and the cost overview follows them. The
  Observe dashboard's recent runs include gateway embedding and image calls
  alongside chat.
- Workspace notification endpoints: team channels and webhooks that receive
  a workspace's alerts in the categories they subscribe to (`alert` for
  budgets and credit, `task` for failed runs), whoever is on the team
  (`/api/v1/notifications/workspace-endpoints`, workspace owners and admins,
  migration `20260927160000`). Budget thresholds now notify workspace owners
  and admins, and credit and budget alerts, like failed runs, reach members'
  own email and webhook endpoints as their delivery preferences allow instead
  of only the in-app inbox. The preference check and delivery staging are one
  shared step for every alert.
- Budgets: spending limits for a workspace, an API key, a user or service
  principal, or an agent, per UTC day or month, in one currency
  (`/api/v1/billing/budgets`, migration `20260927150000`). Spend is read from
  the daily aggregates for completed days and from the cost ledger for today,
  and `GET /api/v1/billing/budgets/{id}/status` reports spent, remaining,
  percent and a forecast to the end of the period. A hard-stop budget refuses
  model and tool calls once spent, with a 402 `BUDGET_EXHAUSTED` that names
  the budget, what it spent and when it resets, and writes the refusal to the
  audit ledger; admitted calls hold a short reservation of the average call
  cost, so concurrent callers overshoot a limit by about one call at most.
  Crossing a threshold (50, 80 and 100 percent by default) publishes one
  `billing.budget.threshold_reached` event per budget, period and threshold.
  Workspace owners and admins manage budgets. Tool calls now pass the same
  credit and budget checks as model calls.
- Daily usage aggregates. Runs record the entry they came through
  (`source`: `platform` or `gateway`) and the API key that started them, and
  a new `usage_daily_aggregates` table sums metered calls, tokens and priced
  amount per UTC day, source, user or service principal, key, provider, model
  and operation (migration `20260927140000`). A `cost.recorded` consumer adds
  each usage fact as it arrives, exactly once; a reconciler in the outbox
  dispatcher processes rebuilds each finished day from the cost ledger
  (`USAGE_RECONCILE_INTERVAL_SECONDS`), and the two never count a fact twice.
  Rehearsal runs are kept apart as source `rehearsal`. The run trace export
  carries `source` and `api_key_id`.
- Service principals: non-human callers of a workspace, such as a pipeline
  or a partner system, each with a human owner and a workspace role
  (`/api/v1/service-principals`, migration `20260927130000`). A workspace
  owner or admin creates them and issues them API keys (`principal_id` on
  `POST /api/v1/api-keys`). A key issued to a principal authenticates as the
  principal, so runs, costs and audit are attributed to it; it acts only in
  its own workspace, with the lower of its role and its owner's current role,
  and stops working when the principal is disabled or the owner leaves.
- Content-free runs. A workspace's `content_capture` can be `metadata_only`
  (`PATCH /api/v1/workspaces/{id}`), and an API key can ask for it on its own
  calls. Run and step summaries, output previews and error text are then
  stored as a length and a SHA-256 prefix instead of the text; statuses,
  error codes, tokens, costs and timings are recorded as before, and callers
  still get their answers. A key can tighten its workspace's mode but not
  loosen it, a workspace admin may switch a workspace to `metadata_only`, and
  only a tenant admin may switch it back. Work a worker starts on its own
  reads the workspace setting, and withholds content if it cannot. Migration
  `20260927120000` adds the columns; existing workspaces keep content.
- Virtual models: a workspace name, called as `vmodel:{slug}`, for an
  ordered list of up to eight `model:` refs
  (`/api/v1/modelhub/virtual-models`, migration `20260927110000`). A call
  tries the targets in turn: an unavailable target (disabled, removed, or
  missing a capability the call needs) is skipped, and a call that fails with
  a timeout, 408, 409, 429, a 5xx or a lost connection moves to the next
  target once that target's own retries are spent. An invalid request or a
  policy refusal is not repeated elsewhere, a stream moves on only before its
  first chunk, and an image call is never repeated on another provider
  because the failed one may have been billed. Each attempt is recorded on
  the run step, and cost is attributed to the provider that answered.
  `/v1/models` lists active virtual models, and an API key's model list can
  name them.
- API keys carry their own limits: model calls per minute, calls per 24
  hours, tokens per UTC day, an IP allowlist and the model refs they may
  call. They apply on top of the member's own limits, and a null means no
  limit of that kind. The key's owner or a workspace admin sets them when the
  key is created or with `PATCH /api/v1/api-keys/{key_id}`, and rotation keeps
  them. A call over a rate or quota answers 429 with `Retry-After`; a call
  from another address or to another model answers 403, and `/v1/models`
  lists only the models the key may call. `TRUSTED_PROXIES` names the proxies
  whose `X-Forwarded-For` is believed, so an allowlist sees the real client
  rather than an address the client wrote. Migration `20260927100000` adds
  the columns; existing keys keep working unchanged.
- An OpenAI-compatible gateway under `/v1`: `POST /v1/chat/completions`
  (whole or streamed, with tools, images and structured output),
  `GET /v1/models`, `POST /v1/embeddings`, `POST /v1/images/generations` and
  `POST /v1/images/edits` (multipart; the mask's transparent pixels mark the
  region to edit, as in OpenAI's API, and are converted to SOIT's
  white-is-edit convention). Image sizes outside 64-4096 pixels are refused
  before the call is billed.
  An OpenAI SDK pointed at SOIT with a SOIT API key works unchanged. Every
  call is a governed run (`mode=gateway`, subject the API key or the user)
  that passes the same rate limits, quotas, credit checks, content safety and
  cost recording as SOIT's own agents, and the run id comes back in the
  `x-soit-run-id` header. A refusal before a stream starts answers with its
  own status code, a failure mid-stream ends the stream with an OpenAI error
  event, and a stream the client abandons fails its run with
  `CLIENT_DISCONNECTED`. `/v1/models` lists the workspace's active models by
  the ref a call names. Only `n=1` is accepted, so each choice stays one
  governed call. The production reference routes `/v1` through its TLS
  gateway unbuffered and passes `TRUSTED_PROXIES` to the API.
- Anthropic models call tools natively. The adapter refused any request with
  tools; it now offers them under provider-safe names, sends assistant tool
  calls as `tool_use` blocks and tool results as `tool_result` blocks (merging
  consecutive turns so roles alternate), translates `tool_choice`
  (`auto`, `required`, `none` or a named tool), and streams tool input as
  `input_json_delta` fragments assembled into complete calls. The Anthropic
  capability preset now reports `tools`. Tool-name aliasing moved to one
  module shared with the OpenAI adapter.
- Chat messages can show images beside their text (`ChatMessage.images`, by
  URL or `data:` URL). The OpenAI Chat Completions, OpenAI Responses and
  LiteLLM adapters send them as image parts and the Anthropic adapter as image
  blocks; content safety still inspects the text and keeps the images when it
  rewrites it, and context-window trimming keeps them too.
- The OpenAI adapter sends `response_format`, `stop` and `seed` to Chat
  Completions, and a forced tool choice names the tool by the alias it was
  offered under. On the Responses API (official GPT-5.5 models) structured
  output travels as `text.format` and a forced tool choice in Responses form;
  `stop` is refused there because Responses cannot honour it, and a seed,
  best effort in Chat Completions, is not sent.

### Fixed

- Work started with an API key can be stored and resumed. Durable
  interactions (the Responses API, agent and workflow streams) store the
  caller's context in a JSON column, and a context authenticated by an API
  key carries the key's scopes as a set, which could not be encoded: every
  such request failed with a server error. Contexts are now written and read
  back through one JSON form, and fields a newer release adds are ignored by
  an older worker during a rollout.
- Streamed chat is inspected by content safety like a whole reply. The
  prompt was sent to the model uninspected and the streamed text reached the
  client unchecked, so a credential in either direction passed through. The
  prompt is now inspected before the stream opens, and the output is released
  a sentence at a time after inspection: a redaction replaces the text before
  the client sees it, and a refusal ends the stream. Findings are recorded on
  the run step as they are for a whole reply.
- A streamed Anthropic call reports its prompt tokens. The stream's
  `message_start` usage was ignored, so streamed calls recorded zero input
  tokens and were priced on output alone. Prompt-cache writes and reads now
  count as input on both the streamed and the whole-reply path.
- Rate limiters share one Redis connection pool per event loop. The policy
  gateways are built per request, and each opened a pool of its own for its
  limit checks that was never closed, so a busy API held sockets for every
  recent model call.
- Local file storage uses the absolute root in `STORAGE_URL` on Linux and
  macOS. The root lost its leading slash and was resolved under the process
  working directory, so `file:///data/storage` became `./data/storage`: the
  lite profile's API never turned ready because it could not create that
  directory, and the default development store nested itself under the
  server directory. Files an earlier version wrote there must be moved to the
  configured root.

### Changed

- An API key is accepted as `Authorization: Bearer sk_...` as well as in
  `X-API-Key`, which is how OpenAI SDKs and most HTTP clients send one. The
  request context records which key authenticated a call, for per-key limits
  and attribution, and a key's `last_used_at` is written at most once a
  minute instead of on every request.
- A call refused by a rate limit or a daily quota answers 429 with a
  `Retry-After` header and the code `RATE_LIMIT_EXCEEDED`; it was a 403
  `FORBIDDEN`, which clients could not tell apart from a permission refusal
  and so never retried.
- Routes under `/v1` answer errors in the OpenAI shape
  (`{"error": {"message", "type", "param", "code"}}`) and without the SOIT
  envelope, ready for the OpenAI-compatible entry point. Routes under
  `/api/v1` are unchanged.

## [1.1.0] - 2026-09-26

### Added

- A lite profile, `docker/docker-compose.lite.yml`, runs every feature in
  five long-running containers with no `.env`: PostgreSQL with pgvector,
  Redis, the API (which also runs the chat interaction worker), the web UI,
  and one worker that runs knowledge ingest, the outbox dispatcher and the
  scheduler (`scripts/combined_worker.py`). Files live on a local volume, and
  a new `SECRETS_BACKEND=sealed` keeps secret values in PostgreSQL sealed with
  a key derived from `SECRET_KEY`, so they survive restarts without Vault
  (migration `20260926110000` adds the table). It is an evaluation profile:
  the settings refuse pgvector and sealed secrets in production. The README
  quick start leads with it, and CI starts it and runs `docker/lite-smoke.sh`,
  which stores a secret, restarts the API and checks the secret still
  resolves.

- The quickstart Compose stack is split into `docker/docker-compose.infra.yml`
  (PostgreSQL, Redis, MinIO, Milvus, Vault) and `docker/docker-compose.app.yml`
  (migrations, API, web and workers), so an operator who already runs some of
  that infrastructure starts only what is missing. `docker/docker-compose.yml`
  includes both and keeps the `soit` project name, volumes and commands, so an
  existing quickstart is unaffected. Docker Compose v2.24 or later is required,
  as the optional `env_file` entries already did.
- `migrate` waits up to `DATABASE_WAIT_SECONDS` (default 60) for the database
  to accept connections before running Alembic, and reports a database that
  never answers in one line.

- The durable chat interaction worker can run as its own process
  (`scripts/response_interaction_worker.py`, the `response-worker` service in
  the production compose file). One claim loop feeds up to
  `RESPONSE_INTERACTION_WORKER_CONCURRENCY` executions; the API only enqueues
  and tails when `RESPONSE_INTERACTION_WORKER_IN_API=false`.
- Worker metrics for capacity decisions: `soit_interaction_queue_wait_seconds`,
  `soit_interactions_in_flight`, `soit_interaction_execution_seconds` and
  `soit_interaction_claims_total`.
- `scripts/load_baseline.py --mode worker` measures the production shape
  (claim, worker execution, SSE tail) and reports queue wait.
- List endpoints can report how many rows match the filters, not just the page
  they returned. `with_total=true` on runs, run steps, run audits and tasks adds
  a `total` to the response. It is opt-in because the count costs a query, and
  its absence means the count was not requested rather than that nothing
  matched.
- Run audits and tasks accept a `since`/`until` creation window, so a caller can
  ask for "the last 24 hours" instead of paging through history. Runs, run steps
  and cost summaries keep their existing `started_after`/`started_before`.
- `GET /runs/summary/window` reports what a workspace did inside one window:
  run volume, outcome counts, pass rate and money spent, all counted rather than
  derived from a page of runs. The pass rate is absent until something settles,
  because zero would read as "everything failed".
- The run cost summary now carries `charges` — amounts by currency under the
  same filters — so "what did this agent cost today" is one question instead of
  two that can disagree.
- The task workbench summary reports queue depth and how long the oldest
  waiting task has waited.
- Outbound requests the egress policy refuses are now recorded in the audit
  ledger, and `GET /security/egress/blocks` reports them for a window with the
  refusals behind the count. This is distinct from `/security/egress/audits`,
  which records changes to the policy rather than the requests it stopped.
- Resolving a secret is recorded in the audit ledger — that it happened, never
  what it resolved to — and `GET /secrets/resolutions/summary` counts those
  resolutions for a window.
- `GET /runs/tools/invocations` counts governed tool invocations per tool from
  the cost ledger, busiest first.
- `GET /knowledge/{id}/retrieval/summary` reports retrieval quality for a
  window — hit rate against a stated score threshold, and how many queries
  returned nothing. It reads the retrieval steps each query already writes, so
  no query text is stored to produce it.
- Plugin responses carry a `risk_level` with the declared scopes behind it, and
  `update_available` when an installation is pinned behind the published
  version. Both are derived from what the plugin declares and what is
  installed, so neither can drift from the record it describes.
- `GET /resource-grants` can be asked for a whole workspace: `resource_type` and
  `resource_id` are optional, and omitting the id lists every grant in scope.
  The access surface previously had to fan out one request per object.
- Sign-ins are now sessions a person can see and end. `GET /me/sessions` lists
  them with device, address and last activity; `DELETE /me/sessions/{id}` ends
  one and `POST /me/sessions/revoke-all` ends the rest. Access tokens name their
  session, so ending one stops its token immediately rather than whenever the
  token happens to expire.
- `POST /refresh` exchanges a refresh token for a new access token. Refresh
  tokens rotate on every use, and presenting a spent one is treated as a replay:
  the session ends. The console renews silently, so an expiry mid-session is no
  longer something the user sees.
- Workspace member listings report `last_active_at`, derived from the member's
  own sessions.
- `GET /me/workspaces` lists the workspaces the caller belongs to, so a
  workspace can be switched without signing out. Listing every workspace in a
  tenant stays an administrative question needing admin rights.
- Saved views and pinned objects are stored per user, per workspace:
  `/me/views` and `/me/pins`. Saving a view over an existing name replaces it,
  and only one view per screen can be the default.
- Two-factor authentication, by TOTP. `/me/mfa/setup` starts enrolment,
  `/me/mfa/confirm` activates it once a code proves the authenticator holds the
  secret, and returns ten single-use recovery codes. Once active, a password no
  longer signs in on its own: `POST /login` answers with a short-lived challenge
  and `POST /login/mfa` completes it. The challenge token authorizes nothing
  else. Turning it off requires the password.
- A workspace can require a second factor (`require_mfa`). Members without one
  are refused access to that workspace with a distinguishable reason, so they
  can be sent to enrol rather than shown an error they cannot act on.
- Workspace member listings report `mfa_enabled`.
- Schedules. A workspace can run an agent or a workflow on a cron expression,
  in a stated time zone, through `/api/v1/schedules`. Firing hands the work to
  the same durable path the API uses, so a scheduled run is an ordinary run —
  same ledger, same evidence, same recovery — and carries the schedule that
  started it. An expression that cannot fire is refused on save, and the
  endpoint can preview the next few firings before anything is stored.
- A missed occurrence is skipped by default: a scheduler down for a day would
  otherwise wake and fire twenty-four hourly jobs at once. `catch_up` opts a
  schedule into running late, one occurrence per pass.
- `SCHEDULE_WORKER_ENABLED` runs the scheduler. It ships as its own container
  in both compose profiles, for the reason the outbox dispatcher does; several
  replicas may run it, and the claim ensures each occurrence fires once.
- The instance can send its own mail (`SYSTEM_MAIL_ENABLED`,
  `SYSTEM_MAIL_URL`), which unlocks three flows that previously had nothing
  behind them. `GET /auth/capabilities` reports whether it can, so the console
  offers a reset or an email invitation only where one would actually arrive.
- Password reset: `POST /auth/password-reset` mails a single-use link that
  expires in 30 minutes, and `POST /auth/password-reset/confirm` sets the new
  password and ends every other session. The request answers the same way for
  an unknown address, so the form cannot be used to find out who has an
  account, and asking again retires the earlier link.
- Members can be invited by email address rather than by user id:
  `/workspaces/{id}/invitations`. An invitation names one address and is
  refused for anyone else, so a forwarded link cannot move the membership.
  Withdrawing one stops its link immediately.
- Address confirmation: `POST /me/email-verification` mails a link, and
  `/auth/email-verification/confirm` records when it was confirmed.
- A failed run now reaches the notification centre, not just Observe. It goes
  to the members who can act on it, respects the recipient's category
  preference, and stays quiet for rehearsal runs.
- An account can be closed on request. `/me/deletion-request` records the ask
  with a withdrawal period (`ACCOUNT_DELETION_GRACE_DAYS`, default 7); closing
  ends sessions, revokes API keys, drops the second factor and deactivates the
  user. Runs, audits and approvals are untouched — they record who authorised
  what. The last owner of a tenant is refused: ownership has to be handed over
  first. `ACCOUNT_DELETION_SWEEPER_ENABLED` closes due requests without an
  operator clicking, and is on in the production profile.
- Governance policy is versioned. Every save of a workspace's or tenant's
  egress rules and usage limits appends a revision carrying the whole policy,
  `GET /security/policies/revisions` reads that history,
  `/security/policies/revisions/diff` reports what one save changed, and
  `/security/policies/revisions/{id}/rollback` puts an earlier one back by
  appending it rather than rewinding the record.
- A policy has a stable identifier derived from its content, read from
  `GET /security/policies/bundle` and shown in the console. Identical rules
  always produce the same identifier and reordering a rule list produces no new
  one, so it can be cited. Outbound requests the policy refuses now record the
  tenant and workspace identifiers they were refused by, so a refusal stays
  readable after the rules have moved on.
- A tool call that stops for approval is now recorded, not only raised. The
  request is written to the governance ledger before the run suspends, so a
  task waiting for a decision can be opened, read and answered by somebody who
  was not watching the stream it was raised on, and the decision that closed it
  is recorded against the call it belongs to. Rehearsal runs never queue a
  person for a decision.
- An agent draft carries a review state and the time it has been waiting.
  `POST /agents/{id}/versions/{version_id}/review` sends a draft for review or
  answers one, and `GET /agents/drafts/awaiting-review` lists what the
  workspace is waiting on, oldest wait first. It is a state on the draft, not a
  review ticket: what a team needs first is to tell work in progress apart from
  work waiting on somebody.
- The audit ledger can be asked a question. `GET /runs/audits` takes
  `actor_user_id`, `resource_type`, `resource_id` and `outcome` alongside the
  existing window, entries now carry who acted and what they touched rather
  than only the gateway and the run, and the console's audit log filters on
  those instead of eyeballing one page. The entry count reports what matched
  the filters, not how many rows fit on the page.
- Content safety ships with a provider instead of only a port. A deterministic
  in-process rule provider inspects what goes to a model and what comes back
  for credentials (private keys, cloud and provider tokens, JWTs) and for
  personal identifiers (email, phone, card numbers validated by checksum,
  national ids). Credentials are redacted by default because a key in a prompt
  is never wanted; personal data is recorded rather than rewritten, because
  silently altering real work is worse than reporting it. Findings go into run
  evidence, never the matched text. `CONTENT_SAFETY_PROVIDER=http` still sends
  content to a classifier a deployment operates, which remains the only way to
  judge tone, intent or confidentiality.
- Three regression sets ship instead of one, covering grounded answering,
  ticket operations and the full customer-support path, and the deterministic
  runner takes each case's expected answer from the case rather than knowing
  it. A suite that covers one scenario is a demo.
- The agent publish tab shows the last ten runs of the release gate: pass rate,
  what regressed against the baseline, what was fixed, and whether the gate
  blocked. An agent with no report says so rather than showing an empty chart.
- The Agents workbench review tab reads the drafts the workspace is waiting on
  and answers them in place, instead of showing a fixture. The console now
  reports its own version on the About pane, stamped at build time.
- `MILVUS_MODE=lite` runs the vector store as embedded Milvus Lite against a
  local file, so knowledge and retrieval can be debugged without the Milvus,
  etcd and MinIO containers. It is a development switch: one process owns the
  file, the index is `FLAT` rather than `IVF_FLAT`, there is no Windows build,
  and production startup refuses it.
- `VECTOR_BACKEND=pgvector` keeps each collection as a table in PostgreSQL, so
  local development can reuse the database it already runs instead of standing
  up Milvus. Scores match Milvus for the same metric; the index is HNSW, and
  vectors wider than 2000 dimensions go unindexed because pgvector will not
  index them. Production startup requires the `milvus` backend.
- `POST /images/edits` edits an existing image under a text instruction, in the
  three shapes that are one provider call: inpainting (image and mask),
  outpainting (a pre-expanded canvas whose new margin is masked), and reference
  editing (image, no mask). It runs the same governance chain as generation —
  one rate limit, one daily quota, one credit check, one trace step, one cost
  row — and appears in the ledger as `edit_image`, so an edit is told apart from
  a generation without a second mechanism existing.
- The mask convention is fixed at the API boundary and published with every
  response as `mask_convention`. White marks the region to edit. The two
  conventions in use are exact opposites, and guessing wrong does not degrade an
  edit, it inverts it: adapters convert per provider so one mask means one thing
  on every route.
- Image models can declare what they will actually accept — `mask`,
  `transparent_background`, `max_dimension`, `supports_seed` — and a request
  against a trait the model has ruled out is refused with one SOIT error code
  before the provider is called and before anything is billed. Only declared
  traits are enforced; a model that never stated one is routed as before.
- Image generation and editing accept `async=true`, returning a run id
  immediately and finishing the work in the background, and
  `response_format=artifact`, writing results into governed run storage. Four
  2048px images are 10-16 MB of base64 in one response body, which a gateway
  cuts before the provider has finished.
- Generated and edited images are inspected by the content safety port before
  they are stored or returned, so a refused image never becomes a durable
  artifact. A deployment whose classifier reads only text records that fact
  rather than an all-clear: the evidence distinguishes "inspected and clean"
  from "never inspected".

### Changed

- An agent turn loads its conversation branch from the head down to a
  window (`THREAD_HISTORY_MAX_MESSAGES`, default 200; a request's
  `context_window_messages` or a thread's `max_history_messages` narrows
  it) instead of listing the whole ledger twice. On an 800-turn thread a
  turn dropped from about 245 ms to about 105 ms; conversations longer
  than the window keep their newest messages in context.
- The backend runs on Python 3.12 (`requires-python` admits 3.11 and 3.12;
  the image, CI and `.python-version` use 3.12).
- The web console requires Node.js 22.22 or later, the floor React Router
  8 declares; CI, `web/.nvmrc` and the web image all run Node 24.
- New knowledge bases default to `workspace` visibility, and migration
  `20260926100000` sets every existing `private` knowledge base to
  `workspace`, which keeps the access members had while visibility was not
  enforced. Mark a knowledge base `private` to limit it.
- JSON columns and API responses are encoded with orjson; log records are
  written from a listener thread (`LOG_ASYNC=false` restores synchronous
  writes).
- The Redis event bus publishes keyed events on `<channel>:<key>` in addition
  to the base channel, so a process only receives the conversations it tails.
  Anything subscribed to the base channel still sees every event.
- A worker learns of new work from an `interaction.claimed` bus event instead
  of waiting out `RESPONSE_INTERACTION_WORKER_POLL_INTERVAL`; polling stays as
  the fallback.
- Agent response verification is now opt-in. The verifier is a second model
  call on every turn, so a published version that wants it sets
  `policies.verify: true` (or a caller passes `verify: true`); versions
  that do not say answer with one call. Previously every turn was verified
  unless the version turned it off.
- Image cost snapshots record the shape of the request — `size`, `quality`,
  `steps` — alongside the count. The rate is still per image; without the shape
  the images column could not explain itself, because four 4096px images and
  four 256px images bill identically.
- Model capability refusals answer 4xx instead of 500. A model that cannot serve
  the requested capability is a fact about the request, not a server fault.
- License documentation clarified: the usage-condition wording previously
  stated in the README (multi-tenant hosting, frontend branding) was
  removed; SOIT Community is licensed under the Apache License 2.0.
- The web container image moved from Node 20 to the Node 24 LTS line.
- Authentication failures from context resolution now carry their code and
  details instead of being flattened to a bare message, because some refusals
  name something the client must do about them.
- `ACCESS_TOKEN_EXPIRE_MINUTES` drops from 480 to 30. It is no longer the
  session length — clients renew against `/refresh` — so it now means the worst
  case delay before a revoked session stops working. `REFRESH_TOKEN_EXPIRE_DAYS`
  (default 14) is the session length.
- Python runtime dependencies refreshed across the lockfile (42 packages,
  minor/patch), verified by the full backend suite, pip-audit, ruff, and
  pyright.
- Console theme reworked onto the SOIT brand palette: the primary colour is
  now Signal Blue with Governance Teal as the contrast accent, in both light
  and dark mode.
- Chart series colours no longer reuse green, amber, or red, so a chart is
  never mistaken for a status readout.
- Informational badges moved to a neutral slate so they stay distinguishable
  from the blue brand affordances.
- Console feature views moved off the default Tailwind palette onto design
  tokens, so status, identity, and brand colours are now consistent across
  every screen.
- Workflow node types, model providers, knowledge types, and metric tiles use a
  dedicated categorical palette instead of borrowing status hues.
- The auxiliary accent moved from teal onto the quiet end of the blue ramp,
  because teal sat close enough to success green to be confusable on span lines
  and status dots.

### Fixed

- The `local-embedding` extra moves to torch 2.13.0 and torchvision 0.28.0,
  past the torch advisories that affect every release up to 2.12.1, and
  drops the torchaudio pin nothing imports. The pin was also what held torch
  at 2.6.0: it stopped Dependabot's security update from resolving.
- The quickstart API runs the durable interaction worker
  (`RESPONSE_INTERACTION_WORKER_ENABLED=true`). Without it, queued
  interactions such as task retries and approval resumes were accepted and
  never executed.
- Testing a secret fails when its value is missing from the store. Stores
  that cannot find a value answer with an empty string, which the test used
  to report as a successful resolution.
- Deciding an agent run's approvals anywhere other than the chat (the
  approvals page, the task page, the API) now finishes the run. The approval
  consumer used to mark the task running and stop there, so a run whose chat
  client had gone away stayed running forever. Once every approval the run
  waits on is decided, the consumer queues a resume that carries the
  decisions for the durable interaction worker, on the same run, task and
  response; a rejection resumes it too, and the agent records the refused
  tool call and finishes its turn. A checkpoint a chat client is already
  resuming is left to that client.
- Knowledge visibility is enforced. A `private` knowledge base is reachable
  only by its creator, workspace owners and admins, and members holding a
  resource grant on it: listings, the knowledge workbench, global search and
  the agent builder's knowledge catalog leave it out for everyone else, and
  reading, querying or editing it directly returns 403. The field was stored
  but never checked, so every member could reach every knowledge base. Only
  the creator or a workspace owner or admin can change a knowledge base's
  visibility, and the retrieval summary now checks access like every other
  knowledge route.
- Creating a knowledge base with the console's second visibility choice
  failed: it sent `restricted`, a value the API rejects. The choices are now
  `workspace` and `private`, and the settings page can change visibility.
- A workflow version's `spec.limits` are enforced: `timeout_ms` bounds the
  run's wall clock and cancels the node in flight, `max_steps` caps the nodes
  started, `budget` stops the run once its recorded cost in
  `budget_currency` reaches the budget, and `max_tool_calls` caps tool calls.
  The limits were compiled into the plan but never read. A stopped run fails
  with the limit as its error code (`time_budget_exceeded`, `max_steps`,
  `cost_budget_exceeded`, `tool_budget_exceeded`), matching the agent loop.
- Concurrent credit deductions for one workspace book serially under a
  PostgreSQL advisory lock that grants share, so a threshold crossed by two
  overlapping deductions publishes exactly one low or exhausted alert instead
  of two or none. PostgreSQL contracts cover redelivery, repeated pricing of
  one cost entry, parallel sums and threshold races, and the credit API now
  has entrypoint tests for owner-only grants.
- On a PostgreSQL server whose default time zone is not UTC (a Windows
  installer picks the machine's zone), every timestamp the API wrote landed
  shifted by that offset, because psycopg renders aware datetimes in the
  session zone before a `timestamp without time zone` column drops it. The
  engine now pins each connection to UTC. Rows written before the fix on such a
  server keep their shifted values.
- The console read offset-less API timestamps as the browser's local time, so
  every time and "ago" label was off by the viewer's UTC offset. Timestamps are
  now marked as UTC where the response envelope is unwrapped.
- Settings › Billing showed `undefined` after every figure and an empty credit
  ledger: it expected a currency, a `consumed_total` and a paginated list, and
  the API returns unitless credits, a signed `deducted_total` and a bare list.
- The Overview's run count and pass rate were computed from one page of runs,
  which the API caps at 100, so a busy workspace reported "100 in the last
  24h". Both tiles now read the window summary. Governance audits in the feed
  are labelled by their operation and time of record, and an `allow` outcome no
  longer renders as a failure; the side panel and the audit log's block list
  had the same labels.
- The Knowledge "Web crawl" and "Git sync" filters never matched a library,
  because documents record their source as `crawler` and `git`.
- The Plugins table showed "—" for risk and scopes although the API returns
  both; it now shows the derived risk level and the declarations behind it.
- The Workflows tiles said "7d" while counting runs since midnight UTC; they
  now say "today".
- The console prototype seed failed on current schemas (provider slug, tool
  call control records) and on a second workspace (teammate emails). It now
  also seeds the operational history the console reads — schedules, task
  timelines, decided approvals, notifications, grants, policy revisions,
  ingest queues, draft reviews, releases, dead letters, workflow and knowledge
  runs, regression reports and run artifacts — so every list, state and tile
  has data (`scripts/seed_console_operations.py`).
- The production Compose file probed the API's readiness at
  `/api/v1/health/ready`, a path that does not exist, so the `api` container
  stayed `unhealthy` for its whole life. It now probes `/health/ready`, with a
  5-second request timeout that fits inside the healthcheck's own 10 seconds.
  The Quality Gate and database-connection docs quoted the same wrong path.
- Image calls to any `gpt-image` model failed at the provider with
  `Unknown parameter: 'response_format'`. The models always answer with inline
  base64 and reject the parameter that asks for it, while LiteLLM still lists it
  as supported. This affected generation, which shipped earlier, as well as the
  new edit endpoint. A request that asks for `url` from such a model is now told
  so plainly rather than quietly handed base64.
- Dark-mode success, warning, and info badges rendered near-black text on a
  dark tint of their own hue, leaving the label unreadable.
- The prompt-versus-completion token bar drew a breakdown in success green,
  which read as a pass rather than a share of a total.
- A relationship-graph label was drawn in a near-white cyan on a light panel,
  leaving it effectively invisible.
- `POST /responses` executed on a hardcoded default model when the caller named
  an agent but no model, instead of the model that agent's published version
  binds. A workspace that has no route to that default saw the call fail.
- The deterministic in-process model provider registered for non-production
  builds could not be reached: canonical `model:test:*` references were
  rejected for having no workspace route, which no in-process provider can
  have.
- The page canvas stayed light under a dark console. The console's theme class
  is scoped to its own container, and the document element was still owned by
  the pre-rebuild provider, which defaulted to light. The console shell fills
  the viewport and hid it; the sign-in and sign-up screens scroll, so a light
  band showed around them. Native scrollbars and form controls now follow the
  theme as well.
- Replaying a regression set against an agent version called tools for real. A
  rehearsal now answers tool calls at the boundary instead of making them, so
  testing a release no longer files tickets, pages people or spends money on
  third parties; the run is marked as a rehearsal so cost and dashboards can
  leave it out.
- Uploading a document to a knowledge base with no index was accepted with a
  201 and then failed in the background, where nobody was watching. The upload
  is now refused up front, saying an index has to exist first.

## [1.0.0] - 2026-08-05

The first public release of SOIT Community. Release notes with database
compatibility and known limitations: [docs/releases/v1.0.0.md](./docs/releases/v1.0.0.md).

### Added

**Agent runtime**

- Agent build, publish, and execute path with versioned capability bindings.
- Native function-calling agent loop with planner and verifier, replacing
  prompt-based JSON parsing.
- Streaming agent execution over SSE, converged onto the durable interaction
  path so streams survive client disconnects.
- Automatic RAG retrieval from attached knowledge bases during agent runs.
- Stateful agent runtime contract with snapshot-based retry: failed
  non-streaming runs can be retried by replaying their interaction snapshot.
- Agent regression baselines: historical runs can be promoted to regression
  cases, and publish can replay active cases before writing a release.

**Workflow engine**

- Visual workflow builder with canonical node schemas, scoped builder
  resources, and a frozen capability baseline.
- Workflow publish, execute, monitor, retry, and replay with full run linkage.
- Checkpoint-based resume for interrupted workflow runs.
- Execution detached from the originating HTTP request, with orphan-run
  reclamation (`SKIP LOCKED`) and a unified dead-letter view across every
  execution kind.

**Knowledge**

- Document upload, parsing (PDF, Word, Markdown, plain text), chunking with
  multiple strategies, indexing, query, and citation path.
- Lease-based knowledge ingest workers with orphan-task recovery; a worker
  that loses its lease can no longer perform terminal writes.

**ModelHub**

- Model provider setup, diagnostics, and authoritative runtime routing
  (LiteLLM as the core routing dependency).
- Governed image generation end to end.
- Configurable fallback call timeout.

**Chat**

- Conversation management (create, update, list, paginated history) and chat
  completion with message persistence and tracing.

**Plugins, tools, and MCP**

- Plugin-first governance: MCP server and Skill artifacts are installed and
  governed through the Plugin module.
- MCP tool adapter and registry routing for invoking tools on remote MCP
  servers, with OAuth 2.1 authorization for protected servers.
- Package trust chain enforced in production, with revocation support and a
  satisfiable strict integrity profile.
- Capability registry API.

**Governance and observability**

- Runtime ledger covering run detail, steps, tool calls, costs, citations,
  child runs, and audit evidence, inspectable through run replay and the
  Audit Explorer.
- Tracing for streaming, embedding, and rerank LLM calls.
- Evaluation module: LLM-as-judge case scoring, recorded human verdicts, and
  trend reporting.
- Pluggable content safety and PII port.
- Event outbox architecture with background dispatcher, idempotent consumer
  checkpoints, and dead-letter tables, backing run/task/workflow lifecycle
  events and observability projections.

**Billing and cost**

- Priced usage recorded as one row per invocation with dedicated dimension
  columns and `billing_basis` semantics enforced by database invariants.
- Credit deduction ledger derived from priced usage, with balance enforcement
  (warning and hard stop) and low-balance alerts delivered to admin inboxes
  via the outbox.

**Identity and access**

- User, workspace, and tenant management with workspace-scoped resources.
- Scoped, expiring API keys instead of inherited full access; key scopes are
  carried through request-context rebuilds and cap ownership and grants.
- Guardrail changes separated from agent development permissions.

**Deployment and release engineering**

- Docker-based self-hosted topology (`server`, `knowledge-worker`, `web`)
  with a hardened production profile and verifiable guardrails.
- Tag-triggered release pipeline publishing digest-addressable images,
  SPDX SBOMs, Sigstore build provenance and SBOM attestations, a
  deterministic source archive, and `SHA256SUMS`.
- Release verification scripts for artifacts, fresh-install and N-1
  migration acceptance, and the governance demo.
- End-to-end live-stack test suites for chat, workflow streaming, responses,
  and ingestion, plus a concurrency and latency baseline script.
- `/health/ready` reports vector store status.

### Changed

- The project remains Apache-2.0 licensed, with additional usage conditions
  stated in the README: operating a multi-tenant service requires a
  commercial license from SOIT LLC, and the frontend LOGO and copyright
  notice may not be removed or modified.
- Backend restructured into the kernel / modules / adapters / api layering
  with import-linter enforcement.
- Agent streaming, response interactions, and knowledge ingest converged onto
  a shared lease-based execution path.
- Usage and charge records consolidated into single priced-usage rows;
  `entry_type` retired from `run_cost_entries`.
- `plugin_refs` deprecated and merged into `tool_refs`.
- Explicit N-1 database schema baseline frozen; migrations aligned with
  acceptance contracts.
- Observe, Task, Run Explorer, and API settings surfaces moved off hardcoded
  Chinese copy onto the i18n system, with English (`en-US`) as the default
  locale and matching `zh-CN` translations; server-generated observability
  labels are now English.
- The CJK date-format option was removed from language and region settings;
  `YYYY-MM-DD` covers the same field order. Workspaces still holding the retired
  value fall back to an unselected date format until one is chosen.

### Fixed

- Every published host port in the quickstart Docker topology is now
  overridable through `*_PUBLISHED_PORT` variables, and the documented
  quickstart command passes `--env-file .env` so those overrides actually
  reach compose interpolation; previously redis, milvus, vault, api, and web
  ports were hardcoded and collided with existing local services.
- The web lockfile is regenerated with cross-platform optional dependencies,
  fixing the Docker web image build (`npm ci`) from a lockfile produced on
  Windows.
- Milvus connections are established lazily and mocked cleanly in tests;
  dashboard aggregation tolerates NULL cost amounts.
- Workflow builder exposes only supported nodes and serializes canonical
  contracts; settings and test-run behavior aligned.
- Orphaned workflow runs are claimed before being failed.
- Retry is no longer offered for tasks that could never run.
- One-shot init containers are verified by completion instead of health.
- Home dashboard shows a clear error banner on load failure.

### Security

- All outbound application paths governed by egress policy.
- Secrets referenced through scoped, opaque secret IDs; controlled secret
  injection for plugin-owned tools.
- Grant revocation is cache-safe; empty capability bindings fail closed.
- Internal exception detail no longer leaks into error responses.
- `/metrics` gated; user name length bounded; self-signup can be disabled.
- The server, knowledge-worker, and web container images now run as
  dedicated non-root users, and the web build context excludes local env
  files.
- React Router upgraded to 8.3.0, clearing GHSA-qwww-vcr4-c8h2 (RSC-mode
  CSRF bypass; SOIT does not use the affected RSC APIs) from the dependency
  audit, and `cryptography` upgraded to 50.0.0, clearing PYSEC-2026-3552.
- Production startup refuses the object storage credentials shipped in
  `.env.example` and MinIO's own stock defaults, closing the gap where the
  production compose file required `STORAGE_OPTIONS_JSON` to be set but not to
  differ from the development value.

[Unreleased]: https://github.com/soit-ai/soit/compare/v1.8.0...HEAD
[1.8.0]: https://github.com/soit-ai/soit/compare/v1.7.0...v1.8.0
[1.7.0]: https://github.com/soit-ai/soit/compare/v1.6.1...v1.7.0
[1.6.1]: https://github.com/soit-ai/soit/compare/v1.6.0...v1.6.1
[1.6.0]: https://github.com/soit-ai/soit/compare/v1.5.2...v1.6.0
[1.5.2]: https://github.com/soit-ai/soit/compare/v1.5.1...v1.5.2
[1.5.1]: https://github.com/soit-ai/soit/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/soit-ai/soit/compare/v1.4.0...v1.5.0
[1.4.0]: https://github.com/soit-ai/soit/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/soit-ai/soit/compare/7f7b8dc72e3503cf6457de5bbf2e3f68fbc3c9c5...v1.3.0
[1.2.0]: https://github.com/soit-ai/soit/compare/b07b6ec8a08caa918b922ad3ddb6fc34de8cbdad...7f7b8dc72e3503cf6457de5bbf2e3f68fbc3c9c5
[1.1.0]: https://github.com/soit-ai/soit/compare/v1.0.0...b07b6ec8a08caa918b922ad3ddb6fc34de8cbdad
[1.0.0]: https://github.com/soit-ai/soit/releases/tag/v1.0.0
