"""schedule_worker

Run the schedule worker loop in its own process.

Separate from the API for the same reason the outbox dispatcher is: a scheduler
that shares a process with request handling competes with it, and an API
restart should not be a gap in when jobs fire. Several replicas may run this;
the claim ensures each occurrence fires once.
"""

import asyncio
import logging
import sys

from app.infra.db.session import get_async_session_local
from app.infra.telemetry import configure_telemetry
from app.settings.settings import settings
from app.wiring.production_checks import verify_production_dependencies
from app.wiring.schedule_worker import ScheduleWorker


async def main() -> None:
    """Start the schedule worker."""
    logging.basicConfig(level=settings.log_level or "INFO")
    settings.validate_runtime_requirements()
    await verify_production_dependencies()
    configure_telemetry(service_name="soit-scheduler")
    poll_interval = max(1.0, float(settings.schedule_worker_poll_interval))
    logging.getLogger(__name__).info(
        "Starting schedule worker: poll_interval=%s lease_seconds=%s",
        poll_interval,
        settings.schedule_worker_lease_seconds,
    )
    worker = ScheduleWorker(
        lambda: get_async_session_local()(),
        lease_seconds=int(settings.schedule_worker_lease_seconds),
    )
    await worker.run_loop(poll_interval=poll_interval)


if __name__ == "__main__":
    if sys.platform == "win32":
        # psycopg's async driver refuses the Proactor loop (see serve_dev.py).
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
