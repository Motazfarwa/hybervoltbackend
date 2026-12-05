"""Thin wrapper around the LLM provider (Anthropic Claude, OpenAI, or an offline mock).

Usage:
    text = llm.complete(system="...", messages=[{"role": "user", "content": "..."}], kind="chat")
`kind` = "chat"     -> fast model, used live during phone calls (low latency matters)
`kind` = "analysis" -> stronger model, used once after the call to write the report
"""
import json
import logging
import re

from app.config import get_settings

log = logging.getLogger("voltcare.llm")
settings = get_settings()


class LLMError(RuntimeError):
    pass


def _normalize(messages: list[dict]) -> list[dict]:
    """Providers require alternating roles that start with 'user'. Merge / pad as needed."""
    out: list[dict] = []
    for m in messages:
        role = "assistant" if m["role"] == "assistant" else "user"
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n" + m["content"]
        else:
            out.append({"role": role, "content": m["content"]})
    if not out or out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": "(Début de la conversation)"})
    return out


class LLM:
    def __init__(self) -> None:
        self.provider = settings.LLM_PROVIDER.lower()
        self._anthropic = None
        self._openai = None
        if self.provider == "anthropic":
            if not settings.ANTHROPIC_API_KEY:
                log.warning("ANTHROPIC_API_KEY missing -> falling back to mock LLM")
                self.provider = "mock"
            else:
                import anthropic

                self._anthropic = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, timeout=12.0)
        elif self.provider == "openai":
            if not settings.OPENAI_API_KEY:
                log.warning("OPENAI_API_KEY missing -> falling back to mock LLM")
                self.provider = "mock"
            else:
                import openai

                self._openai = openai.OpenAI(api_key=settings.OPENAI_API_KEY, timeout=12.0)

    @property
    def is_mock(self) -> bool:
        return self.provider == "mock"

    def complete(self, system: str, messages: list[dict], kind: str = "chat", max_tokens: int = 400) -> str:
        msgs = _normalize(messages)
        try:
            if self.provider == "anthropic":
                model = settings.ANTHROPIC_CHAT_MODEL if kind == "chat" else settings.ANTHROPIC_ANALYSIS_MODEL
                resp = self._anthropic.messages.create(
                    model=model, max_tokens=max_tokens, system=system, messages=msgs
                )
                return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
            if self.provider == "openai":
                model = settings.OPENAI_CHAT_MODEL if kind == "chat" else settings.OPENAI_ANALYSIS_MODEL
                resp = self._openai.chat.completions.create(
                    model=model,
                    max_tokens=max_tokens,
                    messages=[{"role": "system", "content": system}, *msgs],
                )
                return (resp.choices[0].message.content or "").strip()
        except Exception as exc:  # network error, rate limit, bad key...
            log.exception("LLM call failed")
            raise LLMError(str(exc)) from exc
        raise LLMError("mock provider has no completion")


def extract_json(text: str) -> dict | None:
    """Pull the first JSON object out of a model answer (tolerates ```json fences)."""
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


_llm: LLM | None = None


def get_llm() -> LLM:
    global _llm
    if _llm is None:
        _llm = LLM()
    return _llm
