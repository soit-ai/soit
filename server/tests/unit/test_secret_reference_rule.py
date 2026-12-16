"""The rule that decides who may name a workspace secret in tool arguments."""

from __future__ import annotations

from app.kernel.contracts.context import RequestContext
from app.kernel.security.secret_references import (
    referenced_secret_ids,
    refuse_secret_reference,
)

ARGS = {"auth": {"secret_id": "sec_a"}, "rows": [{"key": {"secret_id": "sec_b"}}, {"secret_id": "sec_a"}]}


def _ctx(**fields) -> RequestContext:
    return RequestContext(tenant_id="t", workspace_id="w", user_id="u", **fields)


def test_every_reference_is_found_once_in_order() -> None:
    assert referenced_secret_ids(ARGS) == ["sec_a", "sec_b"]
    assert referenced_secret_ids({"plain": "value", "list": [1, "two"]}) == []


def test_configured_arguments_may_name_any_secret() -> None:
    assert refuse_secret_reference(_ctx(), ARGS, arguments_from=None) is None


def test_a_models_arguments_may_name_none_whatever_the_key_lists() -> None:
    ctx = _ctx(api_key_id="key_1", allowed_secrets=frozenset({"sec_a", "sec_b"}))

    refusal = refuse_secret_reference(ctx, ARGS, arguments_from="model")

    assert refusal is not None and refusal.reason == "secret_reference_from_model"


def test_a_caller_may_name_only_what_its_key_lists() -> None:
    partial = _ctx(api_key_id="key_1", allowed_secrets=frozenset({"sec_a"}))
    full = _ctx(api_key_id="key_1", allowed_secrets=frozenset({"sec_a", "sec_b"}))

    refusal = refuse_secret_reference(partial, ARGS, arguments_from="caller")

    assert refusal is not None
    assert (refusal.reason, refusal.secret_id) == ("secret_not_allowed", "sec_b")
    assert refuse_secret_reference(full, ARGS, arguments_from="caller") is None
    assert refuse_secret_reference(partial, {"plain": 1}, arguments_from="caller") is None


def test_a_caller_without_a_key_may_name_none() -> None:
    refusal = refuse_secret_reference(_ctx(), {"secret_id": "sec_a"}, arguments_from="caller")

    assert refusal is not None and refusal.reason == "secret_not_allowed"
    assert "API key" in refusal.message
