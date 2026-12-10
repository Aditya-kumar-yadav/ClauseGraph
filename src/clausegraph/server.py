"""FastAPI backend serving ClauseGraph's Relate engine, comparison API, and static UI."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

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
    actionable = [c for c in doc.clauses if c.actors and c.actions]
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
    preview_text = "\n\n".join(f"[{c.id}] {c.title}\n{c.text}" for c in doc.clauses[:6])[:1600]
    return {
        "status": "imported",
        "file": safe_name,
        "stats": stats,
        "focus": focus,
        "clause_count": len(doc.clauses),
        "preview_text": preview_text,
    }


@app.post("/api/upload-file")
async def api_upload_file(
    request: Request,
    file: UploadFile = File(...),
    include_samples: bool = Form(True),
) -> dict[str, Any]:
    sid = _resolve_session_id(request)
    custom_dir, target_db = _writable_paths(sid)
    safe_name = Path(file.filename or "uploaded_policy.txt").name
    if not safe_name.lower().endswith((".pdf", ".md", ".txt", ".json", ".png", ".jpg", ".jpeg", ".webp")):
        raise HTTPException(status_code=400, detail="Supported formats: .pdf, .md, .txt, .json, .png, .jpg, .webp")
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        mb_limit = MAX_UPLOAD_BYTES // (1024 * 1024)
        raise HTTPException(status_code=413, detail=f"Uploaded file exceeds {mb_limit} MB limit for live extraction.")
    custom_dir.mkdir(parents=True, exist_ok=True)
    target = custom_dir / safe_name
    target.write_bytes(raw)
    try:
        doc = load_policy_packs([target])[0]
        if not doc.clauses:
            raise ValueError(f"No readable policy clauses found inside '{safe_name}'.")
        if include_samples:
            stats = build_store(packs_dir=DEFAULT_PACKS_DIR, db_path=target_db, extra_dirs=[custom_dir])
        else:
            stats = build_store(packs_dir=custom_dir, db_path=target_db)
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Could not parse '{safe_name}': {exc}") from exc
    _BENCHMARK_CACHE.pop(sid or "__default__", None)
    actionable = [c for c in doc.clauses if c.actors and c.actions]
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
    preview_text = "\n\n".join(f"[{c.id}] {c.title}\n{c.text}" for c in doc.clauses[:6])[:1600]
    return {
        "status": "uploaded",
        "file": safe_name,
        "stats": stats,
        "focus": focus,
        "clause_count": len(doc.clauses),
        "preview_text": preview_text,
    }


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
