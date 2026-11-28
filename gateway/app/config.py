"""Settings, simulated price table, and thresholds.

Model names are never hardcoded: they come from the environment (or the .env
file) and are picked from the output of ``list_models.py``.

The price table holds *simulated* prices in USD per 1M tokens. NVIDIA's free
tier does not bill per token, so real spend is $0; every cost field in this
project is ``simulated_cost_usd`` and must never be called real spend.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

GATEWAY_ROOT: Final = Path(__file__).resolve().parent.parent

Policy = Literal["always_cheap", "always_strong", "router"]
POLICIES: Final[tuple[str, ...]] = ("always_cheap", "always_strong", "router")


class ModelPrice(BaseModel):
    """Simulated USD per 1M tokens for one model."""

    model_config = ConfigDict(frozen=True)

    input_per_mtok: float
    output_per_mtok: float


class Settings(BaseModel):
    """Runtime configuration, loaded from environment variables or .env."""

    model_config = ConfigDict(frozen=True)

    nvidia_api_key: str = ""
    nvidia_base_url: str = "https://integrate.api.nvidia.com/v1"
    cheap_model: str = ""
    strong_model: str = ""
    fallback_model: str = ""
    rate_limit_rpm: int = Field(default=30, gt=0)
    request_timeout_s: float = Field(default=60.0, gt=0)
    database_url: str = "sqlite+aiosqlite:///./data/gateway.db"

    # Reliability (Phase 2)
    max_attempts: int = Field(default=3, ge=1)
    retry_base_delay_s: float = Field(default=0.5, ge=0)
    retry_max_delay_s: float = Field(default=8.0, ge=0)
    retry_after_cap_s: float = Field(default=30.0, ge=0)

    # Cache (Phase 2)
    cache_enabled: bool = True
    cache_ttl_s: float = Field(default=3600.0, ge=0)

    # Routing (Phase 3). "router" becomes the default once route() is implemented.
    default_policy: Policy = "always_cheap"


# Router thresholds and keyword lists (Phase 3). route() itself is written by the
# project owner; these live here so every rule's numbers are in one place.
ROUTER_PROMPT_TOKEN_THRESHOLD: Final[int] = 400
ROUTER_TOOL_RESULT_THRESHOLD: Final[int] = 2

# Deliberately narrow: prose words like "from" or "return" must not count as code.
ROUTER_CODE_KEYWORDS: Final[tuple[str, ...]] = (
    "```",
    "def ",
    "class ",
    "import ",
    "function ",
    "public static",
    "SELECT ",
    "INSERT INTO ",
    "#include",
    "=>",
    "console.log",
    "printf(",
)

ROUTER_REASONING_KEYWORDS: Final[tuple[str, ...]] = (
    "prove",
    "analyze",
    "step by step",
    "debug",
    "compare",
)

# The agent marks tool results with this prefix and keeps role="user", because
# OpenAI-compatible providers reject role="tool" messages without a tool_call_id.
TOOL_RESULT_PREFIX: Final = "TOOL RESULT"


# Fill the numbers yourself. Replace each placeholder key with the exact model
# id printed by `python list_models.py`, then set the two USD-per-1M-token
# prices. A model that is missing from this table is treated as free (0.0) and
# logged with token_source="provider" as usual, so add entries for every model
# you actually route to.
PRICE_TABLE: dict[str, ModelPrice] = {
    "cheap-model-id": ModelPrice(input_per_mtok=0.0, output_per_mtok=0.0),
    "strong-model-id": ModelPrice(input_per_mtok=0.0, output_per_mtok=0.0),
    "fallback-model-id": ModelPrice(input_per_mtok=0.0, output_per_mtok=0.0),
}

# Env var name for every Settings field. Anything not listed here is not
# configurable from .env.
_ENV_KEYS: Final[dict[str, str]] = {
    "nvidia_api_key": "NVIDIA_API_KEY",
    "nvidia_base_url": "NVIDIA_BASE_URL",
    "cheap_model": "CHEAP_MODEL",
    "strong_model": "STRONG_MODEL",
    "fallback_model": "FALLBACK_MODEL",
    "rate_limit_rpm": "RATE_LIMIT_RPM",
    "request_timeout_s": "REQUEST_TIMEOUT_S",
    "database_url": "DATABASE_URL",
    "max_attempts": "MAX_ATTEMPTS",
    "retry_base_delay_s": "RETRY_BASE_DELAY_S",
    "retry_max_delay_s": "RETRY_MAX_DELAY_S",
    "retry_after_cap_s": "RETRY_AFTER_CAP_S",
    "cache_enabled": "CACHE_ENABLED",
    "cache_ttl_s": "CACHE_TTL_S",
    "default_policy": "DEFAULT_POLICY",
}


def read_env_file(path: Path) -> dict[str, str]:
    """Parse a minimal KEY=VALUE .env file. Blank lines and # comments are skipped."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_settings(env_file: Path | None = None) -> Settings:
    """Build Settings from the process environment, falling back to .env.

    Environment variables win over .env so tests and CI can override values
    without touching the file.
    """
    file_values = read_env_file(env_file or GATEWAY_ROOT / ".env")
    raw: dict[str, Any] = {}
    for field_name, env_key in _ENV_KEYS.items():
        value = os.environ.get(env_key) or file_values.get(env_key)
        if value:
            raw[field_name] = value
    return Settings(**raw)
