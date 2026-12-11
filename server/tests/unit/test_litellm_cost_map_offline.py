"""LiteLLM loads its bundled price map instead of fetching one."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[2]

# The adapter package is imported first, as it is wherever SOIT calls a
# model; the variable must be set by the time LiteLLM itself loads.
PROBE = """
import os
import app.adapters.llm  # noqa: F401
import litellm
assert litellm.model_cost
print(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP"))
"""


def _probe(env: dict[str, str]) -> str:
    result = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=SERVER_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return result.stdout.strip()


def test_importing_the_llm_adapters_keeps_litellm_offline() -> None:
    env = {k: v for k, v in os.environ.items() if k != "LITELLM_LOCAL_MODEL_COST_MAP"}

    assert _probe(env) == "True"


def test_an_operator_value_is_kept() -> None:
    env = {**os.environ, "LITELLM_LOCAL_MODEL_COST_MAP": "False"}

    assert _probe(env) == "False"
