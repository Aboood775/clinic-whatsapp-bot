"""Provider-neutral LLM interface used by the agent loop.

Neutral message format (list of dicts):
  {"role": "user", "content": "text"}
  {"role": "assistant", "content": "text", "tool_calls": [ToolCall...], "raw": <provider data>}
  {"role": "tool", "tool_call_id": "...", "name": "...", "content": "json string", "is_error": bool}
Each provider converts this to its own wire format. `raw` lets a provider replay its own
assistant turn verbatim inside one tool loop (e.g. Claude thinking blocks).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict  # JSON Schema (object)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: Any = None
    stop_reason: str = ""
    usage: dict = field(default_factory=dict)


class LLMError(Exception):
    pass


class LLMProvider(Protocol):
    name: str

    def chat(self, system: str, messages: list[dict], tools: list[ToolSpec],
             context: str = "") -> LLMResponse: ...
