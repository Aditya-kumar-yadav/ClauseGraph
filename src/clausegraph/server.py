"""FastAPI backend serving ClauseGraph's Relate engine, comparison API, and static UI."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import anyio
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from clausegraph.agent import ask_policy_agent
from clausegraph.db import DEFAULT_DB_PATH
from clausegraph.graph_engine import (
    compare_vector_vs_graph,
    control_blast_radius,
    evaluate_scenario,
    export_viz_html,
    get_graph_overview,
    scan_conflicts_and_cycles,
)
from clausegraph.ingest import CUSTOM_PACKS_DIR, DEFAULT_PACKS_DIR, build_store, load_policy_packs
from clausegraph.llm_client import resolve_llm_config

load_dotenv()

WEB_DIR = Path(__file__).resolve().parents[2] / "web"
SESSIONS_DIR = Path(tempfile.gettempdir()) / "clausegraph_sessions"
MAX_UPLOAD_BYTES = int(os.getenv("CLAUSEGRAPH_MAX_UPLOAD_BYTES", str(5 * 1024 * 1024)))
_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_BENCHMARK_CACHE: dict[str, dict[str, Any]] = {}


def _resolve_session_id(request: Request) -> str | None:
    raw = (request.headers.get("X-ClauseGraph-Session") or request.query_params.get("sid") or "").strip()
    if raw and _SESSION_RE.match(raw):
        return raw
    return None


def _prune_old_sessions(max_age_secs: int = 4 * 3600) -> None:
    if not SESSIONS_DIR.exists():
        return
    cutoff = time.time() - max_age_secs
    for entry in SESSIONS_DIR.iterdir():
        try:
            if entry.is_dir() and entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            pass


def _active_db_path(sid: str | None) -> Path:
    if sid:
        sess_db = SESSIONS_DIR / sid / "policies.rl"
        if sess_db.exists():
            return sess_db
    return DEFAULT_DB_PATH


def _writable_paths(sid: str | None) -> tuple[Path, Path]:
    if not sid:
        return CUSTOM_PACKS_DIR, DEFAULT_DB_PATH
    _prune_old_sessions()
    sess_root = SESSIONS_DIR / sid
    custom_dir = sess_root / "custom_packs"
    custom_dir.mkdir(parents=True, exist_ok=True)
    return custom_dir, sess_root / "policies.rl"

app = FastAPI(
    title="ClauseGraph",
    description="Local-first policy and contract contradiction debugger powered by Relate by Neo4j",
    version="0.1.0",
)

if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.middleware("http")
async def _byo_llm_key_middleware(request: Request, call_next):
    from clausegraph.llm_client import reset_request_llm_override, set_request_llm_override

    api_key = request.headers.get("X-LLM-Api-Key")
    provider = request.headers.get("X-LLM-Provider")
    tokens = set_request_llm_override(api_key, provider)
    try:
        return await call_next(request)
    finally:
        reset_request_llm_override(tokens)


class ScenarioRequest(BaseModel):
    actor: str
    action: str
    conditions: list[str] = Field(default_factory=list)


class CompareRequest(ScenarioRequest):
    question: str


class AgentRequest(BaseModel):
    question: str
    provider: str | None = None
    api_key: str | None = None
    model: str | None = None
    active_actor: str | None = None
    active_action: str | None = None
    active_conditions: list[str] | None = None
    selected_clause_id: str | None = None
    history: list[dict[str, str]] = Field(default_factory=list)


class ImportPolicyRequest(BaseModel):
    filename: str = "custom_policy.md"
    content: str


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    index_file = WEB_DIR / "index.html"
    if not index_file.exists():
        return "<h1>ClauseGraph API running</h1><p>UI directory not found.</p>"
    return index_file.read_text(encoding="utf-8")


@app.get("/api/health")
def health() -> dict[str, Any]:
    llm_provider, llm_key, llm_model, _ = resolve_llm_config()
    return {
        "status": "ok",
        "db_exists": DEFAULT_DB_PATH.exists(),
        "db_path": str(DEFAULT_DB_PATH),
        "llm_provider": llm_provider,
        "llm_model": llm_model,
        "llm_configured": bool(llm_key),
    }


@app.get("/api/graph")
def api_graph(request: Request) -> dict[str, Any]:
    sid = _resolve_session_id(request)
    return get_graph_overview(_active_db_path(sid))


@app.post("/api/evaluate")
def api_evaluate(req: ScenarioRequest, request: Request) -> dict[str, Any]:
    sid = _resolve_session_id(request)
    return evaluate_scenario(req.actor, req.action, req.conditions, db_path=_active_db_path(sid))


@app.post("/api/compare")
def api_compare(req: CompareRequest, request: Request) -> dict[str, Any]:
    sid = _resolve_session_id(request)
    return compare_vector_vs_graph(req.question, req.actor, req.action, req.conditions, db_path=_active_db_path(sid))


@app.get("/api/scan")
def api_scan(request: Request) -> dict[str, Any]:
    sid = _resolve_session_id(request)
    return scan_conflicts_and_cycles(_active_db_path(sid))


@app.get("/api/blast-radius/{control_code}")
def api_blast(control_code: str, request: Request) -> dict[str, Any]:
    sid = _resolve_session_id(request)
    return control_blast_radius(control_code, db_path=_active_db_path(sid))


@app.post("/api/agent-ask")
def api_agent_ask(req: AgentRequest, request: Request) -> dict[str, Any]:
    sid = _resolve_session_id(request)
    try:
        return ask_policy_agent(
            question=req.question,
            provider=req.provider,
            api_key=req.api_key,
            model=req.model,
            active_actor=req.active_actor,
            active_action=req.active_action,
            active_conditions=req.active_conditions,
            selected_clause_id=req.selected_clause_id,
            history=req.history,
            db_path=_active_db_path(sid),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Agent request failed: {exc}") from exc


@app.get("/api/viz-html", response_class=HTMLResponse)
def api_viz_html(request: Request, actor: str | None = None) -> str:
    sid = _resolve_session_id(request)
    return export_viz_html(actor=actor, db_path=_active_db_path(sid))


@app.get("/api/benchmark")
def api_benchmark(request: Request, refresh: bool = False) -> dict[str, Any]:
    sid = _resolve_session_id(request)
    cache_key = sid or "__default__"
    if cache_key not in _BENCHMARK_CACHE or refresh:
        from clausegraph.benchmark import run_benchmark

        _BENCHMARK_CACHE[cache_key] = run_benchmark(_active_db_path(sid))
    return _BENCHMARK_CACHE[cache_key]


def _serialize_clause(c: Any) -> dict[str, Any]:
    return {
        "id": c.id,
        "title": c.title,
        "text": c.text,
        "effect": c.effect,
        "section": c.section,
        "file_name": c.file_name,
        "line_ref": c.line_ref,
        "actors": c.actors,
        "actions": c.actions,
        "requires": c.requires,
        "unless_conds": c.unless,
        "controls": c.controls,
    }


def _build_upload_payload(
    docs: Any,
    safe_names: str | list[str],
    stats: dict[str, Any],
    status: str,
    cache_hit: bool = False,
    doc_cache_flags: list[bool] | None = None,
) -> dict[str, Any]:
    doc_list = docs if isinstance(docs, list) else [docs]
    name_list = safe_names if isinstance(safe_names, list) else [safe_names]
    all_clauses = [c for d in doc_list for c in d.clauses]
    actionable = [c for c in all_clauses if c.actors and c.actions]
    first_clause = next((c for c in actionable if c.requires or c.overrides), actionable[0] if actionable else None)
    focus = (
        {
            "actor": first_clause.actors[0],
            "action": first_clause.actions[0],
            "conditions": first_clause.requires or first_clause.when,
        }
        if first_clause
        else None
    )
    primary_doc = doc_list[0]
    primary_name = name_list[0]
    preview_text = "\n\n".join(f"[{c.id}] ({c.file_name}) {c.title}\n{c.text}" for c in all_clauses[:8])[:2000]
    serialized_docs = [
        {
            "id": d.id,
            "title": d.title,
            "file": fname,
            "clause_count": len(d.clauses),
            "cache_hit": doc_cache_flags[idx] if doc_cache_flags and idx < len(doc_cache_flags) else cache_hit,
            "clauses": [_serialize_clause(c) for c in d.clauses],
        }
        for idx, (d, fname) in enumerate(zip(doc_list, name_list))
    ]
    return {
        "status": status,
        "file": primary_name,
        "files": name_list,
        "file_count": len(name_list),
        "stats": stats,
        "focus": focus,
        "clause_count": len(all_clauses),
        "preview_text": preview_text,
        "cache_hit": cache_hit,
        "uploaded_doc": {
            "id": primary_doc.id if len(doc_list) == 1 else "BATCH",
            "title": primary_doc.title if len(doc_list) == 1 else f"{len(doc_list)} Uploaded Files",
            "file": primary_name,
            "clauses": [_serialize_clause(c) for c in all_clauses],
        },
        "uploaded_docs": serialized_docs,
    }


@app.post("/api/import-policy")
def api_import_policy(req: ImportPolicyRequest, request: Request) -> dict[str, Any]:
    sid = _resolve_session_id(request)
    custom_dir, target_db = _writable_paths(sid)
    safe_name = Path(req.filename).name
    if not safe_name.lower().endswith((".md", ".json", ".txt")):
        safe_name += ".md"
    if len(req.content.encode("utf-8")) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Pasted policy exceeds 5 MB limit.")
    custom_dir.mkdir(parents=True, exist_ok=True)
    target = custom_dir / safe_name
    target.write_text(req.content, encoding="utf-8")
    try:
        stats = build_store(packs_dir=DEFAULT_PACKS_DIR, db_path=target_db, extra_dirs=[custom_dir])
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Failed to compile policy: {exc}") from exc
    _BENCHMARK_CACHE.pop(sid or "__default__", None)
    doc = load_policy_packs([target])[0]
    return _build_upload_payload([doc], [safe_name], stats, status="imported")


@app.post("/api/prescan-file")
async def api_prescan_file(
    request: Request,
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """Run fast, zero-LLM offline pre-extraction immediately when a file is dropped/added."""
    from clausegraph.ingest import extract_offline_preview

    safe_name = Path(file.filename or "uploaded_policy.txt").name
    allowed_exts = (".pdf", ".md", ".txt", ".json", ".png", ".jpg", ".jpeg", ".webp")
    if not safe_name.lower().endswith(allowed_exts):
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file '{safe_name}'. Supported: .pdf, .md, .txt, .json, .png, .jpg, .webp",
        )
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        mb_limit = MAX_UPLOAD_BYTES // (1024 * 1024)
        raise HTTPException(status_code=413, detail=f"'{safe_name}' exceeds {mb_limit} MB limit.")

    sid = _resolve_session_id(request)
    custom_dir, _ = _writable_paths(sid)
    custom_dir.mkdir(parents=True, exist_ok=True)
    target = custom_dir / safe_name
    target.write_bytes(raw)

    try:
        doc, engine, was_cached = await anyio.to_thread.run_sync(extract_offline_preview, raw, safe_name)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Pre-scan issue on '{safe_name}': {exc}") from exc

    return {
        "status": "prescanned",
        "file": safe_name,
        "bytes": len(raw),
        "clause_count": len(doc.clauses),
        "engine": engine,
        "cache_hit": was_cached,
        "preview_text": "\n".join(f"[{c.id}] {c.text}" for c in doc.clauses[:4])[:600],
    }


@app.post("/api/upload-file")
async def api_upload_file(
    request: Request,
    file: UploadFile | None = File(default=None),
    files: list[UploadFile] = File(default=[]),
    include_samples: bool = Form(True),
) -> dict[str, Any]:
    import hashlib
    from clausegraph.ingest import MAX_PDF_PAGES, _PDF_PAGES_CACHE
    from clausegraph.llm_client import _OCR_STRUCTURED_CACHE, get_disk_cache_json

    upload_list = [f for f in ([file] + list(files)) if f is not None and f.filename]
    if not upload_list:
        raise HTTPException(status_code=400, detail="No files provided.")
    if len(upload_list) > 10:
        raise HTTPException(status_code=400, detail="Maximum 10 files allowed per batch upload.")

    sid = _resolve_session_id(request)
    custom_dir, target_db = _writable_paths(sid)
    custom_dir.mkdir(parents=True, exist_ok=True)

    saved_targets: list[Path] = []
    saved_names: list[str] = []
    used_batch_names: set[str] = set()
    parsed_docs: list[Any] = []
    cache_flags: list[bool] = []
    total_bytes = 0
    allowed_exts = (".pdf", ".md", ".txt", ".json", ".png", ".jpg", ".jpeg", ".webp")
    page_limit = int(os.getenv("CLAUSEGRAPH_MAX_PDF_PAGES", str(MAX_PDF_PAGES)))

    try:
        for batch_idx, up in enumerate(upload_list, start=1):
            raw_name = Path(up.filename or f"doc_{batch_idx}.txt").name
            if not raw_name.lower().endswith(allowed_exts):
                raise HTTPException(
                    status_code=400,
                    detail=f"Unsupported file '{raw_name}'. Supported: .pdf, .md, .txt, .json, .png, .jpg, .webp",
                )
            safe_name = raw_name
            if safe_name in used_batch_names:
                p_obj = Path(raw_name)
                n_suffix = 2
                while f"{p_obj.stem}_{n_suffix}{p_obj.suffix}" in used_batch_names:
                    n_suffix += 1
                safe_name = f"{p_obj.stem}_{n_suffix}{p_obj.suffix}"
            used_batch_names.add(safe_name)

            raw = await up.read(MAX_UPLOAD_BYTES + 1)
            if len(raw) > MAX_UPLOAD_BYTES:
                mb_limit = MAX_UPLOAD_BYTES // (1024 * 1024)
                raise HTTPException(status_code=413, detail=f"'{safe_name}' exceeds {mb_limit} MB limit.")
            total_bytes += len(raw)
            if total_bytes > MAX_UPLOAD_BYTES * 3:
                raise HTTPException(status_code=413, detail="Total batch upload size exceeds 15 MB limit.")

            digest = hashlib.sha256(raw).hexdigest()
            suffix = Path(safe_name).suffix.lower()
            was_cached = False
            if suffix in (".png", ".jpg", ".jpeg", ".webp"):
                was_cached = any(k.startswith(digest) for k in _OCR_STRUCTURED_CACHE) or bool(
                    get_disk_cache_json("ocr", f"{digest}_v4_offline")
                )
            elif suffix == ".pdf":
                pdf_key = f"{digest}_p{page_limit}"
                was_cached = pdf_key in _PDF_PAGES_CACHE or bool(get_disk_cache_json("pdf", pdf_key))

            target = custom_dir / safe_name
            target.write_bytes(raw)
            saved_targets.append(target)

            loaded_batch = await anyio.to_thread.run_sync(load_policy_packs, [target])
            doc = loaded_batch[0]
            if not doc.clauses:
                raise ValueError(f"No readable policy clauses found inside '{safe_name}'.")
            doc.file_name = safe_name
            for cl in doc.clauses:
                cl.file_name = safe_name
            saved_names.append(safe_name)
            parsed_docs.append(doc)
            cache_flags.append(was_cached)

        # Build Relate .rl store + 384-dim vector index ONCE after all files finish extracting
        if include_samples:
            stats = await anyio.to_thread.run_sync(
                lambda: build_store(packs_dir=DEFAULT_PACKS_DIR, db_path=target_db, extra_dirs=[custom_dir])
            )
        else:
            stats = await anyio.to_thread.run_sync(
                lambda: build_store(packs_dir=custom_dir, db_path=target_db)
            )
    except HTTPException:
        for t in saved_targets:
            t.unlink(missing_ok=True)
        raise
    except Exception as exc:
        for t in saved_targets:
            t.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Batch extraction failed: {exc}") from exc

    _BENCHMARK_CACHE.pop(sid or "__default__", None)
    all_cached = bool(cache_flags) and all(cache_flags)
    return _build_upload_payload(
        parsed_docs,
        saved_names,
        stats,
        status="uploaded",
        cache_hit=all_cached,
        doc_cache_flags=cache_flags,
    )


@app.get("/api/uploaded-file/{filename}")
def api_get_uploaded_file(filename: str, request: Request) -> FileResponse:
    sid = _resolve_session_id(request)
    custom_dir = (SESSIONS_DIR / sid / "custom_packs") if sid else CUSTOM_PACKS_DIR
    safe_name = Path(filename).name
    base_dir = custom_dir.resolve()
    target = (base_dir / safe_name).resolve()
    if target.parent != base_dir or not target.is_file():
        raise HTTPException(status_code=404, detail="Uploaded file not found")
    return FileResponse(target, content_disposition_type="inline")


@app.post("/api/reset-store")
def api_reset_store(request: Request) -> dict[str, Any]:
    sid = _resolve_session_id(request)
    _BENCHMARK_CACHE.pop(sid or "__default__", None)
    if sid:
        sess_root = SESSIONS_DIR / sid
        if sess_root.exists():
            shutil.rmtree(sess_root, ignore_errors=True)
        stats = get_graph_overview(DEFAULT_DB_PATH)["stats"]
        return {"status": "reset", "stats": stats}
    if CUSTOM_PACKS_DIR.exists():
        for p in CUSTOM_PACKS_DIR.iterdir():
            if p.is_file():
                p.unlink()
    stats = build_store(packs_dir=DEFAULT_PACKS_DIR, db_path=DEFAULT_DB_PATH)
    return {"status": "reset", "stats": stats}
