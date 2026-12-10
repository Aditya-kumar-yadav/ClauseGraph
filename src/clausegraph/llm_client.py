"""Shared LLM configuration and OpenAI-compatible/Covexcode/Gemini/Anthropic helpers."""

from __future__ import annotations

import base64
import contextvars
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

_OCR_CACHE: dict[str, str] = {}
_OCR_STRUCTURED_CACHE: dict[str, dict[str, Any]] = {}
_RAPIDOCR_ENGINE: Any = None
_RAPIDOCR_INIT_ATTEMPTED = False
_RAPIDOCR_LOCK = threading.Lock()
_REQUEST_API_KEY: contextvars.ContextVar[str | None] = contextvars.ContextVar("cg_req_api_key", default=None)
_REQUEST_PROVIDER: contextvars.ContextVar[str | None] = contextvars.ContextVar("cg_req_provider", default=None)


def infer_provider_from_key(api_key: str | None) -> str | None:
    """Infer LLM provider from a pasted API key prefix."""
    k = (api_key or "").strip()
    if not k:
        return None
    if k.startswith("AIza"):
        return "gemini"
    if k.startswith("sk-ant-"):
        return "anthropic"
    if k.startswith("bx-"):
        return "covexcode"
    if k.startswith("sk-"):
        return "openai"
    return None


def set_request_llm_override(api_key: str | None, provider: str | None = None) -> tuple[Any, Any]:
    """Bind a per-request BYO API key (and optional provider) using contextvars."""
    clean_key = (api_key or "").strip() or None
    clean_prov = (provider or "").strip().lower() or infer_provider_from_key(clean_key)
    t1 = _REQUEST_API_KEY.set(clean_key)
    t2 = _REQUEST_PROVIDER.set(clean_prov)
    return t1, t2


def reset_request_llm_override(tokens: tuple[Any, Any]) -> None:
    """Restore per-request BYO API key contextvars."""
    _REQUEST_API_KEY.reset(tokens[0])
    _REQUEST_PROVIDER.reset(tokens[1])


def _disk_cache_enabled() -> bool:
    if os.getenv("CLAUSEGRAPH_CACHE_DIR"):
        return True
    return "PYTEST_CURRENT_TEST" not in os.environ


def _disk_cache_dir() -> Path:
    d = Path(os.getenv("CLAUSEGRAPH_CACHE_DIR") or (Path(tempfile.gettempdir()) / "clausegraph_cache"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_disk_cache_json(kind: str, key: str) -> dict[str, Any] | list[Any] | None:
    if not _disk_cache_enabled():
        return None
    safe_key = re.sub(r"[^a-zA-Z0-9._-]", "_", key)[:120]
    path = _disk_cache_dir() / f"{kind}_{safe_key}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def set_disk_cache_json(kind: str, key: str, payload: dict[str, Any] | list[Any]) -> None:
    if not _disk_cache_enabled():
        return
    safe_key = re.sub(r"[^a-zA-Z0-9._-]", "_", key)[:120]
    path = _disk_cache_dir() / f"{kind}_{safe_key}.json"
    try:
        path.write_text(json.dumps(payload), encoding="utf-8")
    except Exception:
        pass


class ExtractedClauseModel(BaseModel):
    id: str = ""
    title: str = ""
    effect: str = "REQUIRE"
    actors: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    requires: list[str] = Field(default_factory=list)
    unless: list[str] = Field(default_factory=list)
    overrides: list[str] = Field(default_factory=list)
    verbatim_quote: str = ""
    section: str = ""
    line_start: int = 1
    line_end: int = 1


class VisionExtractionPayload(BaseModel):
    verbatim_text: str = ""
    clauses: list[ExtractedClauseModel] = Field(default_factory=list)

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
    req_key = _REQUEST_API_KEY.get()
    req_prov = _REQUEST_PROVIDER.get()
    eff_api_key = (api_key or req_key or "").strip() or None
    explicit = (provider or req_prov or os.getenv("CLAUSEGRAPH_LLM_PROVIDER") or "").strip().lower()
    if not explicit or explicit == "auto":
        inferred = infer_provider_from_key(eff_api_key)
        if inferred:
            chosen = inferred
        elif eff_api_key or (os.getenv("COVEXCODE_API_KEY") or "").strip():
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
        key = (eff_api_key or os.getenv("COVEXCODE_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
        mdl = (model or os.getenv("COVEXCODE_MODEL") or DEFAULT_COVEXCODE_MODEL).strip()
        base_url = (os.getenv("COVEXCODE_ENDPOINT") or os.getenv("OPENAI_BASE_URL") or DEFAULT_COVEXCODE_ENDPOINT).strip()
        return "covexcode", key, mdl, base_url

    if chosen in ("openai", "openai_compatible", "custom"):
        key = (eff_api_key or os.getenv("OPENAI_API_KEY") or os.getenv("COVEXCODE_API_KEY") or "").strip()
        mdl = (model or os.getenv("OPENAI_MODEL") or "gpt-4o-mini").strip()
        base_url = (os.getenv("OPENAI_BASE_URL") or os.getenv("COVEXCODE_ENDPOINT") or "").strip() or None
        return "openai", key, mdl, base_url

    if chosen == "gemini":
        key = (eff_api_key or os.getenv("GEMINI_API_KEY") or "").strip()
        mdl = (model or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
        return "gemini", key, mdl, None

    if chosen == "anthropic":
        key = (eff_api_key or os.getenv("ANTHROPIC_API_KEY") or "").strip()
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


def _collect_candidate_keys(primary_key: str, chosen: str) -> list[str]:
    """Collect deduplicated API keys including comma-separated lists and backup env vars."""
    raw_parts = [p.strip() for p in re.split(r"[,;\s]+", primary_key or "") if p.strip()]
    if chosen == "covexcode":
        for env_name in ("COVEXCODE_API_KEYS", "COVEXCODE_API_KEY_BACKUP"):
            raw_parts.extend(p.strip() for p in re.split(r"[,;\s]+", os.getenv(env_name) or "") if p.strip())
    elif chosen == "openai":
        for env_name in ("OPENAI_API_KEYS", "OPENAI_API_KEY_BACKUP"):
            raw_parts.extend(p.strip() for p in re.split(r"[,;\s]+", os.getenv(env_name) or "") if p.strip())
    seen: set[str] = set()
    ordered: list[str] = []
    for k in raw_parts:
        if k not in seen:
            seen.add(k)
            ordered.append(k)
    return ordered


def call_openai_compatible(
    prompt: str,
    api_key: str,
    model: str,
    base_url: str | None = None,
    system_prompt: str = "You are a strict compliance auditor. Return valid JSON only.",
    timeout: float = 5.0,
) -> str:
    endpoint = (base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    keys = _collect_candidate_keys(api_key, "covexcode")
    last_exc: Exception | None = None
    for idx, cand_key in enumerate(keys):
        try:
            per_try_timeout = timeout if len(keys) == 1 else max(2.2, timeout / len(keys) + 0.8)
            body = _post_json(
                endpoint,
                headers={"Authorization": f"Bearer {cand_key}"},
                payload={
                    "model": model,
                    "temperature": 0.1,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt},
                    ],
                },
                timeout=per_try_timeout,
            )
            return body["choices"][0]["message"]["content"]
        except Exception as exc:
            last_exc = exc
            if idx + 1 < len(keys):
                continue
            raise
    if last_exc:
        raise last_exc
    raise ValueError("No API key provided.")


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
    """Invoke the configured LLM provider with automatic Gemini fallback if DeepSeek/OpenAI fails."""
    chosen, key, mdl, resolved_base = resolve_llm_config(provider, api_key, model)
    gemini_fallback_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    gemini_fallback_model = (os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()

    if not key:
        if chosen != "gemini" and gemini_fallback_key:
            return call_gemini(prompt, gemini_fallback_key, gemini_fallback_model, timeout=timeout)
        raise ValueError(f"No API key configured for provider '{chosen}'.")
    eff_base = base_url if base_url is not None else resolved_base
    if chosen in ("covexcode", "openai"):
        try:
            return call_openai_compatible(prompt, key, mdl, base_url=eff_base, system_prompt=system_prompt, timeout=timeout)
        except Exception:
            if gemini_fallback_key:
                return call_gemini(prompt, gemini_fallback_key, gemini_fallback_model, timeout=timeout)
            raise
    if chosen == "gemini":
        return call_gemini(prompt, key, mdl, timeout=timeout)
    return call_anthropic(prompt, key, mdl, timeout=timeout)


def _get_rapidocr_engine() -> Any:
    """Lazily initialize cross-platform RapidOCR ONNX engine thread-safely (Win/Mac/Linux)."""
    global _RAPIDOCR_ENGINE, _RAPIDOCR_INIT_ATTEMPTED
    with _RAPIDOCR_LOCK:
        if not _RAPIDOCR_INIT_ATTEMPTED:
            _RAPIDOCR_INIT_ATTEMPTED = True
            try:
                from rapidocr_onnxruntime import RapidOCR

                _RAPIDOCR_ENGINE = RapidOCR()
            except Exception:
                _RAPIDOCR_ENGINE = None
        return _RAPIDOCR_ENGINE


def _reconstruct_ocr_paragraphs(detections: list[Any]) -> str:
    """Sort RapidOCR bounding boxes into reading-order lines separated cleanly into paragraphs."""
    boxes: list[tuple[float, float, float, float, str]] = []
    for item in detections or []:
        if not item or len(item) < 2:
            continue
        quad, txt = item[0], str(item[1] or "").strip()
        conf = float(item[2]) if len(item) > 2 and item[2] is not None else 1.0
        if not txt or conf < 0.35 or not quad or len(quad) < 4:
            continue
        xs = [float(pt[0]) for pt in quad]
        ys = [float(pt[1]) for pt in quad]
        y_top, y_bot = min(ys), max(ys)
        boxes.append(((y_top + y_bot) / 2.0, min(xs), y_top, max(6.0, y_bot - y_top), txt))

    if not boxes:
        return ""

    heights = sorted(b[3] for b in boxes)
    median_h = heights[len(heights) // 2]
    row_tol = max(7.0, median_h * 0.55)
    boxes.sort(key=lambda b: (b[0], b[1]))

    lines: list[tuple[float, float, float, str]] = []
    cur_group: list[tuple[float, float, float, float, str]] = []
    cur_y = boxes[0][0]
    for box in boxes:
        if abs(box[0] - cur_y) <= row_tol:
            cur_group.append(box)
            cur_y = sum(x[0] for x in cur_group) / len(cur_group)
        else:
            cur_group.sort(key=lambda b: b[1])
            lines.append((
                min(x[2] for x in cur_group),
                max(x[2] + x[3] for x in cur_group),
                sum(x[3] for x in cur_group) / len(cur_group),
                " ".join(x[4] for x in cur_group),
            ))
            cur_group = [box]
            cur_y = box[0]
    if cur_group:
        cur_group.sort(key=lambda b: b[1])
        lines.append((
            min(x[2] for x in cur_group),
            max(x[2] + x[3] for x in cur_group),
            sum(x[3] for x in cur_group) / len(cur_group),
            " ".join(x[4] for x in cur_group),
        ))

    chunks: list[str] = []
    for idx, (y0, y1, lh, line_txt) in enumerate(lines):
        if idx > 0:
            prev_y1 = lines[idx - 1][1]
            gap = y0 - prev_y1
            chunks.append("\n\n" if gap > max(10.0, lh * 0.65) else "\n")
        chunks.append(line_txt)
    return "".join(chunks).strip()


def _prepare_ocr_image(raw_bytes: bytes):
    """Upscale narrow thumbnails (3x <450px, 2x <950px) with Lanczos and gentle grayscale normalization."""
    from PIL import Image, ImageOps

    img = Image.open(io.BytesIO(raw_bytes)).convert("L")
    extrema = img.getextrema()
    if extrema and (extrema[1] - extrema[0]) < 180:
        img = ImageOps.autocontrast(img, cutoff=0)
    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
    if img.width < 450:
        img = img.resize((img.width * 3, img.height * 3), resample=resampling)
    elif img.width < 950:
        img = img.resize((img.width * 2, img.height * 2), resample=resampling)
    return img.convert("RGB")


def _extract_text_rapidocr(raw_bytes: bytes) -> str:
    """Cross-platform offline OCR via RapidOCR ONNX (~150ms, Win/Mac/Linux)."""
    engine = _get_rapidocr_engine()
    if engine is None:
        return ""
    try:
        import numpy as np

        img = _prepare_ocr_image(raw_bytes)
        arr = np.array(img)
        with _RAPIDOCR_LOCK:
            result, _ = engine(arr)
        return _reconstruct_ocr_paragraphs(result or [])
    except Exception:
        return ""


def _extract_text_windows_ocr(raw_bytes: bytes) -> str:
    """Offline OCR fallback on Windows using built-in Windows.Media.Ocr via PowerShell."""
    if os.name != "nt":
        return ""
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = Path(tf.name)
        img = _prepare_ocr_image(raw_bytes)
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


_VISION_STRUCTURED_PROMPT = (
    "You are extracting legal/policy clauses from a document image.\n"
    "Return ONLY valid JSON matching this schema:\n"
    '{"verbatim_text": "full clean text preserving headings and paragraphs", '
    '"clauses": [{"id": "CLAUSE-1", "title": "immediate section heading (e.g. CONFIDENTIAL INFORMATION)", '
    '"effect": "ALLOW|DENY|REQUIRE", "actors": ["PascalCaseActor"], '
    '"actions": ["PascalCaseAction"], "requires": ["ConditionTag"], '
    '"unless": ["ExceptionTag"], "overrides": ["TargetClauseId"], '
    '"verbatim_quote": "exact quote of the clause", "section": "immediate heading directly above this clause (never PARTIES unless the clause itself is inside PARTIES)", '
    '"line_start": 1, "line_end": 1}]}\n'
    "Rules: Do NOT turn standalone titles or section headers like NON-DISCLOSURE into clauses. "
    "If a prohibition says 'without obtaining consent', add 'ObtainingConsent' to 'unless'. "
    "Merge wrapped lines belonging to one obligation into a single clause with accurate line_start..line_end."
)


def _parse_vision_payload(raw_text: str) -> tuple[str, list[dict[str, Any]]]:
    """Parse structured Vision JSON response into (verbatim_text, validated_clauses)."""
    try:
        parsed_dict = extract_json_block(raw_text)
        payload = VisionExtractionPayload.model_validate(parsed_dict)
        clauses: list[dict[str, Any]] = []
        for idx, cl in enumerate(payload.clauses, start=1):
            eff = cl.effect.strip().upper()
            if eff not in ("ALLOW", "DENY", "REQUIRE"):
                eff = "REQUIRE"
            quote = cl.verbatim_quote.strip()
            if not quote:
                continue
            clauses.append({
                "id": cl.id.strip() or f"VIS-{idx}",
                "title": cl.title.strip() or f"Clause {idx}",
                "effect": eff,
                "actors": [a.strip() for a in cl.actors if a.strip()],
                "actions": [a.strip() for a in cl.actions if a.strip()],
                "requires": [r.strip() for r in cl.requires if r.strip()],
                "unless": [u.strip() for u in cl.unless if u.strip()],
                "overrides": [o.strip() for o in cl.overrides if o.strip()],
                "verbatim_quote": quote,
                "section": cl.section.strip() or "Extracted Clause",
                "line_start": max(1, int(cl.line_start)),
                "line_end": max(1, int(cl.line_end)),
            })
        text = payload.verbatim_text.strip() or "\n\n".join(c["verbatim_quote"] for c in clauses)
        return text, clauses
    except Exception:
        return raw_text.strip(), []


def call_vision_structured(raw_bytes: bytes, file_name: str, timeout: float = 4.5) -> dict[str, Any]:
    """Extract verbatim text and schema-constrained clauses with SHA-256 disk/RAM cache and OCR fallbacks."""
    chosen, key, mdl, base_url = resolve_llm_config()
    has_gem = bool((os.getenv("GEMINI_API_KEY") or "").strip())
    mode_tag = f"{chosen}:{mdl}" if key else ("gemini" if has_gem else "offline")
    digest = hashlib.sha256(raw_bytes).hexdigest()
    cache_key = f"{digest}_v4_{mode_tag}"

    if cache_key in _OCR_STRUCTURED_CACHE:
        return {**_OCR_STRUCTURED_CACHE[cache_key], "cache_hit": True}
    if digest in _OCR_STRUCTURED_CACHE and not key and not has_gem:
        return {**_OCR_STRUCTURED_CACHE[digest], "cache_hit": True}
    if digest in _OCR_CACHE and _OCR_CACHE[digest] and not key and not has_gem:
        return {"text": _OCR_CACHE[digest], "clauses": [], "ocr_engine": "cache", "cache_hit": True}

    disk_hit = get_disk_cache_json("ocr", cache_key)
    if isinstance(disk_hit, dict) and (disk_hit.get("text") or disk_hit.get("clauses")):
        _OCR_STRUCTURED_CACHE[cache_key] = disk_hit
        _OCR_CACHE[digest] = str(disk_hit.get("text") or "")
        return {**disk_hit, "cache_hit": True}

    suffix = Path(file_name).suffix.lower().lstrip(".")
    mime = "image/jpeg" if suffix in ("jpg", "jpeg") else f"image/{suffix or 'png'}"
    b64 = base64.b64encode(raw_bytes).decode("ascii")

    if chosen in ("covexcode", "openai") and key:
        endpoint = (base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        for cand_key in _collect_candidate_keys(key, chosen):
            try:
                body = _post_json(
                    endpoint,
                    headers={"Authorization": f"Bearer {cand_key}"},
                    payload={
                        "model": mdl,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": _VISION_STRUCTURED_PROMPT},
                                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                                ],
                            }
                        ],
                    },
                    timeout=timeout,
                )
                raw_reply = str(body["choices"][0]["message"]["content"] or "").strip()
                txt, clauses = _parse_vision_payload(raw_reply)
                if txt or clauses:
                    res = {"text": txt, "clauses": clauses, "ocr_engine": f"vision:{chosen}"}
                    _OCR_CACHE[digest] = txt
                    _OCR_STRUCTURED_CACHE[cache_key] = res
                    set_disk_cache_json("ocr", cache_key, res)
                    return {**res, "cache_hit": False}
            except Exception:
                continue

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
                                {"text": _VISION_STRUCTURED_PROMPT},
                                {"inline_data": {"mime_type": mime, "data": b64}},
                            ]
                        }
                    ],
                    "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
                },
                timeout=timeout,
            )
            raw_reply = str(body["candidates"][0]["content"]["parts"][0]["text"] or "").strip()
            txt, clauses = _parse_vision_payload(raw_reply)
            if txt or clauses:
                res = {"text": txt, "clauses": clauses, "ocr_engine": "vision:gemini"}
                _OCR_CACHE[digest] = txt
                _OCR_STRUCTURED_CACHE[cache_key] = res
                set_disk_cache_json("ocr", cache_key, res)
                return {**res, "cache_hit": False}
        except Exception:
            pass

    rapid_txt = _extract_text_rapidocr(raw_bytes)
    if rapid_txt:
        res = {"text": rapid_txt, "clauses": [], "ocr_engine": "rapidocr"}
        _OCR_CACHE[digest] = rapid_txt
        _OCR_STRUCTURED_CACHE[cache_key] = res
        set_disk_cache_json("ocr", cache_key, res)
        return {**res, "cache_hit": False}

    local_txt = _extract_text_windows_ocr(raw_bytes)
    if local_txt:
        res = {"text": local_txt, "clauses": [], "ocr_engine": "windows_ocr"}
        _OCR_CACHE[digest] = local_txt
        _OCR_STRUCTURED_CACHE[cache_key] = res
        set_disk_cache_json("ocr", cache_key, res)
        return {**res, "cache_hit": False}

    raise ValueError(
        "Could not extract readable text from this image. "
        "Upload a clearer screenshot/photo, or use PDF, MD, TXT, or JSON."
    )


def call_vision_transcription(raw_bytes: bytes, file_name: str, timeout: float = 4.5) -> str:
    """Transcribe policy/contract image using Vision LLM or cross-platform offline OCR."""
    return str(call_vision_structured(raw_bytes, file_name, timeout=timeout)["text"])
