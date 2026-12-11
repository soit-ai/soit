"""How a tool call's arguments and results are kept on its record.

Values under credential-like keys are replaced with ``[REDACTED]`` (a secret
reference stays, it names a secret without holding it), and a payload too
large to keep whole is kept as its size and a hash of the canonical JSON,
which also identifies a repeated request.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "access_token",
        "authorization",
        "client_secret",
        "cookie",
        "credential",
        "password",
        "private_key",
        "refresh_token",
        "secret",
        "secret_access_key",
        "session_token",
        "token",
        "x_api_key",
    }
)


def _normalized_parameter_key(value: Any) -> str:
    with_word_boundaries = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(value))
    return re.sub(r"[^a-z0-9]+", "_", with_word_boundaries.lower()).strip("_")


def json_payload(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def canonical_request_hash(value: Any) -> str:
    payload = json.dumps(value or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _redact_tool_payload(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): (
                "[REDACTED]"
                if _normalized_parameter_key(key) in _SENSITIVE_KEYS
                and not (
                    isinstance(child, dict)
                    and isinstance(child.get("secret_id"), str)
                )
                else _redact_tool_payload(child)
            )
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [_redact_tool_payload(child) for child in value]
    return json_payload(value)


def summarize_tool_payload(value: Any) -> Any:
    """Return a redacted, size-bounded representation for persisted tool data."""

    redacted = _redact_tool_payload(value)
    encoded = json.dumps(redacted, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    if len(encoded) <= 8192:
        return redacted
    return {
        "truncated": True,
        "size_bytes": len(encoded),
        "payload_hash": canonical_request_hash(value),
    }


def summarize_parameters(value: dict[str, Any]) -> dict[str, Any]:
    summary = summarize_tool_payload(value)
    if not isinstance(summary, dict) or not summary.get("truncated"):
        return summary if isinstance(summary, dict) else {"value": summary}
    return {
        "truncated": True,
        "size_bytes": summary["size_bytes"],
        "request_hash": summary["payload_hash"],
        "argument_names": sorted(str(key) for key in value),
    }
