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


def test_api_agent_refuses_off_topic_with_zero_tokens(monkeypatch) -> None:
    called = False

    def _should_not_run(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("LLM must not be invoked on Layer-1 out-of-scope prompts")

    monkeypatch.setenv("CLAUSEGRAPH_LLM_PROVIDER", "covexcode")
    monkeypatch.setenv("COVEXCODE_API_KEY", "bx-test-key")
    monkeypatch.setattr("clausegraph.agent.call_chat_completion", _should_not_run)

    for bad_q in ("what is 2+2", "hlo", "tell me a joke"):
        r = client.post("/api/agent-ask", json={"question": bad_q})
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "REFUSED_OUT_OF_SCOPE"
        assert body["graph_result"] is None
        assert body["cypher"] is None
        assert "Out of scope" in body["answer"]
    assert called is False


def test_api_agent_no_clause_found_for_unrelated_policy_topic(monkeypatch) -> None:
    for var in ("CLAUSEGRAPH_LLM_PROVIDER", "COVEXCODE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    r = client.post("/api/agent-ask", json={"question": "What is the PTO vacation policy?"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "NO_CLAUSE_FOUND"
    assert body["graph_result"] is None
    assert "No clauses in the loaded policies.rl store govern" in body["answer"]


def test_api_agent_multi_intent_routing(monkeypatch) -> None:
    for var in ("CLAUSEGRAPH_LLM_PROVIDER", "COVEXCODE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    r_trace = client.post("/api/agent-ask", json={"question": "Why was SEC-2.4 overridden?"})
    assert r_trace.status_code == 200
    b_trace = r_trace.json()
    assert b_trace["intent"] == "trace_override"
    assert "PRIV-9.1" in b_trace["cited_clauses"]
    assert "MATCH" in b_trace["cypher"]

    r_scan = client.post("/api/agent-ask", json={"question": "Are there any conflicting SLA rules or loops?"})
    assert r_scan.status_code == 200
    b_scan = r_scan.json()
    assert b_scan["intent"] == "scan_conflicts"
    assert len(b_scan["proof_rules"]) >= 2
    assert "MATCH" in b_scan["cypher"]

    r_blast = client.post("/api/agent-ask", json={"question": "What breaks if GDPR-Art28 changes?"})
    assert r_blast.status_code == 200
    b_blast = r_blast.json()
    assert b_blast["intent"] == "blast_radius"
    assert "GDPR-Art28" in b_blast["answer"]
    assert len(b_blast["proof_rules"]) >= 2
    assert "MATCH" in b_blast["cypher"]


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


def test_api_agent_llm_grounded_synthesis(monkeypatch) -> None:
    monkeypatch.setenv("CLAUSEGRAPH_LLM_PROVIDER", "covexcode")
    monkeypatch.setenv("COVEXCODE_API_KEY", "bx-test-key")
    calls = iter([
        '{"intent": "trace_override", "clause_id": "SEC-2.4"}',
        '{"answer": "SEC-2.4 is overridden by PRIV-9.1 for EU data [SEC-2.4 | InfoSec_Policy.md].", "cited_clauses": ["SEC-2.4"], "quotes": []}',
    ])
    monkeypatch.setattr("clausegraph.agent.call_chat_completion", lambda *args, **kwargs: next(calls))
    r = client.post("/api/agent-ask", json={"question": "Why was SEC-2.4 overridden?"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "OK_GROUNDED_LLM"
    assert body["mode"] == "byo_key_agent"
    assert body["intent"] == "trace_override"
    assert body["model"] == "deepseek-v4-flash"
    assert body["citations_verified"] is True
    assert "MATCH" in body["cypher"]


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


def test_api_upload_image_offline_ocr_and_reset(monkeypatch) -> None:
    import io
    from PIL import Image, ImageDraw

    for var in ("CLAUSEGRAPH_LLM_PROVIDER", "COVEXCODE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    img = Image.new("RGB", (900, 180), "white")
    draw = ImageDraw.Draw(img)
    draw.text((30, 60), "Contractors are strictly prohibited from exporting personal data without written CISO approval.", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    try:
        r_up = client.post(
            "/api/upload-file",
            files={"file": ("policy_shot.png", buf.getvalue(), "image/png")},
            data={"include_samples": "true"},
        )
        assert r_up.status_code == 200
        body = r_up.json()
        assert body["clause_count"] >= 1
        assert body["stats"]["clauses"] >= 26
    finally:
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


def test_api_session_isolation_keeps_baseline_immutable() -> None:
    headers_a = {"X-ClauseGraph-Session": "judge_a_demo"}
    headers_b = {"X-ClauseGraph-Session": "judge_b_demo"}
    content = b"Contractors must retain signed NDA records before exporting analytics summaries."

    try:
        r_up = client.post(
            "/api/upload-file",
            headers=headers_a,
            files={"file": ("judge_a_policy.txt", content, "text/plain")},
            data={"include_samples": "true"},
        )
        assert r_up.status_code == 200
        assert r_up.json()["stats"]["documents"] == 5

        r_a = client.get("/api/graph", headers=headers_a)
        assert r_a.status_code == 200
        assert r_a.json()["stats"]["documents"] == 5

        # Concurrent judge B and immutable baseline remain clean (4 docs / 25 clauses)
        r_b = client.get("/api/graph", headers=headers_b)
        assert r_b.status_code == 200
        assert r_b.json()["stats"]["documents"] == 4
        assert r_b.json()["stats"]["clauses"] == 25

        r_base = client.get("/api/graph")
        assert r_base.status_code == 200
        assert r_base.json()["stats"]["documents"] == 4
    finally:
        r_rst = client.post("/api/reset-store", headers=headers_a)
        assert r_rst.status_code == 200
        assert r_rst.json()["stats"]["documents"] == 4
        assert r_rst.json()["stats"]["clauses"] == 25


def test_api_upload_returns_uploaded_doc_and_hits_image_cache(monkeypatch) -> None:
    import io
    from PIL import Image, ImageDraw
    from clausegraph import llm_client

    for var in ("CLAUSEGRAPH_LLM_PROVIDER", "COVEXCODE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    llm_client._OCR_CACHE.clear()
    llm_client._OCR_STRUCTURED_CACHE.clear()

    img = Image.new("RGB", (920, 180), "white")
    draw = ImageDraw.Draw(img)
    draw.text((30, 60), "Receiving Party shall not disclose Confidential Information without approval.", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw_png = buf.getvalue()

    headers = {"X-ClauseGraph-Session": "cache_ui_sess"}
    try:
        r1 = client.post("/api/upload-file", headers=headers, files={"file": ("shot.png", raw_png, "image/png")})
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["cache_hit"] is False
        assert b1["uploaded_doc"]["clauses"]

        r2 = client.post("/api/upload-file", headers=headers, files={"file": ("shot.png", raw_png, "image/png")})
        assert r2.status_code == 200
        assert r2.json()["cache_hit"] is True
    finally:
        client.post("/api/reset-store", headers=headers)


def test_api_upload_size_and_pdf_page_limits(monkeypatch) -> None:
    import pymupdf
    import clausegraph.server as srv

    monkeypatch.setattr(srv, "MAX_UPLOAD_BYTES", 64)
    r_big = client.post(
        "/api/upload-file",
        headers={"X-ClauseGraph-Session": "limit_test_sess"},
        files={"file": ("too_big.txt", b"X" * 128, "text/plain")},
    )
    assert r_big.status_code == 413

    monkeypatch.undo()
    monkeypatch.setenv("CLAUSEGRAPH_MAX_PDF_PAGES", "1")
    doc = pymupdf.open()
    for i in range(2):
        page = doc.new_page()
        page.insert_text((50, 50), f"Contractors must comply with page {i + 1} safeguards.")
    pdf_bytes = doc.tobytes()

    r_pdf = client.post(
        "/api/upload-file",
        headers={"X-ClauseGraph-Session": "limit_test_sess"},
        files={"file": ("two_pages.pdf", pdf_bytes, "application/pdf")},
    )
    assert r_pdf.status_code == 400
    assert "max allowed: 1 pages" in r_pdf.json()["detail"]


def test_api_batch_upload_multiple_files_merges_entities_once() -> None:
    import io
    import pymupdf

    doc = pymupdf.open()
    pg = doc.new_page()
    pg.insert_text((60, 60), "VENDOR POLICY\nContractors must maintain SOC2 compliance before accessing production logs.")
    pdf_bytes = doc.tobytes()
    doc.close()

    txt_bytes = b"Contractors shall not export personal data without WrittenCISOApproval."
    headers = {"X-ClauseGraph-Session": "batch_multi_sess"}
    try:
        r_batch = client.post(
            "/api/upload-file",
            headers=headers,
            files=[
                ("files", ("vendor_pack.pdf", pdf_bytes, "application/pdf")),
                ("files", ("privacy_rule.txt", txt_bytes, "text/plain")),
            ],
            data={"include_samples": "true"},
        )
        assert r_batch.status_code == 200
        body = r_batch.json()
        assert body["file_count"] == 2
        assert body["files"] == ["vendor_pack.pdf", "privacy_rule.txt"]
        assert body["clause_count"] >= 2
        assert body["stats"]["documents"] == 6
        assert len(body["uploaded_docs"]) == 2
    finally:
        client.post("/api/reset-store", headers=headers)


def test_api_prescan_file_runs_zero_llm_offline(monkeypatch) -> None:
    import io
    from PIL import Image, ImageDraw
    from clausegraph import llm_client

    monkeypatch.setenv("COVEXCODE_API_KEY", "bx-should-not-be-called")
    monkeypatch.setattr(
        llm_client,
        "_post_json",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("LLM should not run during prescan")),
    )

    img = Image.new("RGB", (900, 180), "white")
    draw = ImageDraw.Draw(img)
    draw.text((30, 60), "Contractors must not export Confidential Data without approval.", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    headers = {"X-ClauseGraph-Session": "prescan_offline_sess"}
    try:
        r_pre = client.post(
            "/api/prescan-file",
            headers=headers,
            files={"file": ("prescan.png", buf.getvalue(), "image/png")},
        )
        assert r_pre.status_code == 200
        body = r_pre.json()
        assert body["status"] == "prescanned"
        assert body["clause_count"] >= 1
        assert body["engine"] in ("rapidocr", "windows_ocr", "cache")
    finally:
        client.post("/api/reset-store", headers=headers)


def test_api_duplicate_batch_filenames_disambiguated() -> None:
    headers = {"X-ClauseGraph-Session": "dup_names_sess"}
    f1 = b"ACCESS CONTROL\nUnauthorized access is strictly prohibited across production servers."
    f2 = b"DATA PRIVACY\nVendors will not share personal customer data with unauthorized third parties."
    try:
        r = client.post(
            "/api/upload-file",
            headers=headers,
            files=[
                ("files", ("images.txt", f1, "text/plain")),
                ("files", ("images.txt", f2, "text/plain")),
            ],
            data={"include_samples": "true"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["files"] == ["images.txt", "images_2.txt"]
        assert body["stats"]["documents"] == 6
        assert all(c["effect"] == "DENY" for c in body["uploaded_doc"]["clauses"])
        assert not any(c["id"].startswith("IMAGES-") for c in body["uploaded_doc"]["clauses"])
    finally:
        client.post("/api/reset-store", headers=headers)


def test_api_agent_compare_scenarios_actor_and_condition_diff(monkeypatch) -> None:
    for var in ("COVEXCODE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    # 1. Actor vs Actor comparison (zero-key deterministic)
    r1 = client.post(
        "/api/agent-ask",
        json={"question": "Compare Contractor vs FullTimeEmployee for exporting EU PII"},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["intent"] == "compare_scenarios"
    delta1 = d1["evidence"]["delta"]
    assert delta1["left"]["actor"] != delta1["right"]["actor"]
    assert len(d1["telemetry"]) == 3
    assert "[1/3]" in d1["telemetry"][0] and "[2/3]" in d1["telemetry"][1]
    assert any(a["type"] == "switch_side" for a in d1["canvas_actions"])

    # 2. Condition What-If Diff inheriting active canvas actor/action
    r2 = client.post(
        "/api/agent-ask",
        json={
            "question": "What changes if I add WrittenCISOApproval?",
            "active_actor": "Contractor",
            "active_action": "ExportCustomerPII",
            "active_conditions": ["RegionIsEU", "ManagerApproval"],
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["intent"] == "compare_scenarios"
    delta2 = d2["evidence"]["delta"]
    assert delta2["left"]["actor"] == "Contractor"
    assert delta2["right"]["actor"] == "Contractor"
    assert "WrittenCISOApproval" in delta2["right"]["conditions"]


def test_api_agent_minimal_fix_and_cycle_actions(monkeypatch) -> None:
    for var in ("COVEXCODE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    r_den = client.post(
        "/api/agent-ask",
        json={"question": "Can a contractor export EU customer PII with manager approval?"},
    )
    assert r_den.status_code == 200
    d_den = r_den.json()
    fix_actions = [a for a in d_den["canvas_actions"] if a["type"] == "simulate_fix"]
    assert fix_actions, "Expected Simulate Minimal Fix canvas action for DENIED scenario"
    min_conds = fix_actions[0]["conditions"]
    assert set(min_conds) == {"AnonymizedDataOnly", "DPAExecuted", "WrittenCISOApproval"}

    # Confirm applying that minimal fix subset flips /api/evaluate to ALLOWED
    r_fixed = client.post(
        "/api/evaluate",
        json={
            "actor": fix_actions[0]["actor"],
            "action": fix_actions[0]["action"],
            "conditions": sorted(set(d_den["inferred_scenario"]["conditions"]) | set(min_conds)),
        },
    )
    assert r_fixed.status_code == 200
    assert r_fixed.json()["verdict"] == "ALLOWED"

    r_cyc = client.post(
        "/api/agent-ask",
        json={"question": "Are there any conflicting SLA rules or loops?"},
    )
    assert r_cyc.status_code == 200
    d_cyc = r_cyc.json()
    cyc_actions = [a for a in d_cyc["canvas_actions"] if a["type"] == "highlight_cycle"]
    assert cyc_actions and len(cyc_actions[0]["clause_ids"]) >= 2


def test_api_agent_selected_clause_and_history_followup(monkeypatch) -> None:
    for var in ("COVEXCODE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    r = client.post(
        "/api/agent-ask",
        json={
            "question": "Why does this override apply?",
            "selected_clause_id": "PRIV-9.3",
            "history": [
                {"role": "user", "text": "Can a contractor export EU customer PII?"},
                {"role": "assistant", "text": "DENIED due to PRIV-9.3."},
                {"role": "user", "text": "Tell me more"},
            ],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["intent"] == "trace_override"
    assert body["evidence"]["clause_id"] == "PRIV-9.3"
    assert len(body["telemetry"]) == 3


def test_safe_read_only_cypher_guards_and_explain_retry() -> None:
    from clausegraph.agent import _safe_read_only_cypher, _validate_and_clamp_cypher
    from clausegraph.db import DEFAULT_DB_PATH

    assert _validate_and_clamp_cypher("MATCH (n) DELETE n RETURN n") is None
    assert _validate_and_clamp_cypher("MATCH (n) SET n.x = 1 RETURN n") is None
    assert _validate_and_clamp_cypher("CALL db.indexes() RETURN *") is None
    assert _validate_and_clamp_cypher("MATCH (a:Actor), (b:Clause) RETURN a.name") is None
    assert _validate_and_clamp_cypher("MATCH (a:Actor) RETURN a.name; MATCH (b) RETURN b") is None

    clamped = _validate_and_clamp_cypher("```cypher\nMATCH (a:Actor) RETURN a.name LIMIT 500\n```")
    assert clamped is not None and "LIMIT 10" in clamped

    calls: list[str] = []

    def _mock_caller(prompt_text: str, sys_prompt: str) -> str:
        calls.append(prompt_text)
        if len(calls) == 1:
            return "MATCH (c:Clause RETURN c.id LIMIT 5"
        return "MATCH (c:Clause) RETURN c.id AS id ORDER BY c.id LIMIT 3"

    res = _safe_read_only_cypher("List 3 clauses", DEFAULT_DB_PATH, _mock_caller)
    assert res is not None
    assert len(calls) == 2
    assert len(res["rows"]) == 3


def test_covexcode_backup_key_failover(monkeypatch) -> None:
    from clausegraph import llm_client

    monkeypatch.setenv("COVEXCODE_API_KEY", "bx-live-primary-dead")
    monkeypatch.setenv("COVEXCODE_API_KEY_BACKUP", "bx-live-backup-alive")
    monkeypatch.delenv("COVEXCODE_API_KEYS", raising=False)

    seen_auth: list[str] = []

    def _fake_post_json(url: str, headers: dict, payload: dict, timeout: float) -> dict:
        auth = headers.get("Authorization", "")
        seen_auth.append(auth)
        if "bx-live-primary-dead" in auth:
            raise RuntimeError("HTTP 429 quota exceeded")
        return {
            "choices": [
                {"message": {"content": "Failover succeeded on backup key."}}
            ]
        }

    monkeypatch.setattr(llm_client, "_post_json", _fake_post_json)

    reply = llm_client.call_openai_compatible(
        prompt="Ping",
        api_key="bx-live-primary-dead",
        model="deepseek-v4-flash",
        base_url="https://llm.covexcode.com/v1",
    )

    assert reply == "Failover succeeded on backup key."
    assert seen_auth == [
        "Bearer bx-live-primary-dead",
        "Bearer bx-live-backup-alive",
    ]


def test_deepseek_falls_back_to_gemini_and_byo_header(monkeypatch) -> None:
    from clausegraph import llm_client

    monkeypatch.setenv("CLAUSEGRAPH_LLM_PROVIDER", "covexcode")
    monkeypatch.setenv("COVEXCODE_API_KEY", "bx-live-dead")
    monkeypatch.delenv("COVEXCODE_API_KEY_BACKUP", raising=False)
    monkeypatch.delenv("COVEXCODE_API_KEYS", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-test-gemini-fallback")

    def _fake_post(url: str, headers: dict, payload: dict, timeout: float) -> dict:
        if "generativelanguage.googleapis.com" in url:
            return {"candidates": [{"content": {"parts": [{"text": "Gemini fallback reply"}]}}]}
        raise RuntimeError("DeepSeek upstream error")

    monkeypatch.setattr(llm_client, "_post_json", _fake_post)
    out = llm_client.call_chat_completion("Test prompt")
    assert out == "Gemini fallback reply"

    # Per-request BYO Gemini key header inference
    toks = llm_client.set_request_llm_override("AIza-judge-byo-key")
    try:
        prov, key, _, _ = llm_client.resolve_llm_config()
        assert prov == "gemini"
        assert key == "AIza-judge-byo-key"
    finally:
        llm_client.reset_request_llm_override(toks)



