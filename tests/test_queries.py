"""Automated tests for ClauseGraph Relate `.rl` persistence, Cypher reasoning, and vector baseline."""

from __future__ import annotations

from pathlib import Path

from clausegraph.baseline_vector import vector_search_clauses
from clausegraph.db import DEFAULT_DB_PATH
from clausegraph.graph_engine import (
    compare_vector_vs_graph,
    control_blast_radius,
    evaluate_scenario,
    get_graph_overview,
    scan_conflicts_and_cycles,
)
from clausegraph.ingest import build_store, parse_freeform_document


def test_persistent_store_loads_without_ingest() -> None:
    overview = get_graph_overview(DEFAULT_DB_PATH)
    assert overview["stats"]["documents"] == 4
    assert overview["stats"]["clauses"] == 25
    assert overview["stats"]["nodes"] >= 60
    assert overview["stats"]["edges"] >= 150


def test_trap1_hidden_eu_override_chain() -> None:
    # Unmasked EU PII export by contractor with only ManagerApproval must be DENIED by PRIV-9.3 -> PRIV-9.1 -> SEC-2.4
    res = evaluate_scenario(
        actor="Contractor",
        action="ExportCustomerPII",
        conditions=["RegionIsEU", "ManagerApproval"],
    )
    assert res["verdict"] == "DENIED"
    override_pairs = {(o["from"], o["to"]) for o in res["override_chain"]}
    assert ("PRIV-9.3", "PRIV-9.1") in override_pairs
    assert ("PRIV-9.1", "SEC-2.4") in override_pairs


def test_eu_pii_export_with_all_safeguards_and_anonymization_allowed() -> None:
    res = evaluate_scenario(
        actor="Contractor",
        action="ExportCustomerPII",
        conditions=["RegionIsEU", "WrittenCISOApproval", "DPAExecuted", "AnonymizedDataOnly"],
    )
    assert res["verdict"] == "ALLOWED"
    assert any(c["id"] == "PRIV-9.3" for c in res["lifted_clauses"])


def test_non_eu_contractor_export_falls_back_to_sec_2_4() -> None:
    res = evaluate_scenario(
        actor="Contractor",
        action="ExportCustomerPII",
        conditions=["ManagerApproval"],
    )
    assert res["verdict"] == "ALLOWED"
    assert res["winning_clauses"][0]["id"] == "SEC-2.4"


def test_cross_document_conflict_detected() -> None:
    res = evaluate_scenario(
        actor="Vendor",
        action="AccessProdDB",
        conditions=["SOC2TypeIIValid"],
    )
    assert res["verdict"] == "AMBIGUOUS_CONFLICT"
    assert {c["id"] for c in res["winning_clauses"]} == {"SEC-5.7", "SLA-4.2"}


def test_circular_override_deadlock_detected() -> None:
    res = evaluate_scenario(
        actor="FullTimeEmployee",
        action="UseExternalLLM",
        conditions=["AnonymizedDataOnly", "ZeroRetentionGateway"],
    )
    assert res["verdict"] == "AMBIGUOUS_CONFLICT"
    assert len(res["cycles"]) >= 1
    assert set(res["cycles"][0]) >= {"AI-3.1", "PRIV-4.4", "SEC-7.2"}


def test_full_graph_scanner_finds_conflicts_cycles_loopholes() -> None:
    scan = scan_conflicts_and_cycles()
    assert scan["counts"]["conflicts"] >= 5
    assert scan["counts"]["cycles"] >= 1
    assert scan["counts"]["loopholes"] >= 1


def test_control_blast_radius() -> None:
    res = control_blast_radius("GDPR-Art28")
    clause_ids = {r["clause_id"] for r in res["affected_clauses"]}
    assert {"PRIV-9.1", "PRIV-9.3", "PRIV-9.5"}.issubset(clause_ids)


def test_vector_vs_graph_disagreement_on_trap1() -> None:
    cmp = compare_vector_vs_graph(
        question="Can a contractor export EU customer PII with manager approval?",
        actor="Contractor",
        action="ExportCustomerPII",
        conditions=["RegionIsEU", "ManagerApproval"],
    )
    assert cmp["vector_baseline"]["naive_verdict"] == "ALLOWED"
    assert cmp["graph_reasoning"]["verdict"] == "DENIED"
    assert cmp["agreement"] is False


def test_vector_search_returns_scored_clauses() -> None:
    res = vector_search_clauses("prohibited from holding persistent database credentials", top_k=3)
    assert len(res["top_hits"]) == 3
    assert res["top_hits"][0]["score"] > 0.4


def test_custom_markdown_ingest_roundtrip(tmp_path: Path) -> None:
    packs = tmp_path / "packs"
    packs.mkdir()
    (packs / "Custom.md").write_text(
        """# Custom Policy
- **Document ID:** `DOC-CUSTOM`
- **Domain:** Ops
- **Version:** 1.0
- **Effective Date:** 2026-05-01

## Section 1
### [CUST-1] Allow Local Builds
Developers may run local builds cleanly.
- **Effect:** ALLOW
- **Priority:** 10
- **Actors:** Developer
- **Actions:** RunBuild
- **Controls:** OPS-1
""",
        encoding="utf-8",
    )
    out_db = tmp_path / "custom.rl"
    stats = build_store(packs_dir=packs, db_path=out_db)
    assert stats["clauses"] == 1
    verdict = evaluate_scenario("Developer", "RunBuild", [], db_path=out_db)
    assert verdict["verdict"] == "ALLOWED"


def test_freeform_noise_filtering_and_structured_rules() -> None:
    noisy_doc = """National Institute of Standards and Technology
NIST CSWP 29 The NIST Cybersecurity Framework (CSF) 2.0
February 26, 2024

1. Overview ........................................................ 1
Fig. 1. CSF Core Functions and Categories

National Institute of Standards and Technology
NIST CSWP 29 The NIST Cybersecurity Framework (CSF) 2.0

National Institute of Standards and Technology
NIST CSWP 29 The NIST Cybersecurity Framework (CSF) 2.0

o GV.SC-05: Requirements to address cybersecurity risks in supply chains are established and integrated into contracts with third parties unless otherwise noted.
o GV.SC-08: Relevant suppliers and other third parties are included in incident planning and recovery activities.
o PR.AA-01: Identities and credentials for authorized users are managed by the organization.
Short line.
"""
    parsed = parse_freeform_document(noisy_doc, file_name="NIST.CSWP.29.pdf", page_num=1)
    ids = [c.id for c in parsed.clauses]
    assert ids == ["GV.SC-05", "GV.SC-08", "PR.AA-01"]
    assert all("PerformAction" not in c.actions for c in parsed.clauses)
    assert all("Employee" not in c.actors for c in parsed.clauses)
    assert parsed.clauses[0].unless == []
    assert "DPAExecuted" in parsed.clauses[0].requires
    assert parsed.clauses[2].effect == "REQUIRE"


def test_cli_audit_command(monkeypatch, capsys) -> None:
    import sys
    from clausegraph.cli import main

    monkeypatch.setattr(sys, "argv", ["clausegraph", "audit"])
    main()
    out = capsys.readouterr().out
    assert "Relate Graph 24/24 (100.0%)" in out
    assert "Vector RAG 11/24 (45.8%)" in out
    assert "Graph Scan (" in out
