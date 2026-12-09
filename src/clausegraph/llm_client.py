"""Shared LLM configuration and OpenAI-compatible/Covexcode/Gemini/Anthropic helpers."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

_OCR_CACHE: dict[str, str] = {}

DEFAULT_COVEXCODE_ENDPOINT = "https://llm.covexcode.com/v1"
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


def _extract_text_windows_ocr(raw_bytes: bytes) -> str:
    """Offline OCR fallback on Windows using built-in Windows.Media.Ocr via PowerShell."""
    if os.name != "nt":
        return ""
    tmp_path: Path | None = None
    try:
        from PIL import Image

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = Path(tf.name)
        img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        # Upscale small screenshots for cleaner OCR recognition
        if img.width < 900:
            scale = 2
            img = img.resize((img.width * scale, img.height * scale))
        img.save(tmp_path, format="PNG")

        ps_script = (
            "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
            "$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]; "
            "$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]; "
            "$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime]; "
            "function Await($t, $r) { "
            "$m = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 })[0].MakeGenericMethod($r); "
            "$tk = $m.Invoke($null, @($t)); $tk.Wait(); return $tk.Result }; "
            f"$f = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{str(tmp_path).replace(chr(39), chr(39)*2)}')) ([Windows.Storage.StorageFile]); "
            "$s = Await ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream]); "
            "$d = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder]); "
            "$b = Await ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap]); "
            "$e = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages(); "
            "if ($null -eq $e) { exit 0 }; "
            "$r = Await ($e.RecognizeAsync($b)) ([Windows.Media.Ocr.OcrResult]); "
            "$r.Lines | ForEach-Object { $_.Text }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception:
        return ""
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def call_vision_transcription(raw_bytes: bytes, file_name: str, timeout: float = 4.5) -> str:
    """Transcribe policy/contract image via Covexcode/OpenAI/Gemini with offline Windows OCR fallback."""
    digest = hashlib.sha256(raw_bytes).hexdigest()
    if digest in _OCR_CACHE:
        return _OCR_CACHE[digest]

    suffix = Path(file_name).suffix.lower().lstrip(".")
    mime = "image/jpeg" if suffix in ("jpg", "jpeg") else f"image/{suffix or 'png'}"
    b64 = base64.b64encode(raw_bytes).decode("ascii")

    chosen, key, mdl, base_url = resolve_llm_config()
    if chosen in ("covexcode", "openai") and key:
        try:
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
            txt = str(body["choices"][0]["message"]["content"] or "").strip()
            if txt:
                _OCR_CACHE[digest] = txt
                return txt
        except Exception:
            pass

    gemini_key = key if chosen == "gemini" else (os.getenv("GEMINI_API_KEY") or "").strip()
    if gemini_key:
        try:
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
            txt = str(body["candidates"][0]["content"]["parts"][0]["text"] or "").strip()
            if txt:
                _OCR_CACHE[digest] = txt
                return txt
        except Exception:
            pass

    local_txt = _extract_text_windows_ocr(raw_bytes)
    if local_txt:
        _OCR_CACHE[digest] = local_txt
        return local_txt

    raise ValueError(
        "Could not extract readable text from this image. "
        "Upload a clearer screenshot/photo, or use PDF, MD, TXT, or JSON."
    )
