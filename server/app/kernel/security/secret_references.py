"""secret_references

Decide who may name a workspace secret in a tool call's arguments.

A tool call may carry ``{"secret_id": "..."}`` references that the tool
gateway resolves just before the call, so whoever writes the arguments picks
which secret a tool receives and, through the tool, where it is sent. That is
safe only where the arguments come from configuration a person wrote:

- arguments a model writes are refused, since a model follows its prompt,
  which documents, web pages and tool results reach. MCP clients are
  model-driven by design, so their arguments count as a model's;
- arguments an outside caller sends to the tools API may name only the
  secrets its API key lists, which only a workspace owner or admin can grant.
  A caller without a key names none.

The secret should otherwise be bound where the tool is configured, so that a
caller invokes the tool and never chooses its credential.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from app.kernel.contracts.context import RequestContext

ArgumentsFrom = Literal["model", "caller"]
"""Who wrote a call's arguments, when not configuration: a model, or an outside caller."""


@dataclass(frozen=True)
class SecretReferenceRefusal:
    reason: str
    message: str
    secret_id: str | None = None


def referenced_secret_ids(value: Any) -> list[str]:
    """Every ``secret_id`` the arguments reference, in order, once each."""

    found: list[str] = []

    def walk(item: Any) -> None:
        if isinstance(item, dict):
            if "secret_id" in item:
                secret_id = item.get("secret_id")
                text = str(secret_id) if secret_id is not None else ""
                if text not in found:
                    found.append(text)
                return
            for child in item.values():
                walk(child)
        elif isinstance(item, list):
            for child in item:
                walk(child)

    walk(value)
    return found


def refuse_secret_reference(
    ctx: RequestContext, arguments: Any, *, arguments_from: ArgumentsFrom | None
) -> SecretReferenceRefusal | None:
    """Why ``arguments`` may not reference the secrets they name, or None if they may."""

    if arguments_from is None:
        return None
    secret_ids = referenced_secret_ids(arguments)
    if not secret_ids:
        return None
    if arguments_from == "model":
        return SecretReferenceRefusal(
            reason="secret_reference_from_model",
            message="A model may not reference a secret in a tool call",
        )
    for secret_id in secret_ids:
        if not ctx.may_reference_secret(secret_id):
            return SecretReferenceRefusal(
                reason="secret_not_allowed",
                message=(
                    "This API key may not reference this secret"
                    if ctx.api_key_id
                    else "Only an API key that lists a secret may reference it in a tool call"
                ),
                secret_id=secret_id,
            )
    return None
