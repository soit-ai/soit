"""secret_values

Keep resolved secret values out of what a call returns.

A tool call may carry ``{"secret_id": "..."}`` references that the tool
gateway resolves just before the call. The value then reaches the tool, and a
tool can echo it back: an HTTP endpoint that reflects its request headers, a
script that prints its arguments, an error that quotes what it was sent. What
comes back is recorded on the run, cached for replay and returned to the
caller, so every value the gateway injected is replaced before any of that.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

MIN_SCRUBBED_LENGTH = 4
"""Shorter values are not replaced: a two-letter secret would rewrite every
occurrence of those letters in the output while protecting next to nothing."""


def secret_placeholder(secret_id: str) -> str:
    """What a value injected from ``secret_id`` reads as wherever it is echoed."""

    return f"[secret:{secret_id}]"


def scrub_secret_values(value: Any, injected: Mapping[str, str]) -> Any:
    """Return ``value`` with every injected secret value replaced.

    ``injected`` maps each value the gateway injected to the id of the secret
    it came from. Strings are searched anywhere in a nested structure, keys
    included; longer values are replaced first, so a secret that contains
    another is not left half replaced. Values shorter than
    ``MIN_SCRUBBED_LENGTH`` are left alone.
    """

    replacements = sorted(
        ((secret, secret_placeholder(secret_id)) for secret, secret_id in injected.items()
         if isinstance(secret, str) and len(secret) >= MIN_SCRUBBED_LENGTH),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    if not replacements:
        return value
    return _scrub(value, replacements)


def _scrub(value: Any, replacements: list[tuple[str, str]]) -> Any:
    if isinstance(value, str):
        for secret, placeholder in replacements:
            if secret in value:
                value = value.replace(secret, placeholder)
        return value
    if isinstance(value, Mapping):
        return {_scrub(key, replacements): _scrub(item, replacements) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(_scrub(item, replacements) for item in value)
    if isinstance(value, bytes | bytearray):
        data = bytes(value)
        for secret, placeholder in replacements:
            data = data.replace(secret.encode(), placeholder.encode())
        return data
    return value
