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
_last_error: str | None = None


def available() -> bool:
    return config.llm_provider() == "anthropic" and bool(os.getenv("ANTHROPIC_API_KEY"))


def usage() -> dict:
    return dict(_usage)


def last_error() -> str | None:
    """Why the most recent call returned None (None if it succeeded). Lets evaluations tell a real
    LLM answer apart from a silent fallback to the rule-based path."""
    return _last_error


def _create(**kwargs):
    """messages.create with temperature=0; some models reject the parameter, so retry without it."""
    client = _get_client()
    try:
        return client.messages.create(temperature=0, **kwargs)
    except Exception as exc:
        if "temperature" in str(exc).lower():
            return client.messages.create(**kwargs)
        raise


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
    global _last_error
    _last_error = None
    if not available():
        _last_error = "LLM not configured (LLM_PROVIDER / ANTHROPIC_API_KEY)"
        return None
    try:
        resp = _create(
            model=config.anthropic_model(),
            max_tokens=max_tokens,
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
        _last_error = "no tool_use block in the response"
    except Exception as exc:
        _last_error = f"{type(exc).__name__}: {exc}"[:300]
        log.warning("LLM structured call failed, falling back: %s", _last_error)
    return None


def complete(system: str, user: str, max_tokens: int = 500) -> str | None:
    global _last_error
    _last_error = None
    if not available():
        _last_error = "LLM not configured (LLM_PROVIDER / ANTHROPIC_API_KEY)"
        return None
    try:
        resp = _create(model=config.anthropic_model(), max_tokens=max_tokens, system=system,
                       messages=[{"role": "user", "content": user}])
        _track(resp)
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if not text:
            _last_error = "empty response"
        return text or None
    except Exception as exc:
        _last_error = f"{type(exc).__name__}: {exc}"[:300]
        log.warning("LLM completion failed, falling back: %s", _last_error)
        return None
