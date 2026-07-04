"""Target adapter registry: config type string -> adapter class."""

from __future__ import annotations

from typing import Any

from atg.config.loader import resolve_ref
from atg.config.schema import TargetConfig
from atg.targets.a2a import A2ATarget
from atg.targets.anthropic import AnthropicTarget
from atg.targets.base import BaseTarget
from atg.targets.bedrock import BedrockTarget
from atg.targets.http import HTTPTarget
from atg.targets.inprocess import InProcessTarget
from atg.targets.openai_chat import OpenAIChatTarget

_BUILTIN: dict[str, type[BaseTarget]] = {
    "a2a": A2ATarget,
    "anthropic": AnthropicTarget,
    "bedrock": BedrockTarget,
    "http": HTTPTarget,
    "inprocess": InProcessTarget,
    "openai_chat": OpenAIChatTarget,
}

# Adapters designed but not yet implemented (design §8 / milestones M3+).
_PLANNED = {"openai_responses", "sse", "websocket"}


def build_target(cfg: TargetConfig) -> BaseTarget:
    kwargs: dict[str, Any] = {k: v for k, v in cfg.model_dump().items() if k != "type"}
    if cfg.type in _BUILTIN:
        return _BUILTIN[cfg.type](**kwargs)
    if cfg.type in _PLANNED:
        raise NotImplementedError(
            f"target type {cfg.type!r} is planned but not implemented yet "
            f"(see docs/design.md §8); available: {sorted(_BUILTIN)}"
        )
    if ":" in cfg.type:  # custom adapter: "module:TargetClass"
        cls = resolve_ref(cfg.type)
        return cls(**kwargs)
    raise ValueError(f"unknown target type {cfg.type!r}; available: {sorted(_BUILTIN)}")
