"""ingest_worker

Run knowledge ingest worker loop.
"""

import asyncio
import sys

from app.infra.telemetry import configure_telemetry
from app.modules.knowledge.runtime.ingest_worker import GlobalKnowledgeIngestWorker
from app.modules.knowledge.runtime.sync_worker import GlobalKnowledgeSyncWorker
from app.settings.settings import settings
from app.wiring.production_checks import verify_production_dependencies


async def main() -> None:
    """Start knowledge ingest worker."""
    import logging
    logging.basicConfig(level=settings.log_level or "INFO")
    settings.validate_runtime_requirements()
    await verify_production_dependencies()
    configure_telemetry(service_name="soit-knowledge-worker")
    print(
        f"Starting ingest worker: poll_interval={max(0.1, settings.knowledge_ingest_worker_poll_interval)} "
        f"max_tasks={settings.knowledge_ingest_worker_max_tasks} "
        f"concurrency={settings.knowledge_ingest_worker_concurrency} "
        f"heartbeat={settings.knowledge_ingest_worker_heartbeat_seconds}",
        flush=True,
    )
    logging.getLogger(__name__).info(
        "Starting ingest worker: poll_interval=%s max_tasks=%s concurrency=%s heartbeat=%s",
        max(0.1, settings.knowledge_ingest_worker_poll_interval),
        settings.knowledge_ingest_worker_max_tasks,
        settings.knowledge_ingest_worker_concurrency,
        settings.knowledge_ingest_worker_heartbeat_seconds,
    )
    worker = GlobalKnowledgeIngestWorker()
    loops = [
        worker.run_loop(
            poll_interval=max(0.1, settings.knowledge_ingest_worker_poll_interval),
            # A dedicated worker container must keep draining the queue; a positive
            # limit is only for bounded runs such as tests and one-shot drains.
            max_tasks=settings.knowledge_ingest_worker_max_tasks or None,
            concurrency=settings.knowledge_ingest_worker_concurrency,
            heartbeat_interval=settings.knowledge_ingest_worker_heartbeat_seconds,
        )
    ]
    if settings.knowledge_sync_worker_enabled:
        # Connector syncs hand their documents to the ingest loop above, so the
        # two run together.
        loops.append(
            GlobalKnowledgeSyncWorker().run_loop(
                poll_interval=max(0.1, settings.knowledge_sync_worker_poll_interval),
                concurrency=settings.knowledge_sync_worker_concurrency,
                heartbeat_interval=settings.knowledge_ingest_worker_heartbeat_seconds,
            )
        )
    await asyncio.gather(*loops)


if __name__ == "__main__":
    if sys.platform == "win32":
        # psycopg's async driver refuses the Proactor loop (see serve_dev.py).
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
