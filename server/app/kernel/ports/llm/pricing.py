"""What a model call costs, and the evidence its cost row keeps.

Each operation's pricing (chat and embedding tokens, rerank searches, images
by size and quality) turns a call's usage and its route's configured prices
into a ``PricingCalculation``: the amount, its currency, and an immutable
snapshot of the rates, units and model identity the amount was computed
from. A call no price applies to is recorded without an amount and with the
reason, so budgets and reconciliation can tell it apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from app.kernel.ports.llm.interface import LLMRuntimeTarget

# Marks an image charge whose count was never confirmed: the provider was asked
# for the images and its answer never came, so the count is what was asked for.
_IMAGE_ESTIMATE_SNAPSHOT = {"usage_estimated": True, "usage_estimate_basis": "requested_images"}


def provider_from_model(model_ref: str | None) -> str | None:
    if not model_ref:
        return None
    if model_ref.startswith("model:"):
        parts = model_ref.split(":")
        if len(parts) >= 2:
            return parts[1]
    return None


def runtime_cost_fields(
    *,
    requested_model: str,
    upstream_model: str | None,
    target: LLMRuntimeTarget | None,
) -> dict[str, str | None]:
    if target is not None:
        return {
            "provider": target.provider_kind,
            "provider_id": target.provider_id,
            "provider_slug": target.provider_slug,
            "provider_kind": target.provider_kind,
            "model_ref": target.model_ref,
            "upstream_model": upstream_model,
        }
    model_used = upstream_model or requested_model
    provider = provider_from_model(model_used)
    return {
        "provider": provider,
        "provider_id": None,
        "provider_slug": provider,
        "provider_kind": provider,
        "model_ref": model_used,
        "upstream_model": upstream_model,
    }


def unpriced_reason(calculation: Any) -> str | None:
    """Why a call would be recorded without an amount; None when a price applies.

    Whether a target is priced depends on its configuration only, so pricing
    zero tokens tells it before the call.
    """
    if calculation.amount is not None:
        return None
    return str(calculation.snapshot.get("reason") or "pricing_not_configured")


@dataclass(frozen=True)
class PricingCalculation:
    """Calculated amount and immutable pricing evidence for one usage fact."""

    currency: str | None
    amount: Decimal | None
    snapshot: dict[str, Any]


_TOKEN_UNIT_SIZES = {
    "token": 1,
    "tokens": 1,
    "ktok": 1_000,
    "1k_tokens": 1_000,
    "thousand_tokens": 1_000,
    "mtok": 1_000_000,
    "1m_tokens": 1_000_000,
    "million_tokens": 1_000_000,
}
_SEARCH_UNIT_SIZES = {
    "search": 1,
    "searches": 1,
    "1k_searches": 1_000,
    "kilo_searches": 1_000,
}
_IMAGE_UNIT_SIZES = {
    "image": 1,
    "images": 1,
}


def _json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _pricing_source(pricing: dict[str, Any]) -> str:
    source = pricing.get("_pricing_source")
    return str(source).strip() if source else "provider_model"


def _unpriced_calculation(
    pricing: dict[str, Any],
    *,
    billing_basis: str,
    quantities: dict[str, Any],
    reason: str | None = None,
) -> PricingCalculation:
    resolved_reason = reason or (
        "pricing_not_configured" if not pricing else "unsupported_pricing_config"
    )
    return PricingCalculation(
        currency=None,
        amount=None,
        snapshot={
            "schema_version": 1,
            "source": _pricing_source(pricing),
            "priced": False,
            "reason": resolved_reason,
            "billing_basis": billing_basis,
            "billing_unit": None,
            "unit_size": None,
            "rates": {},
            "quantities": quantities,
            "currency": None,
            "amount": None,
            "configured_pricing": _json_safe(pricing),
        },
    )


def _rate_definition(
    pricing: dict[str, Any],
    *,
    nested_key: str,
    flat_key: str,
    unit_key: str,
    unit_sizes: dict[str, int],
    default_unit: str | None = None,
) -> tuple[Decimal, str, int] | None:
    raw_rate = pricing.get(nested_key)
    if raw_rate is None and nested_key != flat_key:
        raw_rate = pricing.get(flat_key)
    if isinstance(raw_rate, dict):
        raw_amount = raw_rate.get("amount", raw_rate.get("price"))
        raw_unit = raw_rate.get(
            "unit",
            pricing.get(unit_key, pricing.get("unit", default_unit)),
        )
    else:
        raw_amount = raw_rate
        raw_unit = pricing.get(unit_key, pricing.get("unit", default_unit))
    if raw_amount is None or raw_unit is None:
        return None
    try:
        rate = Decimal(str(raw_amount))
    except (InvalidOperation, TypeError, ValueError):
        return None
    unit = str(raw_unit).strip().lower()
    unit_size = unit_sizes.get(unit)
    if rate < 0 or unit_size is None:
        return None
    return rate, unit, unit_size


def _priced_calculation(
    pricing: dict[str, Any],
    *,
    billing_basis: str,
    rates: dict[str, tuple[Decimal, str, int]],
    quantities: dict[str, Any],
    amount: Decimal,
    currency: str,
) -> PricingCalculation:
    normalized_rates = {
        key: {
            "price": format(rate, "f"),
            "unit": unit,
            "unit_size": unit_size,
        }
        for key, (rate, unit, unit_size) in rates.items()
    }
    unit_pairs = {(unit, unit_size) for _, unit, unit_size in rates.values()}
    if len(unit_pairs) == 1:
        billing_unit, unit_size = next(iter(unit_pairs))
    else:
        billing_unit, unit_size = "mixed", None
    return PricingCalculation(
        currency=currency,
        amount=amount,
        snapshot={
            "schema_version": 1,
            "source": _pricing_source(pricing),
            "priced": True,
            "billing_basis": billing_basis,
            "billing_unit": billing_unit,
            "unit_size": unit_size,
            "rates": normalized_rates,
            "quantities": quantities,
            "currency": currency,
            "amount": format(amount, "f"),
            "configured_pricing": _json_safe(pricing),
        },
    )


def _token_pricing(
    pricing: dict[str, Any],
    *,
    prompt_tokens: int,
    completion_tokens: int = 0,
    require_output_rate: bool = True,
) -> PricingCalculation:
    """Calculate token pricing and preserve both configured and normalized rates."""
    quantities = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }
    try:
        currency = str(pricing["currency"]).strip().upper()
    except (KeyError, TypeError, ValueError):
        return _unpriced_calculation(
            pricing,
            billing_basis="tokens",
            quantities=quantities,
        )
    input_rate = _rate_definition(
        pricing,
        nested_key="prompt",
        flat_key="input",
        unit_key="input_unit",
        unit_sizes=_TOKEN_UNIT_SIZES,
    )
    output_rate = _rate_definition(
        pricing,
        nested_key="completion",
        flat_key="output",
        unit_key="output_unit",
        unit_sizes=_TOKEN_UNIT_SIZES,
    )
    if not currency or input_rate is None or (
        require_output_rate and output_rate is None
    ):
        return _unpriced_calculation(
            pricing,
            billing_basis="tokens",
            quantities=quantities,
        )
    rates = {"input": input_rate}
    amount = Decimal(prompt_tokens) * input_rate[0] / Decimal(input_rate[2])
    if output_rate is not None:
        rates["output"] = output_rate
        amount += (
            Decimal(completion_tokens)
            * output_rate[0]
            / Decimal(output_rate[2])
        )
    return _priced_calculation(
        pricing,
        billing_basis="tokens",
        rates=rates,
        quantities=quantities,
        amount=amount,
        currency=currency,
    )


def chat_pricing(
    pricing: dict[str, Any],
    *,
    prompt_tokens: int,
    completion_tokens: int,
) -> PricingCalculation:
    """Chat pricing requires both input and output token rates."""
    return _token_pricing(
        pricing,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )


def embed_pricing(
    pricing: dict[str, Any],
    *,
    tokens_used: int,
) -> PricingCalculation:
    """Embeddings bill input tokens only; the output rate is optional."""
    return _token_pricing(
        pricing,
        prompt_tokens=max(tokens_used, 0),
        require_output_rate=False,
    )


def rerank_pricing(
    pricing: dict[str, Any],
    *,
    searches: int,
    tokens_used: int,
) -> PricingCalculation:
    """Per-search pricing takes precedence; token pricing is the fallback."""
    quantities = {"searches": searches, "total_tokens": tokens_used}
    if "search" in pricing:
        try:
            currency = str(pricing["currency"]).strip().upper()
        except (KeyError, TypeError, ValueError):
            return _unpriced_calculation(
                pricing,
                billing_basis="searches",
                quantities=quantities,
            )
        search_rate = _rate_definition(
            pricing,
            nested_key="search",
            flat_key="search",
            unit_key="search_unit",
            unit_sizes=_SEARCH_UNIT_SIZES,
            default_unit="1k_searches",
        )
        if not currency or search_rate is None:
            return _unpriced_calculation(
                pricing,
                billing_basis="searches",
                quantities=quantities,
            )
        amount = Decimal(searches) * search_rate[0] / Decimal(search_rate[2])
        return _priced_calculation(
            pricing,
            billing_basis="searches",
            rates={"search": search_rate},
            quantities=quantities,
            amount=amount,
            currency=currency,
        )
    calculation = _token_pricing(
        pricing,
        prompt_tokens=max(tokens_used, 0),
        require_output_rate=False,
    )
    calculation.snapshot["quantities"]["searches"] = searches
    return calculation


_IMAGE_VARIANT_KEYS = ("quality", "size")


def _image_variant_rate(
    pricing: dict[str, Any],
    *,
    size: str | None,
    quality: str | None,
) -> tuple[tuple[Decimal, str, int], dict[str, str]] | None:
    """The ``image_variants`` price that fits the call best, and what it matched.

    A variant names a ``quality``, a ``size`` or both, and a ``price`` (or
    ``amount``) per image. It fits a call whose values equal every key it
    names; the fitting variant naming more keys wins, and of equals the first
    listed. Providers price by both: gpt-image's high quality at 1024x1536
    costs several times its low quality at 1024x1024.
    """
    variants = pricing.get("image_variants")
    if not isinstance(variants, list):
        return None
    call = {"quality": quality, "size": size}
    best: tuple[tuple[Decimal, str, int], dict[str, str]] | None = None
    for variant in cast(list[Any], variants):
        if not isinstance(variant, dict):
            continue
        entry = cast(dict[str, Any], variant)
        named = {key: str(entry[key]) for key in _IMAGE_VARIANT_KEYS if entry.get(key) is not None}
        if not named or any(call[key] != value for key, value in named.items()):
            continue
        if best is not None and len(best[1]) >= len(named):
            continue
        unit = entry.get("unit", pricing.get("image_unit", pricing.get("unit")))
        rate = _rate_definition(
            {"image": entry.get("price", entry.get("amount")), **({"image_unit": unit} if unit else {})},
            nested_key="image",
            flat_key="image",
            unit_key="image_unit",
            unit_sizes=_IMAGE_UNIT_SIZES,
            default_unit="image",
        )
        if rate is not None:
            best = (rate, named)
    return best


def image_pricing(
    pricing: dict[str, Any],
    *,
    image_count: int,
    size: str | None = None,
    quality: str | None = None,
    steps: int | None = None,
    unpriced_reason: str | None = None,
) -> PricingCalculation:
    """Images bill per generated image: an ``image_variants`` price, or the ``image`` rate.

    Diffusion cost tracks resolution and step count, not image count, so the
    request shape is recorded alongside the quantity. A model priced by
    quality or size lists ``image_variants``; the variant the call fits
    prices it, and the snapshot names which one. A call no variant fits takes
    the plain ``image`` rate, and without one it is unpriced rather than
    billed at another quality's price.
    """
    quantities: dict[str, Any] = {"images": image_count}
    if size:
        quantities["size"] = size
    if quality:
        quantities["quality"] = quality
    if steps is not None:
        quantities["steps"] = steps
    try:
        currency = str(pricing["currency"]).strip().upper()
    except (KeyError, TypeError, ValueError):
        return _unpriced_calculation(
            pricing,
            billing_basis="images",
            quantities=quantities,
            reason=unpriced_reason,
        )
    variant = _image_variant_rate(pricing, size=size, quality=quality)
    image_rate = (
        variant[0]
        if variant is not None
        else _rate_definition(
            pricing,
            nested_key="image",
            flat_key="image",
            unit_key="image_unit",
            unit_sizes=_IMAGE_UNIT_SIZES,
            default_unit="image",
        )
    )
    if not currency or image_rate is None:
        no_variant_fits = isinstance(pricing.get("image_variants"), list) and variant is None
        return _unpriced_calculation(
            pricing,
            billing_basis="images",
            quantities=quantities,
            reason=unpriced_reason or ("image_variant_not_priced" if no_variant_fits and currency else None),
        )
    amount = Decimal(image_count) * image_rate[0] / Decimal(image_rate[2])
    calculation = _priced_calculation(
        pricing,
        billing_basis="images",
        rates={"image": image_rate},
        quantities=quantities,
        amount=amount,
        currency=currency,
    )
    if variant is not None:
        calculation.snapshot["image_variant"] = variant[1]
    return calculation


def unconfirmed_image_charge(
    pricing: dict[str, Any],
    *,
    requested_model: str,
    target: LLMRuntimeTarget | None,
    images: int,
    size: str | None = None,
    quality: str | None = None,
    unpriced_reason: str | None = None,
) -> tuple[PricingCalculation, dict[str, str | None]]:
    """The charge for an image call whose answer never came, and its cost identity.

    The provider was asked for ``images`` images and nothing came back, a
    timeout or a process that stopped mid-call. It does not cancel the work
    and may still make and bill every image, so the call is charged the
    count it asked for, flagged as estimated. ``unpriced_reason`` says why a
    charge has no price when the reason is not the pricing itself, such as
    a route that no longer resolves.
    """
    identity = runtime_cost_fields(requested_model=requested_model, upstream_model=None, target=target)
    calculation = with_runtime_identity(
        image_pricing(
            pricing, image_count=images, size=size, quality=quality, unpriced_reason=unpriced_reason
        ),
        requested_model=requested_model,
        identity=identity,
    )
    return (
        PricingCalculation(
            currency=calculation.currency,
            amount=calculation.amount,
            snapshot={**calculation.snapshot, **_IMAGE_ESTIMATE_SNAPSHOT},
        ),
        identity,
    )


def with_runtime_identity(
    calculation: PricingCalculation,
    *,
    requested_model: str,
    identity: dict[str, str | None],
) -> PricingCalculation:
    snapshot = dict(calculation.snapshot)
    snapshot["model"] = {
        "requested": requested_model,
        "resolved": identity["model_ref"],
        "upstream": identity["upstream_model"],
    }
    snapshot["provider"] = {
        "name": identity["provider"],
        "id": identity["provider_id"],
        "slug": identity["provider_slug"],
        "kind": identity["provider_kind"],
    }
    return PricingCalculation(
        currency=calculation.currency,
        amount=calculation.amount,
        snapshot=snapshot,
    )
