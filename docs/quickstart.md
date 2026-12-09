# SOIT Quickstart

This quickstart is the Phase 1 local path for a new self-hosted SOIT environment. It documents the Docker stack, demo seed, and smoke/regression evidence needed before marking the 1.0 quickstart gate complete.

![SOIT workspace screenshot](assets/hero.png)

## Start the Local Stack

From the repository root:

```bash
cp .env.example .env
docker compose --env-file .env -f docker/docker-compose.yml up -d postgres redis minio vault migrate bootstrap api web knowledge-ingest-worker outbox-dispatcher scheduler
```

Open:

- Web UI: `http://localhost:5000`
- API docs and API base: `http://localhost:9200`

Sign in with `BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD` from `.env`.

The deployment is one organization, and the bootstrap admin owns it. A
teammate who signs up joins it as a member with a personal workspace; add
them to a shared workspace from **Settings → Team** by their user id, or
invite them by email, and an invitation link signs them up straight into
that workspace. Anyone who can reach the sign-up page can join this way, so
on a deployment others can reach set `ALLOW_PUBLIC_REGISTRATION=false`: an
invitation still admits. `SINGLE_ORGANIZATION=false` makes every sign-up
found an organization of its own instead.

If a service does not come up, [troubleshooting.md](troubleshooting.md) maps
the symptoms to their causes and says what each health check tests.

Already running PostgreSQL, Redis or another piece of the infrastructure? The
application and the bundled infrastructure are separate Compose files, so you
can start only what you are missing. See
[Use Infrastructure You Already Run](../docker/README.md#use-infrastructure-you-already-run).

Trying SOIT on a small machine? [minimal-topology.md](minimal-topology.md)
says which of the twelve services a demo can leave out and what stops working
when it does.

## Published Ports

Every host port of the quickstart topology is published through a
`*_PUBLISHED_PORT` variable. Set one in `.env` when a service on your machine
already owns the default; only the host side changes, the container port and
the service-to-service addresses (`postgres:5432`, `minio:9000`, ...) stay
the same.

| Variable | Service | Host port (default) | Container port | What it exposes |
| --- | --- | --- | --- | --- |
| `DATABASE_PUBLISHED_PORT` | `postgres` | 5432 | 5432 | PostgreSQL, which also holds the knowledge vectors, for `psql` and the backup scripts |
| `REDIS_PUBLISHED_PORT` | `redis` | 6379 | 6379 | Redis |
| `MINIO_API_PUBLISHED_PORT` | `minio` | 9000 | 9000 | The S3 API of the bundled object store |
| `MINIO_CONSOLE_PUBLISHED_PORT` | `minio` | 9001 | 9001 | The MinIO web console |
| `VAULT_PUBLISHED_PORT` | `vault` | 8200 | 8200 | The dev-mode Vault API and UI |
| `API_PUBLISHED_PORT` | `api` | 9200 | 9200 | The SOIT API: `/api/v1`, the OpenAI-compatible `/v1`, `/mcp` and `/health` |
| `WEB_PUBLISHED_PORT` | `web` | 5000 | 5000 | The web UI |

Notes:

- The variables are read when Compose interpolates the files, so pass
  `--env-file .env`. `.env.example` lists `DATABASE_PUBLISHED_PORT`,
  `MINIO_API_PUBLISHED_PORT` and `MINIO_CONSOLE_PUBLISHED_PORT`; add the
  others to `.env` as you need them.
- The released `web` image calls the API on its own origin (`/api/v1`) and
  proxies it to the `api` service, so changing `API_PUBLISHED_PORT` needs no
  rebuild. A source build of the quickstart passes `VITE_BASE_URL`
  (`http://localhost:9200/api/v1` by default), which the app then calls
  directly instead.
- The `outbox-dispatcher` metrics port (`9201`) is exposed on the Compose
  network only and is not published.
- The lite profile (`docker/docker-compose.lite.yml`) publishes
  `WEB_PUBLISHED_PORT`, the API on the host's loopback
  (`API_PUBLISHED_PORT`, `127.0.0.1:9200`), and Caddy's 80 and 443 on the
  loopback until `HTTP_PUBLISHED_PORT` and `HTTPS_PUBLISHED_PORT` say
  otherwise; its PostgreSQL and Redis are not reachable from the host.

## Seed the Demo Workspace

After migrations are available, seed the deterministic Phase 1 demo data:

```bash
cd server
uv run python scripts/bootstrap_enterprise_mvp.py
```

The seed is idempotent and creates or updates:

- sample Provider and test models
- sample Knowledge base with `refund-policy.md`
- sample Agent bound to the model, knowledge, and tool
- sample Workflow for support ticket triage

For richer Observe, Task, Run, approval, and failure-state demos:

```bash
uv run python scripts/seed_enterprise_mvp_scenarios.py --reset
```

## Verify the Demo Path

Run the backend smoke test for the seeded Agent / Knowledge / Workflow path:

```bash
uv run pytest tests/integration/test_enterprise_agent_mvp.py -q
```

Run the support-ticket regression evaluator:

```bash
uv run python scripts/evaluate_support_ticket_regression.py --json-output ../artifacts/support-ticket-regression/report-current.json
```

The report should include citation evidence, tool-call evidence, child workflow run evidence, audit evidence, and cost evidence.

## Manual UI Check

Use the screenshot anchor above (`docs/assets/hero.png`) as the first-viewport visual reference. Then verify:

1. ModelHub shows the seeded test provider and models.
2. Knowledge contains the seeded refund policy document.
3. Agent can answer a refund-policy question with a citation.
4. Workflow can execute the support-ticket triage path.
5. Runs and Observe show response events, run steps, tool calls, child workflow runs, costs, citations, and audits.

## Docker Smoke Evidence

Before checking the roadmap Docker/Quickstart item, capture fresh output for:

```bash
curl http://localhost:9200/health/ready
curl http://localhost:5000/
docker compose -f docker/docker-compose.yml ps knowledge-ingest-worker
docker compose -f docker/docker-compose.yml ps outbox-dispatcher
```

Expected: API ready, web app responding, and both `knowledge-ingest-worker` and `outbox-dispatcher` healthy or running.

Copy `docs/deployment/quickstart-deployment-evidence.example.json` to `docs/deployment/quickstart-deployment-evidence.json`, replace all `evidenceRef` values with the captured fresh outputs, and validate it from `server/` with repository-root checks enabled:

```bash
uv run python scripts/verify_quickstart_deployment.py ../docs/deployment/quickstart-deployment-evidence.json --repo-root ..
```

The verifier requires the full Docker service set, per-service healthy status and unique service evidence refs, startup within 10 minutes, API/Web/worker health evidence, demo seed evidence, Chain A smoke evidence, regression output evidence, unique check evidence refs, and local evidence files that exist under the repository root.

## Database Migration Paths

Every release supports a fresh install and an in-place upgrade from the previous minor release; its notes under [`docs/releases/`](releases/) name the head and the supported range. For v1.8.0 the head is `20261003110000` and a database from v1.2.0 or later (`20260927160000..20261003110000`) upgrades in place. See the [migration runbook](release-migration.md).

### Upgrading a Stack That Ran Milvus

Earlier releases ran `etcd` and `milvus` containers and kept knowledge vectors
in Milvus. Community now keeps them in PostgreSQL through pgvector; Milvus is
an optional backend of SOIT Enterprise. The bundled `postgres` service runs
`pgvector/pgvector:pg15`, which is PostgreSQL 15 with the `vector` extension,
so the existing `postgres_data` volume opens unchanged.

Vectors are not copied over. After upgrading:

1. Remove `VECTOR_BACKEND=milvus` and the `MILVUS_*` lines from `.env`. The old
   `.env.example` set `VECTOR_BACKEND=milvus`, and a backend no installed
   extension provides is refused with `VECTOR_BACKEND_UNAVAILABLE`.
2. Rebuild every knowledge index (the rebuild action on the knowledge base, or
   `POST /api/v1/knowledge/{knowledge_id}/indexes/{index_id}/rebuild`), then run
   a retrieval query to confirm. Until then those knowledge bases return no
   results.
3. Compose now reports the `etcd` and `milvus` containers as orphans. Add
   `--remove-orphans` to the quickstart command once to remove them, then
   delete their data with `docker volume rm soit_etcd_data soit_milvus_data`.

To keep using Milvus instead, install SOIT Enterprise and set
`VECTOR_BACKEND=milvus`.

## Model Provider Support

For the 1.0 ModelHub provider support matrix and live credential spot-check scope, see [docs/model-provider-support.md](model-provider-support.md).

For the 1.0 owner UI spot-check and manual Chain A/B acceptance record, copy `docs/deployment/phase1-manual-acceptance-evidence.example.json` to `docs/deployment/phase1-manual-acceptance-evidence.json`, replace all `evidenceRef` values with real screenshots or command output, then validate it from `server/` with repository-root checks enabled:

```bash
uv run python scripts/verify_phase1_manual_acceptance.py ../docs/deployment/phase1-manual-acceptance-evidence.json --repo-root ..
```

The manual acceptance verifier requires unique route screenshot evidence refs, unique desktop/mobile viewport evidence refs per route, unique Chain A/B acceptance evidence refs, and real local evidence files when `--repo-root` is used.
