# SOIT Development

This guide covers local development with hot reload. For the single-command
Docker path, use [quickstart.md](quickstart.md).

## Backend

Run backend commands from `server/`:

```powershell
uv sync
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 9200
```

The LiteLLM runtime adapter ships as a core dependency, so `uv sync` installs everything workspace-managed LiteLLM providers need.

Useful backend checks:

```powershell
uv run pytest
uv run lint-imports --config importlinter.ini
uv run ruff check app tests
uv run pyright
```

## Frontend

Run frontend commands from `web/`:

```powershell
npm install
npm run dev
```

Useful frontend checks:

```powershell
npm run typecheck
npm run build
npm run test:e2e
```

## Supporting Services

The application expects PostgreSQL (with the `vector` extension), Redis,
MinIO, and Vault for the full local stack. You can start those services with
the Docker Compose files under `docker/`, then run the backend and frontend in
hot reload mode from `server/` and `web/`.

Keep local data and credentials out of commits. Do not commit generated
evidence files, screenshots, database dumps, or environment-specific records.

### Vector Store

`VECTOR_BACKEND` selects the vector store the backend talks to. The default,
`pgvector`, is built in and keeps each collection as a table in PostgreSQL, so
local development needs no process beyond the application database. Any other
name selects a backend an installed extension registers (SOIT Enterprise
registers `milvus`); a name nothing registered is refused with
`VECTOR_BACKEND_UNAVAILABLE` rather than replaced by `pgvector`, because
knowledge indexed in one store cannot be searched in another.

The `vector` extension must be available in the target database. The bundled
`postgres` service runs the `pgvector/pgvector:pg15` image, which ships it.
The adapter runs `CREATE EXTENSION IF NOT EXISTS vector` on first use, which
needs privileges a shared instance may not grant; where it does not, run it
once as a superuser and the adapter proceeds. `PGVECTOR_URL` points at a
different PostgreSQL than the application database, and is empty by default,
which reuses `DATABASE_URL`. Collections live in the `PGVECTOR_SCHEMA` schema,
`vector_store` by default, one table each.

Scores are a similarity for `cosine` and `ip` and a distance for `l2`, the same
for every backend, because retrieval compares them against thresholds. The
index is HNSW, and there is no index at all above 2000 dimensions, which is the
widest vector pgvector will index.

Round-trip coverage against a real PostgreSQL lives in
`server/tests/postgres/test_pgvector_backend.py`. It skips unless `DATABASE_URL`
names a PostgreSQL that has the extension available:

```powershell
$env:DATABASE_URL = "postgresql://postgres:postgres@127.0.0.1:5432/db_soit"
uv run pytest tests/postgres/test_pgvector_backend.py
```
