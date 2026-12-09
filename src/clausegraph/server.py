"""FastAPI backend serving ClauseGraph's Relate engine, comparison API, and static UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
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
_BENCHMARK_CACHE: dict[str, Any] | None = None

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
def api_graph() -> dict[str, Any]:
    return get_graph_overview(DEFAULT_DB_PATH)


@app.post("/api/evaluate")
def api_evaluate(req: ScenarioRequest) -> dict[str, Any]:
    return evaluate_scenario(req.actor, req.action, req.conditions, db_path=DEFAULT_DB_PATH)


@app.post("/api/compare")
def api_compare(req: CompareRequest) -> dict[str, Any]:
    return compare_vector_vs_graph(req.question, req.actor, req.action, req.conditions, db_path=DEFAULT_DB_PATH)


@app.get("/api/scan")
def api_scan() -> dict[str, Any]:
    return scan_conflicts_and_cycles(DEFAULT_DB_PATH)


@app.get("/api/blast-radius/{control_code}")
def api_blast(control_code: str) -> dict[str, Any]:
    return control_blast_radius(control_code, db_path=DEFAULT_DB_PATH)


@app.post("/api/agent-ask")
def api_agent_ask(req: AgentRequest) -> dict[str, Any]:
    try:
        return ask_policy_agent(
            question=req.question,
            provider=req.provider,
            api_key=req.api_key,
            model=req.model,
            active_actor=req.active_actor,
            active_action=req.active_action,
            active_conditions=req.active_conditions,
            db_path=DEFAULT_DB_PATH,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Agent request failed: {exc}") from exc


@app.get("/api/viz-html", response_class=HTMLResponse)
def api_viz_html(actor: str | None = None) -> str:
    return export_viz_html(actor=actor, db_path=DEFAULT_DB_PATH)


@app.get("/api/benchmark")
def api_benchmark(refresh: bool = False) -> dict[str, Any]:
    global _BENCHMARK_CACHE
    if _BENCHMARK_CACHE is None or refresh:
        from clausegraph.benchmark import run_benchmark

        _BENCHMARK_CACHE = run_benchmark(DEFAULT_DB_PATH)
    return _BENCHMARK_CACHE


@app.post("/api/import-policy")
def api_import_policy(req: ImportPolicyRequest) -> dict[str, Any]:
    global _BENCHMARK_CACHE
    safe_name = Path(req.filename).name
    if not safe_name.lower().endswith((".md", ".json", ".txt")):
        safe_name += ".md"
    CUSTOM_PACKS_DIR.mkdir(parents=True, exist_ok=True)
    target = CUSTOM_PACKS_DIR / safe_name
    target.write_text(req.content, encoding="utf-8")
    try:
        stats = build_store(packs_dir=DEFAULT_PACKS_DIR, db_path=DEFAULT_DB_PATH, extra_dirs=[CUSTOM_PACKS_DIR])
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Failed to compile policy: {exc}") from exc
    _BENCHMARK_CACHE = None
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
    file: UploadFile = File(...),
    include_samples: bool = Form(True),
) -> dict[str, Any]:
    global _BENCHMARK_CACHE
    safe_name = Path(file.filename or "uploaded_policy.txt").name
    if not safe_name.lower().endswith((".pdf", ".md", ".txt", ".json", ".png", ".jpg", ".jpeg", ".webp")):
        raise HTTPException(status_code=400, detail="Supported formats: .pdf, .md, .txt, .json, .png, .jpg, .webp")
    raw = await file.read()
    CUSTOM_PACKS_DIR.mkdir(parents=True, exist_ok=True)
    target = CUSTOM_PACKS_DIR / safe_name
    target.write_bytes(raw)
    try:
        doc = load_policy_packs([target])[0]
        if not doc.clauses:
            raise ValueError(f"No readable policy clauses found inside '{safe_name}'.")
        if include_samples:
            stats = build_store(packs_dir=DEFAULT_PACKS_DIR, db_path=DEFAULT_DB_PATH, extra_dirs=[CUSTOM_PACKS_DIR])
        else:
            stats = build_store(packs_dir=CUSTOM_PACKS_DIR, db_path=DEFAULT_DB_PATH)
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Could not parse '{safe_name}': {exc}") from exc
    _BENCHMARK_CACHE = None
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
def api_get_uploaded_file(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    base_dir = CUSTOM_PACKS_DIR.resolve()
    target = (base_dir / safe_name).resolve()
    if target.parent != base_dir or not target.is_file():
        raise HTTPException(status_code=404, detail="Uploaded file not found")
    return FileResponse(target, content_disposition_type="inline")


@app.post("/api/reset-store")
def api_reset_store() -> dict[str, Any]:
    global _BENCHMARK_CACHE
    if CUSTOM_PACKS_DIR.exists():
        for p in CUSTOM_PACKS_DIR.iterdir():
            if p.is_file():
                p.unlink()
    stats = build_store(packs_dir=DEFAULT_PACKS_DIR, db_path=DEFAULT_DB_PATH)
    _BENCHMARK_CACHE = None
    return {"status": "reset", "stats": stats}
