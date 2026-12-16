"""Every rule in force for a workspace, in one document.

SOIT's rules are kept where they are edited: the deployment's settings, the
tenant's and the workspace's policy bundles (egress and usage limits), the
workspace's safety settings, each tool's ToolSpec policy, each API key's
allowed tools and models, and the workspace's budgets. A gateway decides
under all of them at once, so a reviewer asking "what may this workspace do"
should not have to visit six screens. This module gathers them into one
document whose rules are named by the same policies a gateway's recorded
decisions name (``app/kernel/security/decisions.py``), with the source and
the reference a decision's ``policy_ref`` would carry. Its digest changes
whenever any rule does, so two documents compare by digest.

It reads only; each rule is still changed where it lives.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.kernel.contracts.context import RequestContext
from app.kernel.ports.tools.catalog import CatalogTool, ToolCatalogPort
from app.modules.security.application.schemas import PolicyBundleResponse
from app.modules.security.application.service import SecurityService

PolicySource = Literal["deployment", "tenant", "workspace", "tool", "api_key", "budget"]


class PolicyRule(BaseModel):
    """One rule in force, under the policy a gateway decision would name."""

    policy: str
    source: PolicySource
    ref: str | None = None
    """What a decision made under this rule cites as ``policy_ref``."""
    rule: dict[str, Any] = Field(default_factory=dict)


class EffectivePolicyResponse(BaseModel):
    tenant_id: str
    workspace_id: str
    digest: str
    """SHA-256 over the rules; equal digests mean the same rules."""
    rules: list[PolicyRule]


@dataclass(frozen=True)
class DeploymentPolicy:
    """The deployment-wide settings a gateway decides under."""

    egress_enabled: bool
    egress_allowlist: Sequence[str]
    egress_blocklist: Sequence[str]
    content_safety_enabled: bool
    content_safety_provider: str
    content_safety_pii_action: str
    content_safety_secret_action: str
    content_safety_inspect_inbound: bool
    content_safety_inspect_outbound: bool
    content_safety_fail_closed: bool


@dataclass(frozen=True)
class PolicySources:
    """What the document is built from, gathered by ``EffectivePolicyService``."""

    deployment: DeploymentPolicy
    tenant_bundle: PolicyBundleResponse
    workspace_bundle: PolicyBundleResponse
    pii_actions: Mapping[str, str | None]
    unpriced_call_policy: str
    tools: Sequence[CatalogTool]
    api_keys: Sequence[Mapping[str, Any]]
    budgets: Sequence[Mapping[str, Any]]


def _limits(bundle: PolicyBundleResponse) -> dict[str, int]:
    document = bundle.document
    limits = {
        "llm_rate_limit_per_minute": document.llm_rate_limit_per_minute,
        "tool_rate_limit_per_minute": document.tool_rate_limit_per_minute,
        "llm_daily_quota": document.llm_daily_quota,
        "tool_daily_quota": document.tool_daily_quota,
    }
    return {key: value for key, value in limits.items() if value is not None}


def build_effective_policy(ctx: RequestContext, sources: PolicySources) -> EffectivePolicyResponse:
    """The document for ``sources``: deterministic, in a fixed order."""
    deployment = sources.deployment
    rules: list[PolicyRule] = [
        PolicyRule(
            policy="egress",
            source="deployment",
            rule={
                "enabled": deployment.egress_enabled,
                "allowlist": sorted(deployment.egress_allowlist),
                "blocklist": sorted(deployment.egress_blocklist),
            },
        )
    ]
    for scope, bundle in (("tenant", sources.tenant_bundle), ("workspace", sources.workspace_bundle)):
        rules.append(
            PolicyRule(
                policy="egress",
                source=scope,  # type: ignore[arg-type]
                ref=bundle.bundle_id,
                rule={
                    "allowlist": sorted(bundle.document.egress_allowlist),
                    "blocklist": sorted(bundle.document.egress_blocklist),
                    "revision": bundle.revision,
                },
            )
        )
        limits = _limits(bundle)
        if limits:
            rules.append(PolicyRule(policy="usage_limit", source=scope, ref=bundle.bundle_id, rule=limits))  # type: ignore[arg-type]

    inbound = sources.pii_actions.get("inbound") or deployment.content_safety_pii_action
    outbound = sources.pii_actions.get("outbound") or deployment.content_safety_pii_action
    rules.append(
        PolicyRule(
            policy="content_safety",
            source="deployment",
            rule={
                "enabled": deployment.content_safety_enabled,
                "provider": deployment.content_safety_provider,
                "secret_action": deployment.content_safety_secret_action,
                "inspect_inbound": deployment.content_safety_inspect_inbound,
                "inspect_outbound": deployment.content_safety_inspect_outbound,
                "fail_closed": deployment.content_safety_fail_closed,
            },
        )
    )
    rules.append(
        PolicyRule(
            policy="content_safety",
            source="workspace",
            rule={
                "pii_action_inbound": inbound,
                "pii_action_outbound": outbound,
                "overridden": sorted(key for key, value in sources.pii_actions.items() if value),
            },
        )
    )
    rules.append(
        PolicyRule(policy="unpriced_call", source="workspace", rule={"policy": sources.unpriced_call_policy})
    )
    rules.append(
        PolicyRule(
            policy="secret_reference",
            source="deployment",
            rule={"model_written_arguments": "deny", "resolved_values_scrubbed_from_results": True},
        )
    )
    for tool in sorted(sources.tools, key=lambda item: item.ref):
        if tool.policy:
            rules.append(
                PolicyRule(
                    policy="tool_access",
                    source="tool",
                    ref=tool.ref,
                    rule={"source_kind": tool.source_kind, **tool.policy},
                )
            )
    for key in sorted(sources.api_keys, key=lambda item: str(item["id"])):
        allowed_tools, allowed_models = key.get("allowed_tools"), key.get("allowed_models")
        if allowed_tools is not None:
            rules.append(
                PolicyRule(
                    policy="tool_access",
                    source="api_key",
                    ref=f"api_key:{key['id']}",
                    rule={"name": key.get("name"), "allowed_tools": sorted(allowed_tools)},
                )
            )
        if key.get("allowed_secrets"):
            rules.append(
                PolicyRule(
                    policy="secret_reference",
                    source="api_key",
                    ref=f"api_key:{key['id']}",
                    rule={"name": key.get("name"), "allowed_secrets": sorted(key["allowed_secrets"])},
                )
            )
        if allowed_models is not None:
            rules.append(
                PolicyRule(
                    policy="model_access",
                    source="api_key",
                    ref=f"api_key:{key['id']}",
                    rule={"name": key.get("name"), "allowed_models": sorted(allowed_models)},
                )
            )
    for budget in sorted(sources.budgets, key=lambda item: str(item["id"])):
        rules.append(
            PolicyRule(
                policy="budget",
                source="budget",
                ref=str(budget["id"]),
                rule={key: value for key, value in budget.items() if key != "id"},
            )
        )

    canonical = json.dumps(
        [rule.model_dump(mode="json") for rule in rules], sort_keys=True, separators=(",", ":"), default=str
    )
    return EffectivePolicyResponse(
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id or "",
        digest=hashlib.sha256(canonical.encode()).hexdigest(),
        rules=rules,
    )


class EffectivePolicyService:
    """Gathers a workspace's rules from where each is kept."""

    def __init__(
        self,
        ctx: RequestContext,
        *,
        security: SecurityService,
        deployment: DeploymentPolicy,
        catalog: ToolCatalogPort,
        pii_actions: Callable[[], Awaitable[Mapping[str, str | None]]],
        unpriced_call_policy: Callable[[], Awaitable[str]],
        api_keys: Callable[[], Awaitable[Sequence[Mapping[str, Any]]]],
        budgets: Callable[[], Awaitable[Sequence[Mapping[str, Any]]]],
    ) -> None:
        self.ctx = ctx
        self.security = security
        self.deployment = deployment
        self.catalog = catalog
        self._pii_actions = pii_actions
        self._unpriced_call_policy = unpriced_call_policy
        self._api_keys = api_keys
        self._budgets = budgets

    async def effective(self) -> EffectivePolicyResponse:
        sources = PolicySources(
            deployment=self.deployment,
            tenant_bundle=await self.security.active_bundle("tenant"),
            workspace_bundle=await self.security.active_bundle("workspace"),
            pii_actions=await self._pii_actions(),
            unpriced_call_policy=await self._unpriced_call_policy(),
            tools=await self.catalog.list_tools(self.ctx),
            api_keys=await self._api_keys(),
            budgets=await self._budgets(),
        )
        return build_effective_policy(self.ctx, sources)
