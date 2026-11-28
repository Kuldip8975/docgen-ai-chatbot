"""LLM access through LangChain (ChatGroq).

`structured()` asks for a JSON object, validates it against a Pydantic model and,
on invalid output, retries once with the validation error so the model can fix it.
Each call falls back from the main model to the other model on errors such as
rate limits. Tests replace `get_chat_model` with a fake model.
"""
from __future__ import annotations

import json
import logging
import re
from typing import List, Optional, Type, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from app.core.config import settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMUnavailable(RuntimeError):
    """No LLM key configured or every model failed."""


def _groq(model: str, json_mode: bool, max_tokens: int) -> BaseChatModel:
    from langchain_groq import ChatGroq

    kwargs = {}
    if json_mode:
        kwargs["model_kwargs"] = {"response_format": {"type": "json_object"}}
    if model.startswith("openai/gpt-oss"):
        kwargs["reasoning_effort"] = "low"
    return ChatGroq(
        model=model,
        api_key=settings.groq_api_key,
        temperature=settings.llm_temperature,
        max_tokens=max_tokens,
        request_timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
        **kwargs,
    )


def get_chat_model(fast: bool = False, json_mode: bool = False, max_tokens: int = 4096) -> BaseChatModel:
    if not settings.groq_api_key:
        raise LLMUnavailable("GROQ_API_KEY is not set.")
    primary, backup = (settings.llm_fast_model, settings.llm_model) if fast else (settings.llm_model, settings.llm_fast_model)
    model = _groq(primary, json_mode, max_tokens)
    if backup and backup != primary:
        model = model.with_fallbacks([_groq(backup, json_mode, max_tokens)])
    return model


def extract_json(text: str) -> dict:
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in the model output")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        if "Extra data" not in str(exc):
            raise
    # the model sometimes appends a second object or stray text after a complete one: keep the first object
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(obj, dict):
        raise ValueError("no JSON object in the model output")
    return obj


def _content(message) -> str:
    content = message.content if isinstance(message, BaseMessage) else message
    if isinstance(content, list):
        return "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
    return str(content)


def structured(schema: Type[T], system: str, user: str, *, fast: bool = False,
               history: Optional[List[BaseMessage]] = None, max_tokens: int = 4096) -> T:
    """Call the LLM and return a validated `schema` instance."""
    model = get_chat_model(fast=fast, json_mode=True, max_tokens=max_tokens)
    shape = json.dumps(schema.model_json_schema(), separators=(",", ":"))
    messages: List[BaseMessage] = [SystemMessage(f"{system}\n\nReply with ONE JSON object that matches this JSON schema:\n{shape}")]
    messages += history or []
    messages.append(HumanMessage(user))
    last_error = None
    for attempt in range(2):
        try:
            reply = model.invoke(messages)
        except Exception as exc:  # network, rate limit after fallbacks, bad request
            logger.warning("LLM call failed: %s", exc)
            raise LLMUnavailable(f"The language model is unavailable right now ({type(exc).__name__}).") from exc
        raw = _content(reply)
        try:
            return schema.model_validate(extract_json(raw))
        except (ValueError, ValidationError) as exc:
            last_error = exc
            logger.info("Invalid structured output (attempt %d): %s", attempt + 1, exc)
            messages += [AIMessage(raw[:4000]), HumanMessage(f"That JSON was invalid: {str(exc)[:800]}. Return the corrected JSON object only.")]
    raise LLMUnavailable(f"The model did not return valid JSON: {last_error}")


def text(system: str, user: str, *, fast: bool = False, history: Optional[List[BaseMessage]] = None, max_tokens: int = 2048) -> str:
    model = get_chat_model(fast=fast, max_tokens=max_tokens)
    try:
        reply = model.invoke([SystemMessage(system), *(history or []), HumanMessage(user)])
    except Exception as exc:
        raise LLMUnavailable(f"The language model is unavailable right now ({type(exc).__name__}).") from exc
    return _content(reply).strip()


GEMINI_GENERATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def long_context_text(system: str, user: str, max_tokens: int = 4096) -> str:
    """One call over a very long input (whole documents) with Gemini's 1M-token context.
    Tries the primary model then the fallback, retrying 429/503 with backoff."""
    import time

    import httpx

    if not settings.google_api_key:
        raise LLMUnavailable("GOOGLE_API_KEY is not set.")
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens},
    }
    last = "no response"
    for model in [settings.long_context_model, settings.long_context_fallback]:
        for attempt in range(3):
            try:
                r = httpx.post(GEMINI_GENERATE.format(model=model), headers={"x-goog-api-key": settings.google_api_key},
                               json=body, timeout=180)
            except httpx.HTTPError as exc:
                last = type(exc).__name__
                continue
            if r.status_code == 200:
                parts = (r.json().get("candidates") or [{}])[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                if text.strip():
                    return text.strip()
                last = "empty response"
                break
            last = f"HTTP {r.status_code}"
            if r.status_code in (429, 500, 503):
                time.sleep(2 * (attempt + 1))
                continue
            break  # 4xx other than 429: try the next model
        logger.warning("Long-context model %s failed (%s)", model, last)
    raise LLMUnavailable(f"The long-context model is unavailable ({last}).")
