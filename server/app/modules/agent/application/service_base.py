"""What every part of the agent service shares: its ports, trace writer and
approval wiring, and the check that a run was not canceled."""

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.kernel.commons.errors import (
    KernelError,
)
from app.kernel.contracts.context import RequestContext
from app.kernel.ports.approvals import ApprovalLedgerPort
from app.kernel.ports.common.rate_limiter import RateLimiter
from app.kernel.ports.llm.interface import (
    LLMPort,
)
from app.kernel.ports.tools.interface import ToolPort
from app.kernel.runtime.db.models.runs import Run
from app.kernel.runtime.responses.service import ResponseService
from app.kernel.runtime.runs.writer import TraceWriter
from app.kernel.runtime.tools.resolver import ToolResolver
from app.modules.agent.application.contracts import (
    AgentCapabilityCatalogPort,
    EmptyAgentCapabilityCatalog,
)
from app.modules.agent.runtime.executor import AgentExecutor
from app.modules.agent.runtime.planner import AgentPlanner
from app.modules.agent.runtime.verifier import AgentVerifier


class AgentServiceBase:
    """The shared state of ``AgentService``."""

    async def _ensure_run_active(self, run_id: str) -> None:
        # Read at every loop boundary on purpose: a cancellation must be seen
        # before the next model call, so this read is not cached.
        if not self.trace_writer:
            return
        run_status = (await self.trace_writer.db.execute(
            select(Run.status).where(
                Run.id == run_id,
                Run.tenant_id == self.ctx.tenant_id,
                Run.workspace_id == self.ctx.workspace_id,
            )
        )).scalar_one_or_none()
        if run_status == "canceled":
            raise KernelError(
                "AGENT_RUN_CANCELED",
                f"Agent run was canceled: {run_id}",
                {"run_id": run_id},
            )

    def __init__(
        self,
        db: AsyncSession,
        ctx: RequestContext,
        llm_port: LLMPort,
        tool_port: ToolPort,
        tool_resolver: ToolResolver | None = None,
        response_service: ResponseService | None = None,
        trace_writer: TraceWriter | None = None,
        rate_limiter: RateLimiter | None = None,
        workflow_executor: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        capability_catalog: AgentCapabilityCatalogPort | None = None,
        approval_checkpoint_gateway: Any | None = None,
        approval_ledger: ApprovalLedgerPort | None = None,
    ):
        self.db = db
        self.ctx = ctx
        self.llm_port = llm_port
        self.tool_port = tool_port
        self.tool_resolver = tool_resolver
        self.response_service = response_service
        self.trace_writer = trace_writer
        self.rate_limiter = rate_limiter or RateLimiter()
        self.workflow_executor = workflow_executor
        self.capability_catalog = capability_catalog or EmptyAgentCapabilityCatalog()
        self.approval_checkpoint_gateway = approval_checkpoint_gateway
        self.approval_ledger = approval_ledger
        self.planner = AgentPlanner(llm_port)
        self.executor = AgentExecutor(tool_port)
        self.verifier = AgentVerifier(llm_port)
