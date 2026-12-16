"""A request context survives the JSON columns that resume work later."""

from __future__ import annotations

import json

import orjson

from app.infra.db.session import json_column_serializer
from app.kernel.contracts.context import RequestContext


def test_a_credential_context_survives_a_json_column() -> None:
    ctx = RequestContext(
        tenant_id="t",
        workspace_id="w",
        user_id="u",
        workspace_role="Dev",
        scopes=frozenset({"write", "read"}),
        api_key_id="key_1",
        allowed_tools=frozenset({"tool:http:request", "tool:function:time_now"}),
        allowed_secrets=frozenset({"sec_b", "sec_a"}),
    )

    stored = orjson.loads(json_column_serializer(ctx.to_json()))

    assert stored["scopes"] == ["read", "write"]
    assert stored["allowed_tools"] == ["tool:function:time_now", "tool:http:request"]
    assert stored["allowed_secrets"] == ["sec_a", "sec_b"]
    assert RequestContext.from_json(stored) == ctx


def test_a_session_context_round_trips() -> None:
    ctx = RequestContext(tenant_id="t", workspace_id="w", user_id="u", llm_daily_quota=5)

    assert RequestContext.from_json(json.loads(json.dumps(ctx.to_json()))) == ctx


def test_fields_written_by_a_newer_release_are_ignored() -> None:
    restored = RequestContext.from_json(
        {"tenant_id": "t", "workspace_id": "w", "user_id": "u", "added_later": 1}
    )

    assert (restored.tenant_id, restored.workspace_id, restored.user_id) == ("t", "w", "u")


def test_a_record_without_a_context_says_so_instead_of_failing_obscurely() -> None:
    import pytest

    from app.kernel.commons.errors import ValidationError

    for stored in ({}, {"tenant_id": "t", "workspace_id": "w"}, {"tenant_id": "t", "user_id": "u"}):
        with pytest.raises(ValidationError) as refused:
            RequestContext.from_json(stored)
        assert refused.value.details["reason"] == "request_context_missing"


def test_the_bookkeeping_context_holds_no_role() -> None:
    ctx = RequestContext.system("t", "w", on_behalf_of="usr_1")

    assert (ctx.user_id, ctx.principal_kind) == ("usr_1", "system")
    assert ctx.tenant_role is None and ctx.workspace_role is None
    assert not ctx.can_govern() and not ctx.is_tenant_admin()
    assert RequestContext.system("t", "w").user_id == "system"


def test_a_task_with_no_stored_context_is_moved_by_the_bookkeeping_context() -> None:
    from types import SimpleNamespace

    from app.kernel.runtime.tasks import on_task_outbox
    from app.wiring import task_drivers

    task = SimpleNamespace(tenant_id="t", workspace_id="w", created_by="usr_1")
    snapshot = SimpleNamespace(request_context_json={})

    for ctx in (task_drivers._context(task, snapshot), on_task_outbox._system_context(task)):  # type: ignore[arg-type]
        assert ctx.principal_kind == "system"
        assert ctx.workspace_role is None and ctx.tenant_role is None
