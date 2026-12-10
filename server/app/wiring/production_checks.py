"""Checks production makes against live dependencies before it serves.

``Settings.validate_runtime_requirements`` refuses what the configuration
alone shows to be unsafe. What only the dependency itself can say is asked
here, once, by the API and by every worker process as they start.
"""

from __future__ import annotations

import logging
from functools import partial

import anyio

from app.adapters.secrets.vault import read_storage_type
from app.settings.settings import settings

logger = logging.getLogger(__name__)

DEV_VAULT_STORAGE_TYPE = "inmem"
"""The storage a ``vault server -dev`` reports: memory, emptied on restart."""


async def verify_production_dependencies() -> None:
    """Refuse to start production against a dependency that would lose data."""
    if (settings.environment or "").strip().lower() != "production":
        return
    await _verify_vault_is_durable()


async def _verify_vault_is_durable() -> None:
    # The settings check has already refused any other backend in production.
    url = settings.vault_url or ""
    try:
        storage = await anyio.to_thread.run_sync(partial(read_storage_type, url))
    except Exception as exc:  # noqa: BLE001 - any failure leaves Vault unconfirmed
        raise RuntimeError(
            f"Production could not reach Vault at {url} to confirm it keeps secret values durably"
        ) from exc
    if storage == DEV_VAULT_STORAGE_TYPE:
        raise RuntimeError(
            "Production refuses a dev-mode Vault: it keeps secret values in memory and "
            "loses every one when it restarts. Point VAULT_URL at a Vault with persistent storage"
        )
    if storage is None:
        logger.warning(
            "Vault did not report its storage type; production cannot confirm it is not a dev server"
        )
