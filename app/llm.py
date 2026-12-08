"""Optional hosted-LLM wrapper.

Everything in the project works with LLM_PROVIDER=none (rule-based router, extractive answers,
deterministic reports). When an Anthropic key is configured the LLM is used for:
  1. routing a request into a validated Plan (structured output via a forced tool call),
  2. wording grounded policy answers from retrieved chunks,
  3. a short executive summary written from aggregate numbers only.
Raw complaint text is never sent to the LLM.
Every function returns None on any failure so callers fall back to the deterministic path.
"""
from __future__ import annotations

import logging
import os
from typing import TypeVar

from pydantic import BaseModel

from . import config

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

_usage = {"input": 0, "output": 0}
_client = None


def available() -> bool:
    return config.llm_provider() == "anthropic" and bool(os.getenv("ANTHROPIC_API_KEY"))


def usage() -> dict:
    return dict(_usage)


def _get_client():
    global _client
    if _client is None:
        import anthropic  # optional dependency
        _client = anthropic.Anthropic()
    return _client


def _track(resp) -> None:
    _usage["input"] += getattr(resp.usage, "input_tokens", 0)
    _usage["output"] += getattr(resp.usage, "output_tokens", 0)


def structured(system: str, user: str, model_cls: type[T], max_tokens: int = 800) -> T | None:
    """Force the model to answer through a single tool whose input schema is the Pydantic model."""
    if not available():
        return None
    try:
        resp = _get_client().messages.create(
            model=config.anthropic_model(),
            max_tokens=max_tokens,
            temperature=0,
            system=system,
            messages=[{"role": "user", "content": user}],
            tools=[{"name": "emit", "description": "Return the structured result.",
                    "input_schema": model_cls.model_json_schema()}],
            tool_choice={"type": "tool", "name": "emit"},
        )
        _track(resp)
        for block in resp.content:
            if block.type == "tool_use":
                return model_cls.model_validate(block.input)
    except Exception as exc:
        log.warning("LLM structured call failed, falling back: %s", exc)
    return None


def complete(system: str, user: str, max_tokens: int = 500) -> str | None:
    if not available():
        return None
    try:
        resp = _get_client().messages.create(
            model=config.anthropic_model(), max_tokens=max_tokens, temperature=0,
            system=system, messages=[{"role": "user", "content": user}],
        )
        _track(resp)
        return "".join(b.text for b in resp.content if b.type == "text").strip() or None
    except Exception as exc:
        log.warning("LLM completion failed, falling back: %s", exc)
        return None
