"""LLM judge clients for the audit and the teacher labels (Task 5 brief §3).

A judge is named by the role whose endpoint it borrows, optionally with a model override, the same syntax as
LLM_FALLBACK_<ROLE> (engine/llm/client.py):

    tension            the tension role's own endpoint (deepseek-flash in the standard setup)
    judge              the judge role's endpoint (deepseek-v4-pro since the Kimi account was dropped)
    judge:<model>      the judge endpoint with an explicit model

Every judge call is made through these clients, so provenance (provider, model, prompt version and hash,
temperature) is recorded the same way everywhere. `live=False` answers from the deterministic mock: the
tools and tests run offline, and every mock result is marked `mock: true` so a report can never mistake it
for a real judge.
"""

from __future__ import annotations

import hashlib
from typing import Any

from engine.llm.client import ROLE_MAX_TOKENS, LLMClient, LLMConfig


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def parse_spec(spec: str) -> tuple[str, str | None]:
    name, _, model = spec.partition(":")
    return name.strip(), (model.strip() or None)


def make_client(spec: str, role: str, temperature: float, live: bool, mock_handler=None, cache: bool = False) -> LLMClient:
    """A fresh client for `role`'s prompt budget on the endpoint of `spec`. Never the shared per-role client:
    the audit needs its own cache and live settings."""
    endpoint, model = parse_spec(spec)
    config = LLMConfig.for_role(role, temperature, ROLE_MAX_TOKENS.get(role, 1200), endpoint_of=endpoint)
    if model:
        config.model = model
    config.live = live
    config.cache = cache
    return LLMClient(config, mock_handler)


def provenance(client: LLMClient, spec: str, prompt_text: str, prompt_version: int, temperature: float) -> dict[str, Any]:
    cfg = client.config
    return {
        "judge": spec, "provider": cfg.effective_provider, "model": cfg.model if cfg.live else "mock",
        "mock": not cfg.live, "prompt_version": prompt_version, "prompt_hash": short_hash(prompt_text),
        "temperature_requested": temperature,
    }
