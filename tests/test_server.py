"""End-to-end API tests for ClauseGraph FastAPI endpoints (zero API key required)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from clausegraph.llm_client import resolve_llm_config
from clausegraph.server import app

client = TestClient(app)


def test_index_and_health() -> None:
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["db_exists"] is True

    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert "ClauseGraph" in r_idx.text


def test_api_graph_and_scan() -> None:
    r_graph = client.get("/api/graph")
    assert r_graph.status_code == 200
    data = r_graph.json()
    assert data["stats"]["documents"] == 4
    assert data["stats"]["clauses"] == 25

    r_scan = client.get("/api/scan")
    assert r_scan.status_code == 200
    assert r_scan.json()["counts"]["cycles"] >= 1


def test_api_compare_trap1() -> None:
    r = client.post(
        "/api/compare",
        json={
            "question": "Can a contractor export EU customer PII with manager approval?",
            "actor": "Contractor",
            "action": "ExportCustomerPII",
            "conditions": ["RegionIsEU", "ManagerApproval"],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["vector_baseline"]["naive_verdict"] == "ALLOWED"
    assert body["graph_reasoning"]["verdict"] == "DENIED"


def test_api_agent_zero_key_fallback(monkeypatch) -> None:
    for var in ("CLAUSEGRAPH_LLM_PROVIDER", "COVEXCODE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    r = client.post(
        "/api/agent-ask",
        json={"question": "Can a vendor access production DB if SOC2 is expired?"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "deterministic_no_key"
    assert body["inferred_scenario"]["actor"] == "Vendor"
    assert body["inferred_scenario"]["action"] == "AccessProdDB"
    assert body["inferred_scenario"]["conditions"] == []
    assert body["citations_verified"] is True
    assert body["quotes_verified"] is True
    assert len(body["proof_rules"]) >= 1
    assert "source" in body["proof_rules"][0]
    assert "quote" in body["proof_rules"][0]


def test_api_agent_unmatched_without_key_does_not_fake_conflict(monkeypatch) -> None:
    for var in ("CLAUSEGRAPH_LLM_PROVIDER", "COVEXCODE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    r = client.post("/api/agent-ask", json={"question": "hlo"})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "no_policy_match"
    assert body["graph_result"] is None


def test_api_agent_active_scenario_followup_fixes_conflict(monkeypatch) -> None:
    for var in ("CLAUSEGRAPH_LLM_PROVIDER", "COVEXCODE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    r = client.post(
        "/api/agent-ask",
        json={
            "question": "how to fix this",
            "active_actor": "Vendor",
            "active_action": "AccessProdDB",
            "active_conditions": ["SOC2TypeIIValid"],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["inferred_scenario"]["actor"] == "Vendor"
    assert body["inferred_scenario"]["action"] == "AccessProdDB"
    assert body["graph_result"]["verdict"] == "AMBIGUOUS_CONFLICT"
    assert len(body["proof_rules"]) >= 2
    assert len(body["resolution_steps"]) >= 1


def test_api_agent_llm_handles_chat_without_hardcoding(monkeypatch) -> None:
    monkeypatch.setenv("CLAUSEGRAPH_LLM_PROVIDER", "covexcode")
    monkeypatch.setenv("COVEXCODE_API_KEY", "bx-test-key")
    monkeypatch.setattr(
        "clausegraph.agent.call_chat_completion",
        lambda *args, **kwargs: '{"intent": "chat", "answer": "Hey! DeepSeek is connected to ClauseGraph."}',
    )
    r = client.post("/api/agent-ask", json={"question": "hlo"})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "byo_key_agent"
    assert body["model"] == "deepseek-v4-flash"
    assert body["graph_result"] is None
    assert body["answer"] == "Hey! DeepSeek is connected to ClauseGraph."


def test_covexcode_llm_resolution_defaults(monkeypatch) -> None:
    monkeypatch.setenv("CLAUSEGRAPH_LLM_PROVIDER", "covexcode")
    monkeypatch.setenv("COVEXCODE_API_KEY", "bx-test-key")
    monkeypatch.setenv("COVEXCODE_ENDPOINT", "https://llm.covexcode.com/v1")
    monkeypatch.setenv("COVEXCODE_MODEL", "deepseek-v4-flash")
    provider, key, model, base_url = resolve_llm_config()
    assert provider == "covexcode"
    assert key == "bx-test-key"
    assert model == "deepseek-v4-flash"
    assert base_url == "https://llm.covexcode.com/v1"


def test_api_import_and_reset_policy() -> None:
    r_imp = client.post(
        "/api/import-policy",
        json={
            "filename": "Temp_Test.json",
            "content": '{"id":"DOC-TEMP","title":"Temp","clauses":[{"id":"TMP-1","title":"Temp Rule","text":"Allow temp.","effect":"ALLOW","actors":["Developer"],"actions":["RunTemp"]}]}',
        },
    )
    assert r_imp.status_code == 200
    assert r_imp.json()["stats"]["clauses"] == 26

    r_reset = client.post("/api/reset-store")
    assert r_reset.status_code == 200
    assert r_reset.json()["stats"]["clauses"] == 25


def test_api_upload_freeform_txt_and_reset() -> None:
    content = b"Contractors are strictly prohibited from exporting personal data without CISO written approval."
    r_up = client.post(
        "/api/upload-file",
        files={"file": ("freeform.txt", content, "text/plain")},
        data={"include_samples": "true"},
    )
    assert r_up.status_code == 200
    assert r_up.json()["stats"]["clauses"] == 26

    r_reset = client.post("/api/reset-store")
    assert r_reset.status_code == 200
    assert r_reset.json()["stats"]["clauses"] == 25


def test_api_live_markdown_clause_override_mutation() -> None:
    md = (
        "# Emergency Addendum\n"
        "## Clause 4.1: Emergency EU Contractor Override\n"
        "ALLOW Contractor ExportCustomerPII during EmergencyIncidentDeclared. "
        "OVERRIDES PRIV-9.3, REM-3.6. REQUIRES WrittenCISOApproval.\n"
    )
    try:
        r_imp = client.post(
            "/api/import-policy",
            json={"filename": "Emergency_Addendum.md", "content": md},
        )
        assert r_imp.status_code == 200
        body = r_imp.json()
        assert body["stats"]["clauses"] == 26
        assert body["focus"]["actor"] == "Contractor"
        assert body["focus"]["action"] == "ExportCustomerPII"

        r_eval = client.post(
            "/api/evaluate",
            json={
                "actor": "Contractor",
                "action": "ExportCustomerPII",
                "conditions": ["RegionIsEU", "WrittenCISOApproval", "DPAExecuted", "EmergencyIncidentDeclared"],
            },
        )
        assert r_eval.status_code == 200
        ev = r_eval.json()
        assert ev["verdict"] == "ALLOWED"
        assert any(o["from"] == "4.1" and o["to"] == "PRIV-9.3" for o in ev["override_chain"])
        assert any(o["from"] == "4.1" and o["to"] == "REM-3.6" for o in ev["override_chain"])
    finally:
        r_reset = client.post("/api/reset-store")
        assert r_reset.status_code == 200
        assert r_reset.json()["stats"]["clauses"] == 25


def test_api_viz_html() -> None:
    r = client.get("/api/viz-html?actor=Contractor")
    assert r.status_code == 200
    assert "<html" in r.text.lower()


def test_api_benchmark() -> None:
    r = client.get("/api/benchmark")
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 24
    assert data["graph_accuracy"] == 100.0
    assert data["vector_accuracy"] < 60.0
