"""Shared LLM configuration and OpenAI-compatible/Covexcode/Gemini/Anthropic helpers."""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_COVEXCODE_ENDPOINT = "https://llm.covexcode.com/event/v1"
DEFAULT_COVEXCODE_MODEL = "deepseek-v4-flash"


def extract_json_block(text: str) -> dict[str, Any]:
    """Strip DeepSeek reasoning tags or markdown fences and parse the first JSON object."""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I | re.S).strip()
    match = re.search(r"\{.*\}", cleaned, re.S)
    if not match:
        raise ValueError(f"Model response did not contain valid JSON: {text[:240]}")
    return json.loads(match.group(0))


def resolve_llm_config(
    provider: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
) -> tuple[str, str, str, str | None]:
    """Resolve active LLM provider, API key, model, and base URL (Covexcode prioritized)."""
    explicit = (provider or os.getenv("CLAUSEGRAPH_LLM_PROVIDER") or "").strip().lower()
    if not explicit or explicit == "auto":
        if api_key or (os.getenv("COVEXCODE_API_KEY") or "").strip():
            chosen = "covexcode"
        elif (os.getenv("OPENAI_API_KEY") or "").strip():
            chosen = "openai"
        elif (os.getenv("GEMINI_API_KEY") or "").strip():
            chosen = "gemini"
        elif (os.getenv("ANTHROPIC_API_KEY") or "").strip():
            chosen = "anthropic"
        else:
            chosen = "covexcode"
    else:
        chosen = explicit

    if chosen in ("covexcode", "deepseek"):
        key = (api_key or os.getenv("COVEXCODE_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
        mdl = (model or os.getenv("COVEXCODE_MODEL") or DEFAULT_COVEXCODE_MODEL).strip()
        base_url = (os.getenv("COVEXCODE_ENDPOINT") or os.getenv("OPENAI_BASE_URL") or DEFAULT_COVEXCODE_ENDPOINT).strip()
        return "covexcode", key, mdl, base_url

    if chosen in ("openai", "openai_compatible", "custom"):
        key = (api_key or os.getenv("OPENAI_API_KEY") or os.getenv("COVEXCODE_API_KEY") or "").strip()
        mdl = (model or os.getenv("OPENAI_MODEL") or "gpt-4o-mini").strip()
        base_url = (os.getenv("OPENAI_BASE_URL") or os.getenv("COVEXCODE_ENDPOINT") or "").strip() or None
        return "openai", key, mdl, base_url

    if chosen == "gemini":
        key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
        mdl = (model or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
        return "gemini", key, mdl, None

    if chosen == "anthropic":
        key = (api_key or os.getenv("ANTHROPIC_API_KEY") or "").strip()
        mdl = (model or os.getenv("ANTHROPIC_MODEL") or "claude-3-5-sonnet-latest").strip()
        return "anthropic", key, mdl, None

    raise ValueError(f"Unsupported provider '{chosen}'. Use covexcode, openai, gemini, or anthropic.")


def _post_json(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        method="POST",
        headers={"Content-Type": "application/json", **headers},
        data=json.dumps(payload).encode("utf-8"),
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def call_openai_compatible(
    prompt: str,
    api_key: str,
    model: str,
    base_url: str | None = None,
    system_prompt: str = "You are a strict compliance auditor. Return valid JSON only.",
    timeout: float = 5.0,
) -> str:
    endpoint = (base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    body = _post_json(
        endpoint,
        headers={"Authorization": f"Bearer {api_key}"},
        payload={
            "model": model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=timeout,
    )
    return body["choices"][0]["message"]["content"]


def call_anthropic(prompt: str, api_key: str, model: str, timeout: float = 8.0) -> str:
    body = _post_json(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
        payload={"model": model, "max_tokens": 1200, "messages": [{"role": "user", "content": prompt}]},
        timeout=timeout,
    )
    return next(b["text"] for b in body.get("content", []) if b.get("type") == "text")


def call_gemini(prompt: str, api_key: str, model: str, timeout: float = 8.0) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    body = _post_json(
        url,
        headers={},
        payload={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.1}},
        timeout=timeout,
    )
    return body["candidates"][0]["content"]["parts"][0]["text"]


def call_chat_completion(
    prompt: str,
    *,
    provider: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    system_prompt: str = "You are a strict compliance auditor. Return valid JSON only.",
    timeout: float = 5.0,
) -> str:
    """Invoke the configured LLM provider with resolved credentials."""
    chosen, key, mdl, resolved_base = resolve_llm_config(provider, api_key, model)
    if not key:
        raise ValueError(f"No API key configured for provider '{chosen}'.")
    eff_base = base_url if base_url is not None else resolved_base
    if chosen in ("covexcode", "openai"):
        return call_openai_compatible(prompt, key, mdl, base_url=eff_base, system_prompt=system_prompt, timeout=timeout)
    if chosen == "gemini":
        return call_gemini(prompt, key, mdl, timeout=timeout)
    return call_anthropic(prompt, key, mdl, timeout=timeout)


def call_vision_transcription(raw_bytes: bytes, file_name: str, timeout: float = 15.0) -> str:
    """Transcribe policy/contract image bytes using configured Covexcode, OpenAI, or Gemini key."""
    suffix = Path(file_name).suffix.lower().lstrip(".")
    mime = "image/jpeg" if suffix in ("jpg", "jpeg") else f"image/{suffix or 'png'}"
    b64 = base64.b64encode(raw_bytes).decode("ascii")

    chosen, key, mdl, base_url = resolve_llm_config()
    if chosen in ("covexcode", "openai") and key:
        endpoint = (base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        body = _post_json(
            endpoint,
            headers={"Authorization": f"Bearer {key}"},
            payload={
                "model": mdl,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Transcribe all policy/contract clauses verbatim as plain text."},
                            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                        ],
                    }
                ],
            },
            timeout=timeout,
        )
        return body["choices"][0]["message"]["content"]

    gemini_key = key if chosen == "gemini" else (os.getenv("GEMINI_API_KEY") or "").strip()
    if gemini_key:
        gem_model = mdl if chosen == "gemini" else (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{gem_model}:generateContent?key={gemini_key}"
        body = _post_json(
            url,
            headers={},
            payload={
                "contents": [
                    {
                        "parts": [
                            {"text": "Transcribe all policy/contract clauses verbatim as plain text."},
                            {"inline_data": {"mime_type": mime, "data": b64}},
                        ]
                    }
                ]
            },
            timeout=timeout,
        )
        return body["candidates"][0]["content"]["parts"][0]["text"]

    raise ValueError(
        "Image text extraction requires COVEXCODE_API_KEY, OPENAI_API_KEY, or GEMINI_API_KEY in .env; "
        "PDF, MD, TXT, and JSON files work 100% offline."
    )
