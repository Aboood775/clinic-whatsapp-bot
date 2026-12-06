"""OpenAI Chat Completions provider. Also used for any OpenAI-compatible API
(Groq, Gemini) by passing their base_url."""
from __future__ import annotations

import json

from app.agent.llm.base import LLMError, LLMResponse, ToolCall, ToolSpec


class OpenAIProvider:
    name = "openai"

    def __init__(self, api_key: str, model: str = "gpt-4o-mini", timeout: float = 60.0,
                 base_url: str | None = None, name: str = "openai"):
        import openai

        self._openai = openai
        self.name = name
        self.base_url = base_url
        self.model = model
        try:
            # Free tiers return 429/503 under load; the SDK retries those with backoff.
            self.client = openai.OpenAI(api_key=api_key or None, base_url=base_url, timeout=timeout,
                                        max_retries=4)
        except openai.OpenAIError:  # no key configured: fail on use, like the Claude provider
            self.client = None

    def _messages(self, system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                if m.get("raw") is not None and m.get("provider") == self.name:
                    # Send our own reply back untouched: Gemini attaches a thought_signature to
                    # each tool call and rejects the next request (400) if it is missing.
                    out.append(m["raw"])
                    continue
                msg: dict = {"role": "assistant", "content": m.get("content") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"id": tc.id, "type": "function",
                                          "function": {"name": tc.name,
                                                       "arguments": json.dumps(tc.arguments, ensure_ascii=False)}}
                                         for tc in m["tool_calls"]]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        return out

    def chat(self, system: str, messages: list[dict], tools: list[ToolSpec],
             context: str = "") -> LLMResponse:
        if self.client is None:
            raise LLMError(f"{self.name}: API key missing")
        system = system + ("\n\n" + context if context else "")
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=self._messages(system, messages),
                tools=[{"type": "function", "function": {"name": t.name, "description": t.description,
                                                         "parameters": t.parameters}} for t in tools],
                temperature=0.2,
            )
        except self._openai.OpenAIError as e:
            raise LLMError(f"openai error: {e}") from e
        choice = resp.choices[0].message
        calls = []
        for tc in choice.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))
        return LLMResponse(text=(choice.content or "").strip(), tool_calls=calls,
                           raw=choice.model_dump(exclude_none=True) if calls else None,
                           stop_reason=resp.choices[0].finish_reason or "")
