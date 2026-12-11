"""Content safety for streamed model output.

A stream is released to the client a sentence at a time so that each span is
inspected, and redacted when the policy says so, before anyone sees it. Tool
calls in a stream are held whole until the stream ends, so the arguments are
inspected as one.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.kernel.ports.llm.interface import ChatStreamChunk, ToolCall

# Where streamed text may be cut for inspection: after a line break, after
# sentence punctuation that is followed by whitespace (a bare "." sits inside
# URLs, versions and JWTs), or after CJK sentence punctuation.
_STREAM_SENTENCE_END = re.compile(r"\n|[.!?](?=\s)|[\u3002\uff01\uff1f]")
# Upper bound on how much streamed text is held back before inspection. Past
# it the text is cut at the last whitespace, so a credential is not split.
_STREAM_MAX_HOLD = 400


def stream_cut_point(pending: str) -> int | None:
    last_end = None
    for match in _STREAM_SENTENCE_END.finditer(pending):
        last_end = match.end()
    if last_end is not None:
        return last_end
    if len(pending) < _STREAM_MAX_HOLD:
        return None
    whitespace = max(pending.rfind(" "), pending.rfind("\t"))
    return whitespace + 1 if whitespace > 0 else len(pending)


class StreamToolCalls:
    """The tool calls of one streamed answer, assembled from its chunks.

    Every stream keeps one, so the step can record which calls the model
    emitted. When outbound content safety is on, the stream also holds the
    calls back: a client runs the calls a model emits (a shell command, a
    file edit), so their arguments are judged before the client sees any of
    them, and they are released whole with the stream's last chunk. Adapters
    send whole calls at that point too, and those win over the reassembled
    fragments.
    """

    def __init__(self) -> None:
        self._parts: dict[int, dict[str, str]] = {}
        self._whole: list[ToolCall] | None = None

    def observe(self, chunk: ChatStreamChunk) -> None:
        for delta in chunk.tool_call_deltas or []:
            part = self._parts.setdefault(delta.index, {"id": "", "name": "", "arguments": ""})
            if delta.id:
                part["id"] = delta.id
            if delta.name:
                part["name"] = delta.name
            part["arguments"] += delta.arguments_delta
        if chunk.tool_calls:
            self._whole = list(chunk.tool_calls)

    @staticmethod
    def hold(chunk: ChatStreamChunk) -> None:
        """Keep the chunk's calls from the consumer until they are whole."""
        chunk.tool_call_deltas = None
        chunk.tool_calls = None

    def calls(self) -> list[ToolCall]:
        if self._whole is not None:
            return self._whole
        calls: list[ToolCall] = []
        for index in sorted(self._parts):
            part = self._parts[index]
            try:
                arguments = json.loads(part["arguments"]) if part["arguments"] else {}
            except ValueError:
                arguments = {}
            calls.append(
                ToolCall(
                    id=part["id"],
                    name=part["name"],
                    arguments=arguments if isinstance(arguments, dict) else {},
                )
            )
        return calls


def tool_call_record(calls: list[ToolCall] | None) -> dict[str, Any]:
    """The tool calls a model emitted, as its step records them: ids and names.

    Arguments stay out of the record: they are content, judged by content
    safety on the way out, and kept only where the run keeps content.
    """
    if not calls:
        return {}
    return {"tool_calls": [{"id": call.id, "name": call.name} for call in calls]}


def chunk_carries_signal(chunk: ChatStreamChunk) -> bool:
    """Whether a chunk means something to the consumer besides its text."""

    return bool(
        chunk.done
        or chunk.finish_reason
        or chunk.tool_call_deltas
        or chunk.tool_calls
        or chunk.reasoning_delta
        or chunk.tokens_prompt
        or chunk.tokens_completion
        or chunk.hosted_tool_calls
        or chunk.citations
        or chunk.hosted_artifacts
    )


class OutboundStreamInspector:
    """Inspect streamed model output a sentence at a time.

    Content safety judges whole spans of text, and a redaction has to replace
    text before the client sees it, so streamed deltas are held back until a
    sentence ends (or the held text grows past ``_STREAM_MAX_HOLD``), then the
    span is inspected and released, redacted if the policy says so. A refusal
    raises and ends the stream. What reaches the client is exactly what was
    inspected.
    """

    def __init__(self, inspect: Callable[[str], Awaitable[str | None]]) -> None:
        self._inspect = inspect
        self._pending = ""

    async def feed(self, delta: str) -> str:
        self._pending += delta
        cut = stream_cut_point(self._pending)
        if cut is None:
            return ""
        segment, self._pending = self._pending[:cut], self._pending[cut:]
        return await self._release(segment)

    async def flush(self) -> str:
        segment, self._pending = self._pending, ""
        return await self._release(segment)

    async def _release(self, segment: str) -> str:
        if not segment:
            return ""
        return await self._inspect(segment) or ""
