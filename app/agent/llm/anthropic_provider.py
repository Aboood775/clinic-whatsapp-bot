"""Claude (Anthropic Messages API) provider with tool use."""
from __future__ import annotations

import json
import logging

import anthropic

from app.agent.llm.base import LLMError, LLMResponse, ToolCall, ToolSpec

log = logging.getLogger(__name__)


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str = "", model: str = "claude-opus-5-5", effort: str = "low",
                 fallbacks: str = "default", max_tokens: int = 4096, timeout: float = 60.0):
        # Empty key -> SDK resolves ANTHROPIC_API_KEY / `ant auth login` profile itself.
        try:
            self.client = anthropic.Anthropic(api_key=api_key or None, timeout=timeout, max_retries=2)
        except anthropic.AnthropicError as e:  # no credentials configured
            log.error("Anthropic client not configured: %s", e)
            self.client = None
        self.model = model
        self.effort = effort
        self.fallbacks = fallbacks
        self.max_tokens = max_tokens

    @staticmethod
    def _tools(tools: list[ToolSpec]) -> list[dict]:
        return [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools]

    @staticmethod
    def _messages(messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        pending_results: list[dict] = []

        def flush_results() -> None:
            if pending_results:
                # All tool results of one assistant turn go back in ONE user message.
                out.append({"role": "user", "content": list(pending_results)})
                pending_results.clear()

        for m in messages:
            role = m["role"]
            if role == "tool":
                pending_results.append({"type": "tool_result", "tool_use_id": m["tool_call_id"],
                                        "content": m["content"], "is_error": m.get("is_error", False)})
                continue
            flush_results()
            if role == "user":
                out.append({"role": "user", "content": m["content"]})
            elif role == "assistant":
                raw = m.get("raw")
                if raw is not None and m.get("provider") == "anthropic":
                    out.append({"role": "assistant", "content": raw})  # verbatim, incl. thinking
                elif m.get("tool_calls"):
                    blocks: list[dict] = []
                    if m.get("content"):
                        blocks.append({"type": "text", "text": m["content"]})
                    for tc in m["tool_calls"]:
                        blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name,
                                       "input": tc.arguments})
                    out.append({"role": "assistant", "content": blocks})
                elif m.get("content"):
                    out.append({"role": "assistant", "content": m["content"]})
        flush_results()
        return out

    def chat(self, system: str, messages: list[dict], tools: list[ToolSpec],
             context: str = "") -> LLMResponse:
        if self.client is None:
            raise LLMError("Anthropic credentials missing (set ANTHROPIC_API_KEY)")
        system_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        if context:  # volatile part AFTER the cache breakpoint
            system_blocks.append({"type": "text", "text": context})
        kwargs: dict = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system_blocks,
            messages=self._messages(messages),
            tools=self._tools(tools),
            output_config={"effort": self.effort},
        )
        try:
            if self.fallbacks:
                resp = self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks=self.fallbacks, **kwargs)
            else:
                resp = self.client.messages.create(**kwargs)
        except anthropic.RateLimitError as e:
            raise LLMError("rate limited") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"anthropic api error {e.status_code}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError("anthropic connection error") from e

        if resp.stop_reason == "refusal":
            return LLMResponse(text="", stop_reason="refusal", raw=None)

        text_parts, calls = [], []
        for block in resp.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                args = block.input if isinstance(block.input, dict) else json.loads(block.input or "{}")
                calls.append(ToolCall(id=block.id, name=block.name, arguments=args))
        usage = {"input": resp.usage.input_tokens, "output": resp.usage.output_tokens}
        return LLMResponse(text="\n".join(text_parts).strip(), tool_calls=calls,
                           raw=[b.model_dump(exclude_none=True) for b in resp.content],
                           stop_reason=resp.stop_reason or "", usage=usage)
