"""The gateway governs the functions a caller offers and attributes its calls.

A caller of the OpenAI- or Anthropic-compatible gateway runs the functions it
declares itself, so the key decides which functions may be offered to the
model. Every run a call opens records the session the caller named and the
end user it acts for, so one external agent's calls can be found together.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlmodel import func, select
from starlette.requests import Request

import app.middleware.auth as auth
from app.kernel.commons.errors import ValidationError
from app.kernel.contracts.context import RequestContext, correlation_id
from app.kernel.runtime.db.models.runs import Run
from app.main import app
from app.middleware.auth import get_current_context

MODEL = "model:test:chat"
SHELL = {"type": "function", "function": {"name": "Bash", "parameters": {"type": "object"}}}
READ = {"type": "function", "function": {"name": "Read", "parameters": {"type": "object"}}}


@contextmanager
def _calling_as(ctx: RequestContext, **changes: Any) -> Iterator[None]:
    changed = dataclasses.replace(ctx, **changes)
    app.dependency_overrides[get_current_context] = lambda: changed
    try:
        yield
    finally:
        app.dependency_overrides[get_current_context] = lambda: ctx


async def _run(async_db, run_id: str) -> Run:
    run = await async_db.get(Run, run_id)
    assert run is not None
    await async_db.refresh(run)
    return run


async def _run_count(async_db) -> int:
    return (await async_db.exec(select(func.count()).select_from(Run))).one()


def test_a_tool_list_naming_functions_restricts_functions_only() -> None:
    base = RequestContext(tenant_id="t", workspace_id="w", user_id="u")

    assert base.may_declare_function("Bash")
    tools_only = dataclasses.replace(base, allowed_tools=frozenset({"tool:http:request"}))
    # Keys made before functions could be listed keep offering any function.
    assert tools_only.may_declare_function("Bash")
    functions = dataclasses.replace(
        base, allowed_tools=frozenset({"tool:http:request", "function:Read"})
    )
    assert functions.may_declare_function("Read")
    assert not functions.may_declare_function("Bash")


def test_a_correlation_id_is_one_printable_token() -> None:
    assert correlation_id("  sess-42 ", field="x") == "sess-42"
    assert correlation_id("", field="x") is None
    assert correlation_id(None, field="x") is None
    for bad in ("two words", "line\nbreak", "x" * 129, "naïve"):
        with pytest.raises(ValidationError):
            correlation_id(bad, field="x")


@pytest.mark.asyncio
async def test_an_undeclarable_function_is_refused_before_a_run_opens(
    async_client, async_db, ctx: RequestContext
) -> None:
    before = await _run_count(async_db)
    with _calling_as(ctx, allowed_tools=frozenset({"function:Read"})):
        response = await async_client.post(
            "/v1/chat/completions",
            json={
                "model": MODEL,
                "messages": [{"role": "user", "content": "clean up"}],
                "tools": [READ, SHELL],
            },
        )

    assert response.status_code == 403
    assert response.json()["error"]["type"] == "permission_error"
    assert await _run_count(async_db) == before


@pytest.mark.asyncio
async def test_a_listed_function_is_offered(async_client, ctx: RequestContext) -> None:
    with _calling_as(ctx, allowed_tools=frozenset({"function:Read"})):
        response = await async_client.post(
            "/v1/chat/completions",
            json={"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "tools": [READ]},
        )

    assert response.status_code == 200


@pytest.mark.asyncio
async def test_the_anthropic_gateway_refuses_an_undeclarable_function(
    async_client, ctx: RequestContext
) -> None:
    with _calling_as(ctx, allowed_tools=frozenset({"function:Read"})):
        response = await async_client.post(
            "/v1/messages",
            json={
                "model": MODEL,
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "clean up"}],
                "tools": [{"name": "Bash", "input_schema": {"type": "object"}}],
            },
        )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_runs_record_the_session_and_the_end_user_the_caller_names(
    async_client, async_db, ctx: RequestContext
) -> None:
    with _calling_as(ctx, session_id="sess-7"):
        named = await async_client.post(
            "/v1/chat/completions",
            json={"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "user": "alice@example.com"},
        )
        anthropic = await async_client.post(
            "/v1/messages",
            json={
                "model": MODEL,
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "hi"}],
                "metadata": {"user_id": "bob"},
            },
        )
    with _calling_as(ctx, session_id="sess-7", end_user_id="carol"):
        # A header names the end user for every call; the body does not override it.
        headed = await async_client.post(
            "/v1/chat/completions",
            json={"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "user": "alice@example.com"},
        )
    # The field was ignored before it was recorded, so free text is kept as
    # a digest rather than refused.
    spaced = await async_client.post(
        "/v1/chat/completions",
        json={"model": MODEL, "messages": [{"role": "user", "content": "hi"}], "user": "Alice Smith"},
    )

    runs = [await _run(async_db, r.headers["x-soit-run-id"]) for r in (named, anthropic, headed, spaced)]
    assert [(run.session_id, run.end_user_id) for run in runs[:3]] == [
        ("sess-7", "alice@example.com"),
        ("sess-7", "bob"),
        ("sess-7", "carol"),
    ]
    assert runs[3].session_id is None
    assert runs[3].end_user_id is not None and runs[3].end_user_id.startswith("sha256:")

    listed = await async_client.get("/api/v1/runs", params={"session_id": "sess-7"})
    assert listed.status_code == 200
    items = listed.json()["data"]["items"]
    assert {item["id"] for item in items} == {run.id for run in runs[:3]}
    assert all(item["session_id"] == "sess-7" for item in items)


class _Resolver:
    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx

    async def resolve_from_request(self, request, **kwargs: Any) -> RequestContext:
        return self.ctx


def _request(headers: dict[str, str]) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/v1/chat/completions",
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        }
    )


@pytest.mark.asyncio
async def test_the_session_and_end_user_headers_reach_the_context(
    monkeypatch, ctx: RequestContext
) -> None:
    monkeypatch.setattr(auth, "get_context_resolver", lambda: _Resolver(ctx))

    resolved = await get_current_context(
        _request({"X-SOIT-Session-Id": "sess-9", "X-SOIT-End-User": "dana"}), None, None, None
    )

    assert (resolved.session_id, resolved.end_user_id) == ("sess-9", "dana")
    assert resolved.user_id == ctx.user_id


@pytest.mark.asyncio
async def test_a_malformed_session_header_is_the_callers_mistake(monkeypatch, ctx: RequestContext) -> None:
    monkeypatch.setattr(auth, "get_context_resolver", lambda: _Resolver(ctx))

    with pytest.raises(ValidationError):
        await get_current_context(_request({"X-SOIT-Session-Id": "two words"}), None, None, None)

