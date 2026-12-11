"""Run the transactional outbox dispatcher as a dedicated process."""

from __future__ import annotations

import asyncio
import logging
import sys

from prometheus_client import start_http_server

from app.infra.db.session import get_async_session_local
from app.infra.telemetry import configure_telemetry
from app.kernel.events.dispatcher import OutboxDispatcherService
from app.kernel.events.retention import OutboxRetentionService
from app.kernel.observe.audit_chain import AuditChainSealer
from app.kernel.observe.logging import setup_logging
from app.kernel.observe.usage_aggregates import UsageAggregateReconciler
from app.modules.plugin.runtime.loader import PluginRuntimeLoader
from app.settings.settings import settings
from app.wiring.outbox_handlers import get_outbox_registry, register_outbox_handlers
from app.wiring.production_checks import verify_production_dependencies

logger = logging.getLogger(__name__)


async def main() -> None:
    """Validate dependencies, register consumers, and start polling."""
    setup_logging()
    settings.validate_runtime_requirements()
    await verify_production_dependencies()
    configure_telemetry(service_name="soit-outbox-dispatcher")
    PluginRuntimeLoader().load_all()
    register_outbox_handlers()
    metrics_port = max(1, int(settings.outbox_dispatcher_metrics_port))
    start_http_server(metrics_port, addr="0.0.0.0")
    service = OutboxDispatcherService(
        get_outbox_registry(),
        db_factory=get_async_session_local(),
        batch_limit=max(1, int(settings.outbox_dispatcher_batch_limit)),
        max_dispatch_attempts=max(1, int(settings.outbox_dispatcher_max_attempts)),
        lease_seconds=max(1, int(settings.outbox_dispatcher_lease_seconds)),
    )
    logger.info(
        "Starting dedicated outbox dispatcher",
        extra={
            "worker_id": service.worker_id,
            "batch_limit": service.batch_limit,
            "lease_seconds": service.lease_seconds,
            "metrics_port": metrics_port,
        },
    )
    retention = OutboxRetentionService(
        get_async_session_local(),
        retention_days=int(settings.outbox_retention_days),
        batch_size=int(settings.outbox_retention_batch_size),
    )
    await asyncio.gather(
        service.run_loop(
            poll_interval_seconds=max(0.05, float(settings.outbox_dispatcher_poll_interval))
        ),
        retention.run_loop(
            interval_seconds=float(settings.outbox_retention_interval_seconds)
        ),
        AuditChainSealer(get_async_session_local()).run_loop(
            interval_seconds=float(settings.audit_chain_seal_interval_seconds)
        ),
        UsageAggregateReconciler(get_async_session_local()).run_loop(
            interval_seconds=float(settings.usage_reconcile_interval_seconds)
        ),
    )


if __name__ == "__main__":
    if sys.platform == "win32":
        # psycopg's async driver refuses the Proactor loop (see serve_dev.py).
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
