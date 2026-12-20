"""LLM for paying agents (x402): one flat price per call through OpenRouter.

The price is flat, so the request is bounded: a fixed model (the agent cannot ask for a dearer one) and a cap on the
whole input (messages and tools together) and on the answer length. Even for text that costs one token per character,
40,000 input tokens at $0.0605/M plus 2,048 output tokens at $0.40/M is about $0.0033: below the $0.005 charged.
"""
import json
import os
from typing import Optional

import httpx

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL = os.getenv("LLM_MODEL", "")
MAX_MESSAGES = 60
MAX_PROMPT_CHARS = 130_000  # ~40k tokens, safe margin below break-even
MAX_TOOLS = 30
MAX_TOOLS_CHARS = 20_000
MAX_OUTPUT_TOKENS = 12000  # reasoning + HTML website needs ~8-10k tokens
DEFAULT_OUTPUT_TOKENS = 4096  # default for chat (reasoning + answer)

_ROLES = {"system", "user", "assistant", "tool"}
_STRING_FIELDS = ("name", "tool_call_id")


class LLMUnavailable(Exception):
    """The model did not answer. The agent's payment is released so it can retry."""


def is_configured() -> bool:
    return bool(os.getenv("OPENROUTER_API_KEY", "").strip()) and bool(MODEL)


def _clean_message(raw) -> dict:
    if not isinstance(raw, dict) or raw.get("role") not in _ROLES:
        raise ValueError("each message needs a role: system, user, assistant or tool")
    content = raw.get("content")
    if content is not None and not isinstance(content, str):
        raise ValueError("message content must be text")
    message = {"role": raw["role"], "content": content}
    for field in _STRING_FIELDS:
        if isinstance(raw.get(field), str):
            message[field] = raw[field][:200]
    calls = raw.get("tool_calls")
    if raw["role"] == "assistant" and isinstance(calls, list) and calls:
        if not all(isinstance(call, dict) for call in calls[:MAX_TOOLS]):
            raise ValueError("invalid tool_calls")
        message["tool_calls"] = calls[:MAX_TOOLS]
    if message["content"] is None and "tool_calls" not in message:
        raise ValueError("a message needs content")
    return message


def build_payload(messages, tools: Optional[list] = None, max_tokens: Optional[int] = None,
                  temperature: Optional[float] = None) -> dict:
    """The request sent to OpenRouter, or ValueError (message safe to show) if the request is out of bounds"""
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
        raise ValueError(f"messages must hold between 1 and {MAX_MESSAGES} entries")
    cleaned = [_clean_message(message) for message in messages]
    size = sum(len(json.dumps(message, ensure_ascii=False)) for message in cleaned)

    payload = {
        "model": MODEL,
        "messages": cleaned,
        "max_tokens": max(1, min(int(max_tokens or DEFAULT_OUTPUT_TOKENS), MAX_OUTPUT_TOKENS)),
    }
    if temperature is not None:
        payload["temperature"] = max(0.0, min(float(temperature), 2.0))
    if tools:
        if not isinstance(tools, list) or len(tools) > MAX_TOOLS or not all(isinstance(t, dict) for t in tools):
            raise ValueError(f"tools must be a list of at most {MAX_TOOLS} functions")
        tools_size = len(json.dumps(tools, ensure_ascii=False))
        if tools_size > MAX_TOOLS_CHARS:
            raise ValueError("the tool definitions are too big")
        size += tools_size
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if size > MAX_PROMPT_CHARS:
        raise ValueError(f"the request is too long ({MAX_PROMPT_CHARS} characters maximum, tools included)")
    return payload


async def complete(payload: dict, http: Optional[httpx.AsyncClient] = None) -> dict:
    """Run the completion. Returns ``message`` (content and tool_calls), ``finishReason`` and ``usage``."""
    key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise LLMUnavailable("LLM not configured")
    client = http or httpx.AsyncClient(timeout=90)
    try:
        response = await client.post(
            OPENROUTER_URL,
            headers={"Authorization": f"Bearer {key}", "X-Title": "TrappistAI agent API"},
            json=payload,
        )
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise LLMUnavailable(f"upstream unreachable ({type(exc).__name__})") from exc
    finally:
        if http is None:
            await client.aclose()

    choices = body.get("choices") if isinstance(body, dict) else None
    if response.status_code != 200 or not choices:
        raise LLMUnavailable(f"upstream error {response.status_code}")
    choice = choices[0]
    message = choice.get("message") or {}
    content, calls = message.get("content") or "", message.get("tool_calls") or []
    reasoning = message.get("reasoning") or ""
    # Some models use reasoning tokens before answering — if content is empty but reasoning exists,
    # it means the model ran out of tokens during reasoning (finish_reason: "length")
    if not content.strip() and not calls:
        if reasoning:
            # Return the reasoning as content (better than empty)
            content = reasoning
        else:
            raise LLMUnavailable("empty answer")

    answer = {"role": "assistant", "content": content or ""}
    if calls:
        answer["tool_calls"] = calls
    usage = body.get("usage") or {}
    return {
        "message": answer,
        "finishReason": choice.get("finish_reason"),
        "usage": {"promptTokens": usage.get("prompt_tokens"), "completionTokens": usage.get("completion_tokens")},
    }
