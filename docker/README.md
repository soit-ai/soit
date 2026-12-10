# docker/

Docker Compose deployment assets for local self-hosted development and Phase 1
quickstart validation.

## Files

| File | Contents |
| --- | --- |
| `docker-compose.lite.yml` | Lite profile, for a laptop or production: PostgreSQL with pgvector, Redis, `api`, `web` and one `worker`, from the released images. Standalone, project name `soit-lite`. |
| `docker-compose.lite.build.yml` | Overlay that builds the lite profile's images from this checkout. |
| `init.sh`, `init.ps1` | Write `docker/.env` for the lite profile with fresh secrets; `--domain` (`-Domain`) for production. |
| `docker-compose.yml` | Quickstart entry point. Includes the three files below; defines nothing itself. |
| `docker-compose.infra.yml` | Bundled infrastructure: PostgreSQL with pgvector, Redis, MinIO, dev-mode Vault. |
| `docker-compose.app.yml` | Application processes: `migrate`, `bootstrap`, `api`, `web`, `knowledge-ingest-worker`, `outbox-dispatcher`, `scheduler`. |
| `docker-compose.deps.yml` | Makes the application wait for the bundled infrastructure. Only used through `docker-compose.yml`. |
| `docker-compose.images.yml` | Overlay that runs released images instead of building from source. |
| `docker-compose.production.yml` | Hardened production reference; bundles no infrastructure. |

All of the quickstart files use the project name `soit`, so volumes
(`soit_postgres_data`, ...), the network (`soit_default`) and service hostnames
are the same however the stack is started. Splitting the files did not rename
anything: an existing quickstart keeps its data.

Requires Docker Compose v2.24 or later.

Which services a demo can leave out, and what stops working when it does, is
in [docs/minimal-topology.md](../docs/minimal-topology.md). When a service
does not come up, [docs/troubleshooting.md](../docs/troubleshooting.md) maps
the symptoms to their causes.

## Lite Profile

The smallest install that runs every feature, on a laptop or in production.
From the repository root:

```bash
sh docker/init.sh          # once; PowerShell: docker/init.ps1
docker compose -f docker/docker-compose.lite.yml up -d
```

`init.sh` writes `docker/.env` with a random `SECRET_KEY`, database password
and admin password, and prints the admin sign-in. Open
`http://localhost:5000`. Without `docker/.env` the profile still starts, on
the documented defaults (`admin@example.com` / `changeme123`), which
production refuses.

It runs five long-running containers plus the one-shot `storage-init`,
`migrate` and `bootstrap` jobs. Both profiles keep knowledge vectors in
PostgreSQL through pgvector (`VECTOR_BACKEND=pgvector`); the rest differs:

| Full quickstart | Lite profile |
| --- | --- |
| MinIO | a local volume (`STORAGE_URL=file:///data/storage`) |
| dev-mode Vault, values lost on restart | values sealed in PostgreSQL with a key derived from `SECRET_KEY` (`SECRETS_BACKEND=sealed`) |
| `knowledge-ingest-worker`, `outbox-dispatcher`, `scheduler` | one `worker` running all three loops (`scripts/combined_worker.py`) |

`web` is the only entry point: it serves the app and proxies `/api`, the
OpenAI-compatible `/v1`, and `/mcp` to the API on the same origin. The API's
own port is published on the host's loopback only (`API_PUBLISHED_PORT`,
default `127.0.0.1:9200`), for local scripts.

`docker/lite-smoke.sh` checks a running lite stack end to end (it is what CI
runs).

### Production with the lite profile

```bash
VAULT_TOKEN=... sh docker/init.sh --domain soit.example.com \
  --vault-url https://vault.example.com:8200 --email you@example.com
docker compose -f docker/docker-compose.lite.yml up -d
```

With `--domain`, `docker/.env` also sets `ENVIRONMENT=production`, and `web`
serves HTTPS for that name on ports 80 and 443 with a certificate Caddy
obtains and renews (kept in the `web_data` volume). Point the name's DNS at
the host and open both ports first.

What production checks, and what it leaves to you:

- Secret values live in a Vault you operate. Production refuses secrets
  sealed in PostgreSQL, since a database dump and `SECRET_KEY` together would
  open every one, so `init.sh` requires `--vault-url` with `--domain` and
  writes `SECRETS_BACKEND=vault`. It reads the token from `VAULT_TOKEN` in
  its environment, never from the command line; without one it leaves
  `VAULT_TOKEN=` empty in `docker/.env`, and the API refuses to start until
  it is set. The token needs read, write and delete on the KV v2 `secret/`
  mount.
- Tracing is off unless `OTEL_ENABLED=true` and an
  `OTEL_EXPORTER_OTLP_ENDPOINT` are set; runs, costs and audit are recorded
  either way.
- Third-party plugin packages must be signed: without
  `PLUGIN_SIGNATURE_PUBLIC_KEYS` none can be installed.
- The API logs one `Production configuration:` warning at startup for each
  of these choices.
- Back up the `postgres_data` and `storage_data` volumes
  ([backup runbook](../docs/operations/backup-restore.md)).

Pin a release with `SOIT_IMAGE_TAG`. To run what is in this checkout instead
of the released images:

```bash
docker compose -f docker/docker-compose.lite.yml \
  -f docker/docker-compose.lite.build.yml up -d --build
```

Grow out of the lite profile when secrets must leave the database or files
belong in object storage: [`docker-compose.production.yml`](docker-compose.production.yml)
runs the same images against PostgreSQL, Redis, Vault and object storage you
operate. Vector collections too large for PostgreSQL can use the Milvus
backend in SOIT Enterprise.

## Quick Start

From the repository root:

```bash
cp .env.example .env
docker compose --env-file .env -f docker/docker-compose.yml up -d postgres redis minio vault migrate bootstrap api web knowledge-ingest-worker outbox-dispatcher scheduler
```

Open:

- API: `http://localhost:9200`
- Web: `http://localhost:5000`
- MinIO console: `http://localhost:9001`
- Vault dev server: `http://localhost:8200`

## Use Infrastructure You Already Run

Skip whichever bundled services you already operate. Point the application at
yours in `.env`, and always pass `--env-file .env`: the variables are read when
Compose interpolates the files, not only inside the containers.

### Everything external

```bash
docker compose --env-file .env -f docker/docker-compose.app.yml up -d
```

### Some external, some bundled

Start the bundled services you still need first, and wait until they are
healthy. Standalone, the application does not wait for infrastructure; only
`migrate` retries the database connection, for up to `DATABASE_WAIT_SECONDS`
(default 60).

```bash
# Example: your own PostgreSQL and Redis, bundled object storage and Vault.
docker compose --env-file .env -f docker/docker-compose.infra.yml up -d --wait minio minio-init vault
docker compose --env-file .env -f docker/docker-compose.app.yml up -d
```

Both commands address the same `soit` project, so the application reaches the
bundled services by their service names. Manage each part with its own file:
`down` on `docker-compose.app.yml` stops only the application, and the
"network is still in use" message it prints is expected. Compose may call the
other file's containers orphans; do not pass `--remove-orphans`, which would
remove them.

### Addresses

Inside a container `localhost` is the container itself. A service running on
the Docker host is reached as `host.docker.internal`; the application services
map that name to the host gateway, including on Linux. A service on another
machine is reached by its usual address.

| Component | Variables | Notes |
| --- | --- | --- |
| PostgreSQL | `DATABASE_HOST`, `DATABASE_PORT`, `DATABASE_USER`, `DATABASE_PASS`, `DATABASE_NAME`, or a full `DATABASE_URL` | The bundled server is PostgreSQL 15 with the pgvector extension (`pgvector/pgvector:pg15`). The user must be able to create tables in the database, since `migrate` runs Alembic. Size `max_connections` for every process's pool ([database-connections.md](../docs/operations/database-connections.md)); the bundled server uses 200. |
| Redis | `REDIS_URL`, `REDIS_HOST`, `REDIS_PORT`, `EVENT_BUS_REDIS_URL` | Set `REDIS_URL` and `EVENT_BUS_REDIS_URL` together. On a shared Redis, give SOIT its own database index, e.g. `redis://host.docker.internal:6379/3`. |
| Object storage | `STORAGE_URL`, `STORAGE_OPTIONS_JSON`, `STORAGE_AUTO_MKDIR` | Any S3-compatible store. `STORAGE_OPTIONS_JSON` carries `endpoint_url`, `key` and `secret`; its default names the bundled `minio:9000`. With `STORAGE_AUTO_MKDIR=true` the application creates the bucket. |
| Vector store | `VECTOR_BACKEND`, `PGVECTOR_URL`, `PGVECTOR_SCHEMA` | `pgvector`, the default, keeps vectors as tables in schema `PGVECTOR_SCHEMA` (`vector_store`) of the PostgreSQL at `PGVECTOR_URL`, which falls back to the application database. That PostgreSQL needs the `vector` extension: the application runs `CREATE EXTENSION IF NOT EXISTS vector`, and when its user lacks the privilege, an administrator creates the extension once. Another `VECTOR_BACKEND` name selects a backend an installed extension registers, such as `milvus` from SOIT Enterprise. |
| Vault | `VAULT_URL`, `VAULT_TOKEN` | An empty `VAULT_URL` falls back to the bundled `http://vault:8200`, so without a Vault of your own, start the bundled one. The bundled one is a dev-mode server, which `ENVIRONMENT=production` refuses: production needs a Vault with persistent storage. |

Backups: `operations/compose_backup.py` and `compose_restore.py` dump
PostgreSQL and mirror MinIO through the bundled containers. Back up external
PostgreSQL and object storage with the tools you already use for them; the
[backup runbook](../docs/operations/backup-restore.md) lists what a complete
backup contains.

## Bootstrap Helpers

The helper scripts run the same compose path and start the documented service
set:

- Bash: `bash docker/bootstrap.sh`
- PowerShell: `powershell -ExecutionPolicy Bypass -File docker/bootstrap.ps1`

Environment overrides:

- `BOOTSTRAP_ADMIN_EMAIL` (default: `admin@example.com`)
- `BOOTSTRAP_ADMIN_PASSWORD` (default: `changeme123`)
- `BOOTSTRAP_ADMIN_NAME` (default: `Admin`)
- `BOOTSTRAP_TENANT_NAME` (default: `default`)

## Evidence Gate

The Phase 1 quickstart gate is not complete until fresh service health, API/Web
health, demo seed, Chain A smoke, and regression evidence are captured and pass:

```bash
cd server
uv run python scripts/verify_quickstart_deployment.py ../docs/deployment/quickstart-deployment-evidence.example.json
```
