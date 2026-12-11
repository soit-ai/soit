"""LLM provider adapters.

Importing LiteLLM fetches its model price map from GitHub unless told not
to, a request no egress policy sees, made by every process that calls a
model. SOIT prices calls from its own table and reads nothing from that
map, so LiteLLM keeps to the copy bundled with the locked version. Every
LiteLLM import lives in this package, so this runs before the first one.
An operator who sets the variable keeps their value.
"""

import os

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
