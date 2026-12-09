""" http

HTTP node executor.
"""

from typing import Any

from app.kernel.commons.errors import ValidationError
from app.modules.workflow.runtime.executors.base import ExecutionContext, NodeExecutor
from app.modules.workflow.runtime.executors.tool import ToolNodeExecutor

HTTP_TOOL_REF = "tool:http:request"


class HttpNodeExecutor(NodeExecutor):
    """Executor for HTTP request nodes.

    An HTTP node is a call of the ``tool:http:request`` tool, and runs as the
    tool node does: through the approval check, the tool-call ledger and the
    tool gateway's egress, secret and spend checks.
    """

    async def execute(
        self,
        node: dict[str, Any],
        context: ExecutionContext,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute HTTP node."""
        if not context.tool_port:
            raise ValidationError("Tool port not available")

        url = inputs.get("url")
        if not url:
            raise ValidationError("HTTP node requires 'url' input")

        output = await ToolNodeExecutor().invoke(
            {**node, "id": node.get("id") or "http"},
            context,
            tool_ref=HTTP_TOOL_REF,
            parameters={
                "url": url,
                "method": inputs.get("method", "GET"),
                "headers": inputs.get("headers", {}),
                "query": inputs.get("query", {}),
                "body": inputs.get("body", {}),
            },
            strict_registry=bool(context.workflow_policy.get("registry_only_tools")),
            risk_level=str(inputs.get("risk_level") or node.get("risk_level") or "normal"),
            raw_result=True,
        )
        return output
