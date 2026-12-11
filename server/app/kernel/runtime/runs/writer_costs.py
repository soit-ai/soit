"""The cost rows of a run: one per metered call, with the pricing evidence
it was charged under, announced once through the outbox as ``cost.recorded``."""

import logging
from decimal import Decimal
from typing import Any

from app.kernel.commons.time import utc_now
from app.kernel.events.envelope import DomainEventEnvelope
from app.kernel.events.outbox_repo import OutboxRepository
from app.kernel.events.publisher import OutboxPublisher
from app.kernel.observe.event_types import ObserveEventType
from app.kernel.runtime.db.models.runs import RunCostEntry
from app.kernel.runtime.runs.writer_base import TraceWriterBase

logger = logging.getLogger(__name__)


def _json_safe(value: Any) -> Any:
    """Return a deterministic JSON-compatible copy of pricing evidence."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _build_pricing_snapshot(
    *,
    snapshot: dict[str, Any] | None,
    billing_basis: str,
    billed_quantity: Decimal,
    currency: str | None,
    amount: Decimal | None,
    provider: str | None,
    provider_id: str | None,
    provider_slug: str | None,
    provider_kind: str | None,
    model_ref: str | None,
    upstream_model: str | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    total_tokens: int | None,
    latency_ms: int | None = None,
) -> dict[str, Any]:
    """Complete the immutable pricing snapshot required on every cost row."""
    result = _json_safe(snapshot or {})
    if not isinstance(result, dict):
        result = {}

    result.setdefault("schema_version", 1)
    result.setdefault("source", "runtime")
    # Whether the row is priced is what its amount says, whatever a caller's
    # snapshot claims; an unpriced row says why, so it is never read as free.
    result["priced"] = amount is not None
    if amount is None:
        result.setdefault("reason", "no_price_source")
    result.setdefault("billing_basis", billing_basis)
    result.setdefault("billing_unit", billing_basis)
    result.setdefault("unit_size", 1)
    result.setdefault("rates", {})
    result.setdefault("configured_pricing", {})

    model = result.get("model")
    if not isinstance(model, dict):
        model = {}
    model.setdefault("requested", model_ref)
    model.setdefault("resolved", model_ref)
    model.setdefault("upstream", upstream_model)
    result["model"] = model

    provider_snapshot = result.get("provider")
    if not isinstance(provider_snapshot, dict):
        provider_snapshot = {}
    provider_snapshot.setdefault("name", provider)
    provider_snapshot.setdefault("id", provider_id)
    provider_snapshot.setdefault("slug", provider_slug)
    provider_snapshot.setdefault("kind", provider_kind)
    result["provider"] = provider_snapshot

    quantities = result.get("quantities")
    if not isinstance(quantities, dict):
        quantities = {}
    quantities.setdefault("quantity", format(billed_quantity, "f"))
    if prompt_tokens is not None:
        quantities.setdefault("prompt_tokens", prompt_tokens)
    if completion_tokens is not None:
        quantities.setdefault("completion_tokens", completion_tokens)
    if total_tokens is not None:
        quantities.setdefault("total_tokens", total_tokens)
    if latency_ms is not None:
        quantities.setdefault("latency_ms", latency_ms)
    result["quantities"] = quantities

    result["currency"] = currency
    result["amount"] = format(amount, "f") if amount is not None else None
    return result




class TraceWriterCosts(TraceWriterBase):
    async def record_cost(
        self,
        *,
        run_id: str,
        step_id: str | None,
        billing_basis: str,
        billed_quantity: Decimal | int | float,
        currency: str | None = None,
        amount: Decimal | int | float | None = None,
        pricing_snapshot_json: dict[str, Any] | None = None,
        provider: str | None = None,
        provider_id: str | None = None,
        provider_slug: str | None = None,
        provider_kind: str | None = None,
        model_ref: str | None = None,
        upstream_model: str | None = None,
        tool_ref: str | None = None,
        source_port: str | None = None,
        operation: str | None = None,
        source_ref: str | None = None,
        upstream_id: str | None = None,
        upstream_request_id: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        total_tokens: int | None = None,
        latency_ms: int | None = None,
        request_count: int | None = None,
        embedding_count: int | None = None,
        rerank_count: int | None = None,
        vector_count: int | None = None,
        storage_bytes: int | None = None,
    ) -> RunCostEntry:
        """Record one usage fact with optional monetary calculation evidence.

        One metered invocation produces exactly one row; the dedicated
        dimension columns (tokens, latency_ms, request_count, ...) carry the
        measured facts, while unit/quantity only describe the billing basis.
        """
        await self._require_scoped_run(run_id)
        if step_id:
            await self._require_scoped_step(run_id, step_id)

        qty = Decimal(str(billed_quantity))
        if qty < 0:
            raise ValueError("billed_quantity must not be negative")
        raw_amount = Decimal(str(amount)) if amount is not None else None
        if raw_amount is not None and raw_amount < 0:
            raise ValueError("Cost amount must not be negative")
        if raw_amount is not None and not currency:
            raise ValueError("Priced usage entries require a currency")
        for dimension_name, dimension_value in (
            ("latency_ms", latency_ms),
            ("request_count", request_count),
            ("embedding_count", embedding_count),
            ("rerank_count", rerank_count),
            ("vector_count", vector_count),
            ("storage_bytes", storage_bytes),
        ):
            if dimension_value is not None and dimension_value < 0:
                raise ValueError(f"{dimension_name} must not be negative")
        resolved_amount = raw_amount
        resolved_currency = currency if raw_amount is not None else None
        resolved_pricing_snapshot = _build_pricing_snapshot(
            snapshot=pricing_snapshot_json,
            billing_basis=billing_basis,
            billed_quantity=qty,
            currency=resolved_currency,
            amount=resolved_amount,
            provider=provider,
            provider_id=provider_id,
            provider_slug=provider_slug,
            provider_kind=provider_kind,
            model_ref=model_ref,
            upstream_model=upstream_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            latency_ms=latency_ms,
        )

        entry = RunCostEntry(
            run_id=run_id,
            step_id=step_id,
            tenant_id=self.ctx.tenant_id,
            workspace_id=self.ctx.workspace_id,
            currency=resolved_currency,
            amount=resolved_amount,
            pricing_snapshot_json=resolved_pricing_snapshot,
            billing_basis=billing_basis,
            billed_quantity=qty,
            provider=provider,
            provider_id=provider_id,
            provider_slug=provider_slug,
            provider_kind=provider_kind,
            model_ref=model_ref,
            upstream_model=upstream_model,
            tool_ref=tool_ref,
            source_port=source_port,
            operation=operation,
            source_ref=source_ref,
            upstream_id=upstream_id,
            upstream_request_id=upstream_request_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            latency_ms=latency_ms,
            request_count=request_count,
            embedding_count=embedding_count,
            rerank_count=rerank_count,
            vector_count=vector_count,
            storage_bytes=storage_bytes,
        )
        self.db.add(entry)
        await self.db.flush()

        cost_payload: dict[str, Any] = {
            "cost_entry_id": entry.id,
            "tenant_id": self.ctx.tenant_id,
            "run_id": entry.run_id,
            "step_id": entry.step_id,
            "billing_basis": entry.billing_basis,
            "billed_quantity": str(entry.billed_quantity),
            "currency": entry.currency,
            "amount": str(entry.amount),
            "pricing_snapshot_json": entry.pricing_snapshot_json,
            "provider": entry.provider,
            "provider_id": entry.provider_id,
            "provider_slug": entry.provider_slug,
            "provider_kind": entry.provider_kind,
            "model_ref": entry.model_ref,
            "upstream_model": entry.upstream_model,
            "tool_ref": entry.tool_ref,
            "source_port": entry.source_port,
            "operation": entry.operation,
            "source_ref": entry.source_ref,
            "upstream_id": entry.upstream_id,
            "upstream_request_id": entry.upstream_request_id,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "latency_ms": entry.latency_ms,
            "request_count": entry.request_count,
            "embedding_count": entry.embedding_count,
            "rerank_count": entry.rerank_count,
            "vector_count": entry.vector_count,
            "storage_bytes": entry.storage_bytes,
        }
        OutboxPublisher(OutboxRepository(self.db)).publish(
            DomainEventEnvelope(
                event_id=f"evt_cost_{entry.id}",
                event_type=ObserveEventType.COST_RECORDED,
                tenant_id=self.ctx.tenant_id,
                workspace_id=self.ctx.workspace_id,
                subject_type="cost_entry",
                subject_id=entry.id,
                run_id=entry.run_id,
                correlation_id=entry.run_id,
                producer="kernel.trace.writer",
                occurred_at=utc_now(),
                payload=cost_payload,
            )
        )
        await self.db.flush()

        self._emit_event(
            "cost.recorded",
            {
                "run_id": entry.run_id,
                "step_id": entry.step_id,
                "billing_basis": entry.billing_basis,
                "billed_quantity": str(entry.billed_quantity),
                "currency": entry.currency,
                "amount": str(entry.amount),
                "pricing_snapshot_json": entry.pricing_snapshot_json,
                "provider": entry.provider,
                "model_ref": entry.model_ref,
                "tool_ref": entry.tool_ref,
            },
            run_id=entry.run_id,
        )
        return entry
