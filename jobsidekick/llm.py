"""One place that talks to a model. Providers: anthropic, openai, gemini, ollama (local, free), or any OpenAI-compatible URL."""
from __future__ import annotations

import json
import os
import re

import httpx

from . import usage
from .config import ROOT, Config

# provider -> (base url for OpenAI-compatible chat, env var holding the key)
OPENAI_LIKE = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "ollama": ("http://localhost:11434/v1", ""),
    "custom": ("", ""),
}
# Claude's thinking counts toward max_tokens, so a cap sized for a short answer can leave no room for the reply.
# This is only a ceiling (you pay for tokens used), and is low enough not to need streaming.
CLAUDE_MIN_MAX_TOKENS = 16000
_anthropic = None


def _env() -> None:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")  # lazy, so it works from scripts as well as the CLI


def extract_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0)) if m else {}


def _anthropic_client():
    global _anthropic
    if _anthropic is None:
        import anthropic

        _env()
        _anthropic = anthropic.Anthropic()
    return _anthropic


def complete(cfg: Config, role: str, prompt: str, max_tokens: int = 10_000, cache_prefix: str = "", task: str = "") -> str:
    """role is 'match' (cheap, many calls) or 'write' (better writing). Returns the reply text.

    `cache_prefix` is text that is identical on every call in a run — the CV, the
    preferences, the instructions. Scoring a queue resends it once per job, so on
    Anthropic it goes in its own content block marked `cache_control`, and later calls
    read it from cache instead of paying for it again. It must be byte-identical each
    time: caching is a prefix match, and one changed character costs the whole entry.

    `max_tokens` also has to cover the model's thinking, so it is far above the length of any reply.

    `task` names the call in the usage log.

    Other providers get the same text as one prompt, so behaviour is unchanged for them.
    """
    model = getattr(cfg.models, role)
    prov = cfg.llm.provider
    if prov == "anthropic":
        if cache_prefix:
            content = [
                {"type": "text", "text": cache_prefix, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": prompt},
            ]
        else:
            content = prompt
        r = _anthropic_client().messages.create(model=model, max_tokens=max(max_tokens, CLAUDE_MIN_MAX_TOKENS), messages=[{"role": "user", "content": content}])
        usage.from_anthropic(task, model, getattr(r, "usage", None))  # before the check below: an empty reply is billed too
        # newer models may lead with a thinking block, so join only the text blocks
        text = "".join(b.text for b in r.content if b.type == "text")
        if not text:
            raise RuntimeError(f"empty model reply (stop_reason={r.stop_reason})")
        return text
    _env()
    base, key_env = OPENAI_LIKE[prov]
    base = cfg.llm.base_url or base
    key = os.getenv(cfg.llm.api_key_env or key_env, "")
    r = httpx.post(f"{base.rstrip('/')}/chat/completions", timeout=300,
                   headers={"Authorization": f"Bearer {key}"} if key else {},
                   json={"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]})
    r.raise_for_status()
    body = r.json()
    usage.from_openai(task, model, body.get("usage"))
    return body["choices"][0]["message"]["content"] or ""


def browser_llm(cfg: Config):
    """The model that drives the browser agent (needs vision + tool use; small local models struggle)."""
    import browser_use as bu

    _env()
    model, prov = cfg.models.browser, cfg.llm.provider
    if prov == "anthropic":
        return bu.ChatAnthropic(model=model)
    if prov == "gemini":
        return bu.ChatGoogle(model=model)
    if prov == "ollama":
        return bu.ChatOllama(model=model)
    return bu.ChatOpenAI(model=model, base_url=cfg.llm.base_url or OPENAI_LIKE[prov][0] or None,
                         api_key=os.getenv(cfg.llm.api_key_env or OPENAI_LIKE[prov][1] or "OPENAI_API_KEY"))
