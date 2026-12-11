"""Production refuses the dev-mode Vault the full topology starts.

A dev server keeps secret values in memory and loses every one on restart,
and the compose files ship its root token. The settings refuse that token
without a network call; at startup every process also asks the server what
storage it runs on, which catches a dev server whose token was changed, and
whether it is initialized and unsealed, which every secret call needs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import app.adapters.secrets.vault as vault_adapter
import app.wiring.production_checks as checks
from app.adapters.secrets.vault import VaultServerStatus
from app.settings.settings import settings
from tests.unit.test_settings_runtime import _production_settings

SERVER = Path(__file__).resolve().parents[2]


def test_production_refuses_the_shipped_dev_root_token() -> None:
    with pytest.raises(ValueError, match="dev-mode Vault root token"):
        _production_settings(vault_token="soit-vault-root").validate_runtime_requirements()
    _production_settings(vault_token="a-real-token").validate_runtime_requirements()


def test_the_shipped_token_is_fine_outside_production() -> None:
    _production_settings(environment="local", vault_token="soit-vault-root").validate_runtime_requirements()


def _status(
    storage: str | None = "raft", *, initialized: bool | None = True, sealed: bool | None = False
) -> VaultServerStatus:
    return VaultServerStatus(storage_type=storage, initialized=initialized, sealed=sealed)


def _reporting(monkeypatch: pytest.MonkeyPatch, status: VaultServerStatus | Exception) -> list[str]:
    asked: list[str] = []

    def read(url: str) -> VaultServerStatus:
        asked.append(url)
        if isinstance(status, Exception):
            raise status
        return status

    monkeypatch.setattr(checks, "read_server_status", read)
    monkeypatch.setattr(settings, "vault_url", "http://vault.internal:8200")
    monkeypatch.setattr(settings, "environment", "production")
    return asked


@pytest.mark.asyncio
async def test_production_refuses_a_vault_that_keeps_values_in_memory(monkeypatch) -> None:
    _reporting(monkeypatch, _status("inmem"))

    with pytest.raises(RuntimeError, match="dev-mode Vault"):
        await checks.verify_production_dependencies()


@pytest.mark.asyncio
@pytest.mark.parametrize("storage", ["raft", "file", "consul", None])
async def test_production_starts_against_a_vault_with_storage(monkeypatch, storage) -> None:
    asked = _reporting(monkeypatch, _status(storage))

    await checks.verify_production_dependencies()

    assert asked == ["http://vault.internal:8200"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "says"),
    [
        (_status("file", initialized=False, sealed=True), "not initialized"),
        (_status("raft", sealed=True), "is sealed"),
    ],
)
async def test_production_refuses_a_vault_that_cannot_answer_yet(monkeypatch, status, says) -> None:
    # Started anyway, the process would fail the first secret it reads or writes.
    _reporting(monkeypatch, status)

    with pytest.raises(RuntimeError, match=says):
        await checks.verify_production_dependencies()


@pytest.mark.asyncio
async def test_a_vault_that_omits_its_state_is_not_refused_for_it(monkeypatch) -> None:
    _reporting(monkeypatch, _status("raft", initialized=None, sealed=None))

    await checks.verify_production_dependencies()


@pytest.mark.asyncio
async def test_an_unreachable_vault_fails_production_closed(monkeypatch) -> None:
    _reporting(monkeypatch, ConnectionError("refused"))

    with pytest.raises(RuntimeError, match="could not reach Vault"):
        await checks.verify_production_dependencies()


@pytest.mark.asyncio
async def test_other_environments_do_not_ask_vault(monkeypatch) -> None:
    asked = _reporting(monkeypatch, _status("inmem"))
    monkeypatch.setattr(settings, "environment", "local")

    await checks.verify_production_dependencies()

    assert asked == []


def test_the_status_comes_from_the_unauthenticated_seal_status(monkeypatch) -> None:
    made: list[dict[str, Any]] = []

    class _Sys:
        def __init__(self, status: Any) -> None:
            self.status = status

        def read_seal_status(self) -> Any:
            return self.status

    def client(status: Any):
        def make(**kwargs: Any):
            made.append(kwargs)
            return type("Client", (), {"sys": _Sys(status)})()

        return make

    # Vault 1.16.3's answers, trimmed: a dev server, then a fresh file-backed one.
    monkeypatch.setattr(
        vault_adapter.hvac,
        "Client",
        client({"type": "shamir", "initialized": True, "sealed": False, "storage_type": "inmem"}),
    )
    assert vault_adapter.read_server_status("http://vault:8200") == _status("inmem")
    assert made == [{"url": "http://vault:8200", "timeout": 5.0}]

    monkeypatch.setattr(
        vault_adapter.hvac,
        "Client",
        client({"type": "shamir", "initialized": False, "sealed": True, "storage_type": "file"}),
    )
    assert vault_adapter.read_server_status("http://vault:8200") == _status(
        "file", initialized=False, sealed=True
    )

    monkeypatch.setattr(vault_adapter.hvac, "Client", client({}))
    assert vault_adapter.read_server_status("http://vault:8200") == _status(
        None, initialized=None, sealed=None
    )


@pytest.mark.parametrize(
    "entrypoint",
    [
        "app/main.py",
        "scripts/combined_worker.py",
        "scripts/ingest_worker.py",
        "scripts/outbox_dispatcher.py",
        "scripts/response_interaction_worker.py",
        "scripts/schedule_worker.py",
    ],
)
def test_every_long_running_process_checks_before_it_starts(entrypoint: str) -> None:
    source = (SERVER / entrypoint).read_text(encoding="utf-8")

    assert "validate_runtime_requirements()" in source
    assert "await verify_production_dependencies()" in source
