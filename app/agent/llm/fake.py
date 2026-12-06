"""Scripted LLM for tests and offline demos (no API key, no cost, deterministic)."""
from __future__ import annotations

import itertools
from typing import Callable

from app.agent.llm.base import LLMResponse, ToolCall, ToolSpec

Script = Callable[[str, list[dict], list[ToolSpec]], LLMResponse]


class FakeProvider:
    name = "fake"

    def __init__(self, script: Script | list[LLMResponse] | None = None):
        self.calls: list[dict] = []
        self._ids = itertools.count(1)
        if isinstance(script, list):
            queue = list(script)
            self._script: Script = lambda s, m, t: queue.pop(0) if queue else LLMResponse(text="تمام 👍")
        else:
            self._script = script or (lambda s, m, t: LLMResponse(text="أهلًا بحضرتك 👋 أقدر أساعدك إزاي؟"))

    def chat(self, system: str, messages: list[dict], tools: list[ToolSpec],
             context: str = "") -> LLMResponse:
        self.calls.append({"system": system, "context": context,
                           "messages": [dict(m) for m in messages]})
        resp = self._script(system, messages, tools)
        for tc in resp.tool_calls:
            if not tc.id:
                tc.id = f"call_{next(self._ids)}"
        return resp


def tool(name: str, **arguments) -> ToolCall:
    return ToolCall(id="", name=name, arguments=arguments)
