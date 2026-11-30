"""Deployment-level default for the knowledge-base rerank mode.

The shared schemas default to ``never`` unless the deployment opts in through
``KNOWLEDGE_RERANK_DEFAULT_MODE`` (auto/always/never). Keeping this in one
place avoids each API schema hardcoding a mode.
"""

import os

_VALID_MODES = {"auto", "always", "never"}
_ALIASES = {
    "true": "always",
    "yes": "always",
    "on": "always",
    "false": "never",
    "no": "never",
    "off": "never",
}
DEFAULT_RERANK_MODE_ENV = "KNOWLEDGE_RERANK_DEFAULT_MODE"


def default_rerank_mode() -> str:
    """Resolve the configured default rerank mode, falling back to ``never``."""
    value = os.getenv(DEFAULT_RERANK_MODE_ENV, "").strip().lower()
    value = _ALIASES.get(value, value)
    return value if value in _VALID_MODES else "never"
