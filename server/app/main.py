""" main

FastAPI application entry point.
"""

import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

# Add project root to Python path
# This ensures 'app' module can be found when running main.py directly
project_root = Path(__file__).parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))


def _dotenv_disabled() -> bool:
    # The switch python-dotenv honours, so one variable keeps a .env out of
    # the process whichever loader would read it.
    value = os.environ.get("PYTHON_DOTENV_DISABLED", "").strip().casefold()
    return value in {"1", "true", "t", "yes", "y"}


def _load_env_file(env_path: Path) -> None:
    if _dotenv_disabled() or not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_env_file(project_root / ".env")

from app.infra.db.session import commit_unit_of_work  # noqa: E402
from app.kernel.commons.errors import KernelError  # noqa: E402
from app.kernel.observe.context import get_log_context  # noqa: E402
from app.kernel.observe.logging import setup_logging  # noqa: E402
from app.kernel.observe.sentry import setup_sentry  # noqa: E402
from app.middleware.error_handler import (  # noqa: E402
    ERROR_CODE_TO_STATUS,
    ErrorHandlerMiddleware,
    in_development,
)
from app.middleware.openai_errors import (  # noqa: E402
    error_response,
    retry_after_headers,
)
from app.middleware.request_id import RequestIdMiddleware  # noqa: E402
from app.middleware.response_envelope import (  # noqa: E402
    ResponseEnvelopeMiddleware,
    error_envelope,
)
from app.middleware.tracing import TracingMiddleware  # noqa: E402
from app.settings.settings import settings as app_settings  # noqa: E402

# Setup logging
setup_logging()

# Setup Sentry
setup_sentry()
logger = logging.getLogger(__name__)


def _handle_startup_failure(component: str, exc: Exception) -> None:
    """Fail production startup while keeping development diagnostics available."""
    if (app_settings.environment or "").strip().lower() == "production":
        raise RuntimeError(f"Failed to initialize {component}") from exc
    logger.exception("Startup component initialization failed", extra={"component": component})


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan context manager."""
    _ = app
    app_settings.validate_runtime_requirements()
    from app.wiring.production_checks import verify_production_dependencies

    await verify_production_dependencies()
    for warning in app_settings.runtime_warnings():
        logger.warning("Production configuration: %s", warning)
    # Startup
    # Create database tables if needed

    # Load installed plugins into runtime registry
    try:
        from app.modules.plugin.runtime.loader import PluginRuntimeLoader
        PluginRuntimeLoader().load_all()
    except Exception as exc:
        _handle_startup_failure("plugin registry", exc)

    # The container registers the kernel's lookups (workspace content capture,
    # PII actions, resource grants) as it is built. Building it here means no
    # request can run before they exist and fall back to defaults.
    try:
        from app.wiring import get_container

        get_container()
    except Exception as exc:
        _handle_startup_failure("container", exc)

    try:
        from app.wiring.outbox_handlers import register_outbox_handlers

        register_outbox_handlers()
    except Exception as exc:
        _handle_startup_failure("outbox handlers", exc)

    try:
        from app.wiring.task_drivers import register_task_drivers

        register_task_drivers()
    except Exception as exc:
        _handle_startup_failure("task drivers", exc)

    try:
        from app.wiring.dead_letter_sources import register_dead_letter_sources

        register_dead_letter_sources()
    except Exception as exc:
        _handle_startup_failure("dead letter sources", exc)

    # A gateway process only answers calls; the reapers, workers, schedulers
    # and outbox dispatcher run in a process with the default role.
    runs_background = app_settings.soit_role != "gateway"

    workflow_reaper_coro = None
    if runs_background and getattr(app_settings, "workflow_orphan_reaper_enabled", False):
        try:
            from app.infra.db.session import get_async_session_local
            from app.modules.workflow.runtime.reaper import run_reaper_loop

            workflow_reaper_coro = run_reaper_loop(
                get_async_session_local(),
                interval_seconds=app_settings.workflow_orphan_reaper_interval,
            )
        except Exception as exc:
            _handle_startup_failure("workflow orphan reaper", exc)

    approval_sweeper_coro = None
    if runs_background and getattr(app_settings, "approval_sweeper_enabled", False):
        try:
            from app.infra.db.session import get_async_session_local
            from app.modules.observe.application.approval_sweeper import (
                run_approval_sweeper_loop,
            )

            approval_sweeper_coro = run_approval_sweeper_loop(
                get_async_session_local(),
                interval_seconds=app_settings.approval_sweeper_interval,
            )
        except Exception as exc:
            _handle_startup_failure("approval sweeper", exc)

    image_reaper_coro = None
    if runs_background and getattr(app_settings, "image_job_reaper_enabled", False):
        try:
            from app.infra.db.session import get_async_session_local
            from app.wiring.image_job import run_image_reaper_loop

            image_reaper_coro = run_image_reaper_loop(
                get_async_session_local(),
                interval_seconds=app_settings.image_job_reaper_interval,
            )
        except Exception as exc:
            _handle_startup_failure("image job reaper", exc)

    schedule_worker_coro = None
    if runs_background and getattr(app_settings, "schedule_worker_enabled", False):
        try:
            from app.infra.db.session import get_async_session_local
            from app.wiring.schedule_worker import ScheduleWorker

            schedule_worker_coro = ScheduleWorker(
                lambda: get_async_session_local()(),
                lease_seconds=int(app_settings.schedule_worker_lease_seconds),
            ).run_loop(poll_interval=float(app_settings.schedule_worker_poll_interval))
        except Exception as exc:
            _handle_startup_failure("schedule worker", exc)

    deletion_sweeper_coro = None
    if runs_background and getattr(app_settings, "account_deletion_sweeper_enabled", False):
        try:
            from app.modules.identity.runtime.deletion_sweeper import (
                run_deletion_sweeper,
            )

            deletion_sweeper_coro = run_deletion_sweeper(
                interval_seconds=app_settings.account_deletion_sweeper_interval,
            )
        except Exception as exc:
            _handle_startup_failure("account deletion sweeper", exc)

    knowledge_worker = None
    if runs_background and getattr(app_settings, "knowledge_ingest_worker_enabled", False):
        try:
            from app.modules.knowledge.runtime.ingest_worker import (
                GlobalKnowledgeIngestWorker,
            )

            knowledge_worker = GlobalKnowledgeIngestWorker()
        except Exception as exc:
            _handle_startup_failure("knowledge ingest worker", exc)

    # Connector syncs queue their documents for the ingest worker, so the sync
    # worker runs wherever the ingest worker does.
    knowledge_sync_worker = None
    if (
        knowledge_worker is not None
        and getattr(app_settings, "knowledge_sync_worker_enabled", True)
    ):
        try:
            from app.modules.knowledge.runtime.sync_worker import (
                GlobalKnowledgeSyncWorker,
            )

            knowledge_sync_worker = GlobalKnowledgeSyncWorker()
        except Exception as exc:
            _handle_startup_failure("knowledge sync worker", exc)

    outbox_service = None
    if runs_background and getattr(app_settings, "outbox_dispatcher_enabled", False):
        try:
            from app.infra.db.session import get_async_session_local
            from app.kernel.events.dispatcher import OutboxDispatcherService
            from app.wiring.outbox_handlers import get_outbox_registry

            outbox_service = OutboxDispatcherService(
                get_outbox_registry(),
                db_factory=get_async_session_local(),
                batch_limit=max(1, int(app_settings.outbox_dispatcher_batch_limit)),
                max_dispatch_attempts=max(1, int(app_settings.outbox_dispatcher_max_attempts)),
            )
        except Exception as exc:
            _handle_startup_failure("outbox dispatcher", exc)

    outbox_retention = None
    if outbox_service is not None:
        try:
            from app.infra.db.session import get_async_session_local
            from app.kernel.events.retention import OutboxRetentionService

            outbox_retention = OutboxRetentionService(
                get_async_session_local(),
                retention_days=int(app_settings.outbox_retention_days),
                batch_size=int(app_settings.outbox_retention_batch_size),
            )
        except Exception as exc:
            _handle_startup_failure("outbox retention", exc)

    usage_reconciler = None
    if outbox_service is not None:
        try:
            from app.infra.db.session import get_async_session_local
            from app.kernel.observe.usage_aggregates import UsageAggregateReconciler

            usage_reconciler = UsageAggregateReconciler(get_async_session_local())
        except Exception as exc:
            _handle_startup_failure("usage aggregate reconciler", exc)

    audit_chain_sealer = None
    if outbox_service is not None:
        try:
            from app.infra.db.session import get_async_session_local
            from app.kernel.observe.audit_chain import AuditChainSealer

            audit_chain_sealer = AuditChainSealer(get_async_session_local())
        except Exception as exc:
            _handle_startup_failure("audit chain sealer", exc)

    response_interaction_worker = None
    if (
        runs_background
        and getattr(app_settings, "response_interaction_worker_enabled", False)
        and getattr(app_settings, "response_interaction_worker_in_api", True)
    ):
        try:
            from app.wiring.response_interaction_worker import (
                GlobalResponseInteractionWorker,
                bounded_concurrency,
            )

            response_interaction_worker = GlobalResponseInteractionWorker()
        except Exception as exc:
            _handle_startup_failure("response interaction worker", exc)

    background_tasks: list[asyncio.Task] = []
    try:
        if runs_background and app_settings.telemetry_enabled:
            from app.infra.db.session import get_async_session_local
            from app.wiring.telemetry import run_telemetry_loop

            logger.info("Anonymous telemetry is on: one report a day to %s", app_settings.telemetry_endpoint)
            background_tasks.append(
                asyncio.create_task(run_telemetry_loop(app_settings, get_async_session_local()))
            )
        if runs_background and app_settings.enterprise_license_path:
            from app.infra.db.session import get_async_session_local
            from app.wiring.edition import run_license_heartbeat

            background_tasks.append(
                asyncio.create_task(run_license_heartbeat(app_settings, get_async_session_local()))
            )
        if workflow_reaper_coro is not None:
            background_tasks.append(asyncio.create_task(workflow_reaper_coro))
        if approval_sweeper_coro is not None:
            background_tasks.append(asyncio.create_task(approval_sweeper_coro))
        if image_reaper_coro is not None:
            background_tasks.append(asyncio.create_task(image_reaper_coro))
        if deletion_sweeper_coro is not None:
            background_tasks.append(asyncio.create_task(deletion_sweeper_coro))
        if schedule_worker_coro is not None:
            background_tasks.append(asyncio.create_task(schedule_worker_coro))
        if knowledge_worker is not None:
            background_tasks.append(
                asyncio.create_task(
                    knowledge_worker.run_loop(
                        poll_interval=max(
                            0.1,
                            app_settings.knowledge_ingest_worker_poll_interval,
                        ),
                        # A long-running API process must keep ingesting; a
                        # positive limit is only meaningful for bounded runs.
                        max_tasks=app_settings.knowledge_ingest_worker_max_tasks
                        or None,
                        concurrency=app_settings.knowledge_ingest_worker_concurrency,
                    )
                )
            )
        if knowledge_sync_worker is not None:
            background_tasks.append(
                asyncio.create_task(
                    knowledge_sync_worker.run_loop(
                        poll_interval=max(
                            0.1,
                            app_settings.knowledge_sync_worker_poll_interval,
                        ),
                        concurrency=app_settings.knowledge_sync_worker_concurrency,
                    )
                )
            )
        if outbox_service is not None:
            background_tasks.append(
                asyncio.create_task(
                    outbox_service.run_loop(
                        poll_interval_seconds=max(
                            0.05,
                            float(app_settings.outbox_dispatcher_poll_interval),
                        ),
                    )
                )
            )
        if outbox_retention is not None:
            background_tasks.append(
                asyncio.create_task(
                    outbox_retention.run_loop(
                        interval_seconds=float(app_settings.outbox_retention_interval_seconds),
                    )
                )
            )
        if usage_reconciler is not None:
            background_tasks.append(
                asyncio.create_task(
                    usage_reconciler.run_loop(
                        interval_seconds=float(app_settings.usage_reconcile_interval_seconds),
                    )
                )
            )
        if audit_chain_sealer is not None:
            background_tasks.append(
                asyncio.create_task(
                    audit_chain_sealer.run_loop(
                        interval_seconds=float(app_settings.audit_chain_seal_interval_seconds),
                    )
                )
            )
        if response_interaction_worker is not None:
            background_tasks.append(
                asyncio.create_task(
                    response_interaction_worker.run_loop(
                        poll_interval=max(
                            0.05,
                            float(app_settings.response_interaction_worker_poll_interval),
                        ),
                        concurrency=bounded_concurrency(
                            app_settings.response_interaction_worker_concurrency
                        ),
                        wake=await response_interaction_worker.wake_on_claims(),
                        drain_seconds=float(app_settings.response_interaction_worker_drain_seconds),
                    )
                )
            )

        yield
    finally:
        for task in background_tasks:
            task.cancel()
        for task in background_tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        from app.adapters.http.shared_client import close_shared_http_clients

        await close_shared_http_clients()


# Create FastAPI application
from app.docs.openapi import tags_metadata  # noqa: E402

app = FastAPI(
    title="SOIT API",
    description="SOIT LLM Development Platform API",
    version=app_settings.platform_version,
    openapi_url="/api/v1/openapi.json",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
    tags_metadata=tags_metadata,
    # Function-scoped, so its exit runs before the response is sent: the
    # request's unit of work is committed by the time a client sees the reply.
    dependencies=[Depends(commit_unit_of_work, scope="function")],
)

from app.infra.telemetry import configure_telemetry  # noqa: E402

configure_telemetry(app)

# Setup tracing middleware before app startup
app.add_middleware(TracingMiddleware)
# Add middleware (order matters: first added is last executed)
app.add_middleware(ErrorHandlerMiddleware)
app.add_middleware(ResponseEnvelopeMiddleware)
app.add_middleware(RequestIdMiddleware)

def cors_origin_options(origins: list[str]) -> dict[str, Any]:
    """CORS origin options for ``CORS_ALLOWED_ORIGINS``.

    A wildcard never comes with credentials. Starlette answers ``*`` with
    credentials by echoing whatever Origin asked, which would let any site
    make credentialed calls; this used to be the only behavior, because the
    setting it read did not exist.
    """
    cleaned = [origin.strip().rstrip("/") for origin in origins if origin.strip()]
    if "*" in cleaned:
        return {"allow_origins": ["*"], "allow_credentials": False}
    return {"allow_origins": cleaned, "allow_credentials": bool(cleaned)}


app.add_middleware(
    CORSMiddleware,
    **cors_origin_options(app_settings.cors_allowed_origins),
    allow_methods=["*"],
    allow_headers=["*"],
    # A browser only reads the headers named here from a cross-origin
    # response: the file name of a download, the ledger contract of an export,
    # the digest of an evidence bundle, the run a gateway call became, and
    # the idempotency key a tool call can be continued with.
    expose_headers=[
        "Content-Disposition",
        "X-SOIT-Ledger-Schema",
        "X-SOIT-Evidence-SHA256",
        "X-SOIT-Run-Id",
        "Idempotency-Key",
    ],
)


# Exception handlers ensure consistent error envelopes across dependencies and routes.
def _resolve_trace_ids(request: Request) -> tuple[str | None, str | None]:
    log_ctx = get_log_context()
    request_id = getattr(request.state, "request_id", None) or log_ctx.get("request_id")
    run_id = getattr(request.state, "run_id", None) or log_ctx.get("run_id")
    return request_id, run_id


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    status_to_code = {
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        409: "CONFLICT",
        429: "RATE_LIMIT_EXCEEDED",
        500: "INTERNAL_ERROR",
        503: "SERVICE_UNAVAILABLE",
    }
    error_code = status_to_code.get(exc.status_code, "HTTP_ERROR")
    request_id, run_id = _resolve_trace_ids(request)
    envelope = error_envelope(
        code=error_code,
        message=str(exc.detail) if exc.detail else f"HTTP {exc.status_code}",
        request_id=request_id,
        run_id=run_id,
    )
    return error_response(request.url.path, exc.status_code, envelope)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = []
    for error in exc.errors():
        errors.append({
            "field": ".".join(str(loc) for loc in error.get("loc", [])),
            "message": error.get("msg", "Validation error"),
            "type": error.get("type", "validation_error"),
        })
    request_id, run_id = _resolve_trace_ids(request)
    envelope = error_envelope(
        code="VALIDATION_ERROR",
        message="Request validation failed",
        details={"errors": errors},
        request_id=request_id,
        run_id=run_id,
    )
    return error_response(request.url.path, 400, envelope)


@app.exception_handler(KernelError)
async def kernel_exception_handler(request: Request, exc: KernelError) -> JSONResponse:
    error_code = exc.code
    status_code = ERROR_CODE_TO_STATUS.get(error_code, 500)
    request_id, run_id = _resolve_trace_ids(request)
    message, details = exc.message, exc.details
    # A refused tool call names the run it opened, as an id correlates any error.
    cited_run = (exc.details or {}).get("run_id")
    if run_id is None and isinstance(cited_run, str):
        run_id = cited_run
    if error_code not in ERROR_CODE_TO_STATUS and not in_development():
        # A code without a status of its own answers 500, and some of those
        # codes carry the text of the exception they wrap (a secret store,
        # storage or vector database failure). Outside development the client
        # gets the code and the request id; the message stays in this log line.
        logger.error(
            "KernelError %s: %s",
            error_code,
            exc.message,
            exc_info=exc,
            extra={"error_code": error_code, "request_id": request_id},
        )
        message, details = "Internal server error", {}
    envelope = error_envelope(
        code=error_code,
        message=message,
        details=details,
        request_id=request_id,
        run_id=run_id,
    )
    return error_response(
        request.url.path,
        status_code,
        envelope,
        headers=retry_after_headers(error_code, exc.details),
    )


# Register routers
from app.api.anthropic.router import router as anthropic_router  # noqa: E402
from app.api.mcp.router import router as mcp_router  # noqa: E402
from app.api.mcp.router import well_known_router as mcp_well_known_router  # noqa: E402
from app.api.openai.router import router as openai_router  # noqa: E402
from app.api.v1.agent.router import router as agent_router  # noqa: E402
from app.api.v1.agent.thread_router import router as thread_router  # noqa: E402
from app.api.v1.attachments.router import router as attachments_router  # noqa: E402
from app.api.v1.billing.router import router as billing_router  # noqa: E402
from app.api.v1.diagnostics.router import router as diagnostics_router  # noqa: E402
from app.api.v1.embeddings.router import router as embeddings_router  # noqa: E402
from app.api.v1.evaluation.router import router as evaluation_router  # noqa: E402
from app.api.v1.exports.router import router as exports_router  # noqa: E402
from app.api.v1.health.router import router as health_router  # noqa: E402
from app.api.v1.identity.router import router as identity_router  # noqa: E402
from app.api.v1.images.router import router as images_router  # noqa: E402
from app.api.v1.knowledge.router import router as knowledge_router  # noqa: E402
from app.api.v1.modelhub.router import router as modelhub_router  # noqa: E402
from app.api.v1.notification.router import router as notification_router  # noqa: E402
from app.api.v1.observe.router import router as observe_router  # noqa: E402
from app.api.v1.plugin.router import router as plugin_router  # noqa: E402
from app.api.v1.responses.router import router as responses_router  # noqa: E402
from app.api.v1.run.router import router as run_router  # noqa: E402
from app.api.v1.schedule.router import router as schedule_router  # noqa: E402
from app.api.v1.search.router import router as search_router  # noqa: E402
from app.api.v1.secrets.router import router as secrets_router  # noqa: E402
from app.api.v1.security.router import router as security_router  # noqa: E402
from app.api.v1.task.router import router as task_router  # noqa: E402
from app.api.v1.tools.router import router as tools_router  # noqa: E402
from app.api.v1.workflow.router import router as workflow_router  # noqa: E402
from app.docs.openapi import install_enveloped_openapi  # noqa: E402


# Register routers
def include_routes(target: FastAPI, role: str) -> None:
    """Register the routers a process with ``role`` serves.

    A gateway process serves the entry points external callers use (``/v1``,
    ``/mcp`` with its discovery metadata, ``/api/v1/tools``) and health.
    Everything else, the console's API and the background work, runs in a
    process with the default role.
    """
    if role == "gateway":
        target.include_router(health_router, tags=["health"])
        target.include_router(tools_router, prefix="/api/v1/tools", tags=["tools"])
        target.include_router(openai_router, prefix="/v1", tags=["openai-compatible"])
        target.include_router(anthropic_router, prefix="/v1", tags=["anthropic-compatible"])
        target.include_router(mcp_router, prefix="/mcp", tags=["mcp"])
        target.include_router(mcp_well_known_router, tags=["mcp"])
        return
    target.include_router(identity_router, prefix="/api/v1", tags=["identity"])
    target.include_router(workflow_router, prefix="/api/v1/workflows", tags=["workflows"])
    target.include_router(knowledge_router, prefix="/api/v1/knowledge", tags=["knowledge"])
    target.include_router(modelhub_router, prefix="/api/v1/modelhub", tags=["modelhub"])
    target.include_router(plugin_router, prefix="/api/v1/plugins", tags=["plugins"])
    target.include_router(observe_router, prefix="/api/v1/observe", tags=["observe"])
    target.include_router(run_router, prefix="/api/v1/runs", tags=["runs"])
    target.include_router(security_router, prefix="/api/v1/security", tags=["security"])
    target.include_router(secrets_router, prefix="/api/v1/secrets", tags=["secrets"])
    target.include_router(health_router, tags=["health"])
    target.include_router(agent_router, prefix="/api/v1/agents", tags=["agents"])
    target.include_router(task_router, prefix="/api/v1/tasks", tags=["tasks"])
    target.include_router(schedule_router, prefix="/api/v1/schedules", tags=["schedules"])
    target.include_router(thread_router, prefix="/api/v1/threads", tags=["threads"])
    target.include_router(evaluation_router, prefix="/api/v1/evaluations", tags=["evaluations"])
    target.include_router(diagnostics_router, prefix="/api/v1/diagnostics", tags=["diagnostics"])
    target.include_router(search_router, prefix="/api/v1/search", tags=["search"])
    target.include_router(notification_router, prefix="/api/v1/notifications", tags=["notifications"])
    target.include_router(responses_router, prefix="/api/v1/responses", tags=["responses"])
    target.include_router(images_router, prefix="/api/v1/images", tags=["images"])
    target.include_router(embeddings_router, prefix="/api/v1/embeddings", tags=["embeddings"])
    target.include_router(attachments_router, prefix="/api/v1/attachments", tags=["attachments"])
    target.include_router(billing_router, prefix="/api/v1/billing", tags=["billing"])
    target.include_router(exports_router, prefix="/api/v1/exports", tags=["exports"])
    target.include_router(tools_router, prefix="/api/v1/tools", tags=["tools"])
    target.include_router(openai_router, prefix="/v1", tags=["openai-compatible"])
    target.include_router(anthropic_router, prefix="/v1", tags=["anthropic-compatible"])
    target.include_router(mcp_router, prefix="/mcp", tags=["mcp"])
    target.include_router(mcp_well_known_router, tags=["mcp"])


include_routes(app, app_settings.soit_role)

# The license decides the edition before extension packages mount, so they
# read the entitlements it grants.
from dataclasses import replace as _replace  # noqa: E402

from app.kernel.entitlements.edition import set_current_edition  # noqa: E402
from app.wiring.edition import resolve_edition  # noqa: E402
from app.wiring.extensions import mount_extensions  # noqa: E402

_edition = resolve_edition(app_settings)
set_current_edition(_replace(_edition, extensions=mount_extensions(app, app_settings)))

install_enveloped_openapi(app)

@app.get("/")
async def root():
    """Root endpoint."""
    return {"message": "SOIT API", "version": app_settings.platform_version}
