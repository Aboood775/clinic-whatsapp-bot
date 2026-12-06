from __future__ import annotations

from app.agent.llm.base import LLMProvider
from app.config import Settings, get_settings

_provider: LLMProvider | None = None


def build_provider(settings: Settings | None = None) -> LLMProvider:
    s = settings or get_settings()
    if s.llm_provider == "anthropic":
        from app.agent.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider(s.anthropic_api_key, s.anthropic_model, s.anthropic_effort,
                                 s.anthropic_fallbacks)
    if s.llm_provider in ("openai", "groq", "gemini"):
        from app.agent.llm.openai_provider import OpenAIProvider

        if s.llm_provider == "groq":  # free tier, no credit card
            return OpenAIProvider(s.groq_api_key, s.groq_model, name="groq",
                                  base_url="https://api.groq.com/openai/v1")
        if s.llm_provider == "gemini":  # free tier; Google may use free-tier data to improve its models
            return OpenAIProvider(s.gemini_api_key, s.gemini_model, name="gemini",
                                  base_url="https://generativelanguage.googleapis.com/v1beta/openai/")
        return OpenAIProvider(s.openai_api_key, s.openai_model)
    from app.agent.llm.fake import FakeProvider

    return FakeProvider()


def get_provider() -> LLMProvider:
    global _provider
    if _provider is None:
        _provider = build_provider()
    return _provider


def set_provider(p: LLMProvider | None) -> None:
    global _provider
    _provider = p
