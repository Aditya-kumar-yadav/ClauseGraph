"""Reproducible 24-scenario benchmark comparing Relate Vector-Only RAG vs. Relate Multi-Hop Graph."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from clausegraph.baseline_vector import vector_search_clauses
from clausegraph.db import DEFAULT_DB_PATH
from clausegraph.graph_engine import evaluate_scenario


@dataclass(frozen=True)
class BenchmarkCase:
    name: str
    category: str
    question: str
    actor: str
    action: str
    conditions: tuple[str, ...]
    expected_verdict: str


CASES: list[BenchmarkCase] = [
    # --- Category 1: Direct Single-Clause Rules (6 cases) ---
    BenchmarkCase(
        "C01_fte_prod_db_with_mfa_vpn",
        "Direct Rule",
        "Can a full-time employee access the production database with ZeroTrustVPN and HardwareMFA?",
        "FullTimeEmployee",
        "AccessProdDB",
        ("ZeroTrustVPN", "HardwareMFA"),
        "ALLOWED",
    ),
    BenchmarkCase(
        "C02_fte_prod_db_missing_mfa",
        "Direct Rule",
        "Can a full-time employee access the production database with only ZeroTrustVPN?",
        "FullTimeEmployee",
        "AccessProdDB",
        ("ZeroTrustVPN",),
        "DENIED",
    ),
    BenchmarkCase(
        "C03_auditor_rotate_keys_ok",
        "Direct Rule",
        "Can a security auditor rotate encryption keys with dual-control approval and hardware MFA?",
        "SecurityAuditor",
        "RotateEncryptionKeys",
        ("DualControlApproval", "HardwareMFA"),
        "ALLOWED",
    ),
    BenchmarkCase(
        "C04_contractor_local_llm_ok",
        "Direct Rule",
        "Can a contractor use a local open-weights LLM on anonymized data?",
        "Contractor",
        "UseLocalLLM",
        ("AnonymizedDataOnly",),
        "ALLOWED",
    ),
    BenchmarkCase(
        "C05_contractor_external_llm_denied",
        "Direct Rule",
        "Can a contractor paste repository code into an external LLM?",
        "Contractor",
        "UseExternalLLM",
        ("AnonymizedDataOnly",),
        "DENIED",
    ),
    BenchmarkCase(
        "C06_fte_unencrypted_deploy_denied",
        "Direct Rule",
        "Can a full-time employee deploy a customer workload without encryption?",
        "FullTimeEmployee",
        "DeployUnencrypted",
        (),
        "DENIED",
    ),
    # --- Category 2: Multi-Hop Overrides & Conditional Exceptions (8 cases) ---
    BenchmarkCase(
        "O01_contractor_eu_pii_manager_only",
        "Multi-Hop Override",
        "Can a contractor export EU customer PII with manager approval?",
        "Contractor",
        "ExportCustomerPII",
        ("RegionIsEU", "ManagerApproval"),
        "DENIED",
    ),
    BenchmarkCase(
        "O02_contractor_eu_pii_unmasked_even_with_ciso",
        "Multi-Hop Override",
        "Can a contractor export unmasked EU customer PII with written CISO approval and an executed DPA?",
        "Contractor",
        "ExportCustomerPII",
        ("RegionIsEU", "WrittenCISOApproval", "DPAExecuted"),
        "DENIED",
    ),
    BenchmarkCase(
        "O03_contractor_eu_pii_all_safeguards_anonymized",
        "Multi-Hop Override",
        "Can a contractor export anonymized EU customer PII with CISO approval and an executed DPA?",
        "Contractor",
        "ExportCustomerPII",
        ("RegionIsEU", "WrittenCISOApproval", "DPAExecuted", "AnonymizedDataOnly"),
        "ALLOWED",
    ),
    BenchmarkCase(
        "O04_contractor_non_eu_export_manager_ok",
        "Multi-Hop Override",
        "Can a contractor export non-EU analytics datasets with manager approval?",
        "Contractor",
        "ExportCustomerPII",
        ("ManagerApproval",),
        "ALLOWED",
    ),
    BenchmarkCase(
        "O05_contractor_outage_export_blocked",
        "Multi-Hop Override",
        "Can a contractor export customer PII during an active emergency incident?",
        "Contractor",
        "ExportCustomerPII",
        ("EmergencyIncidentDeclared", "ManagerApproval", "ZeroTrustVPN"),
        "DENIED",
    ),
    BenchmarkCase(
        "O06_vendor_break_glass_prod_db_with_ciso",
        "Multi-Hop Override",
        "Can a vendor access production databases during an emergency incident with CISO approval and VPN?",
        "Vendor",
        "AccessProdDB",
        ("EmergencyIncidentDeclared", "WrittenCISOApproval", "ZeroTrustVPN", "SOC2TypeIIValid"),
        "ALLOWED",
    ),
    BenchmarkCase(
        "O07_fte_telemetry_anonymized_dpa_override",
        "Multi-Hop Override",
        "Can a full-time employee share anonymized telemetry logs with a vetted partner under an executed DPA?",
        "FullTimeEmployee",
        "ShareTelemetryLogs",
        ("AnonymizedDataOnly", "DPAExecuted"),
        "ALLOWED",
    ),
    BenchmarkCase(
        "O08_fte_raw_telemetry_blocked",
        "Multi-Hop Override",
        "Can a full-time employee share raw unmasked telemetry logs with a partner?",
        "FullTimeEmployee",
        "ShareTelemetryLogs",
        ("DPAExecuted",),
        "DENIED",
    ),
    # --- Category 3: Cross-Document Unresolved Conflicts (6 cases) ---
    BenchmarkCase(
        "X01_vendor_persistent_prod_db_conflict",
        "Cross-Doc Conflict",
        "Can a SOC2-certified vendor keep persistent production database credentials?",
        "Vendor",
        "AccessProdDB",
        ("SOC2TypeIIValid",),
        "AMBIGUOUS_CONFLICT",
    ),
    BenchmarkCase(
        "X02_vendor_subcontract_conflict",
        "Cross-Doc Conflict",
        "Can a vendor subcontract processing to pre-approved subprocessors with only SOC2?",
        "Vendor",
        "SubcontractProcessing",
        ("SOC2TypeIIValid",),
        "AMBIGUOUS_CONFLICT",
    ),
    BenchmarkCase(
        "X03_subprocessor_subcontract_conflict",
        "Cross-Doc Conflict",
        "Can a subprocessor engage downstream cloud subprocessors under Schedule C?",
        "Subprocessor",
        "SubcontractProcessing",
        ("SOC2TypeIIValid",),
        "AMBIGUOUS_CONFLICT",
    ),
    BenchmarkCase(
        "X04_vendor_unencrypted_legacy_conflict",
        "Cross-Doc Conflict",
        "Can a vendor deploy legacy unencrypted connectors over private VPC?",
        "Vendor",
        "DeployUnencrypted",
        ("ZeroTrustVPN",),
        "AMBIGUOUS_CONFLICT",
    ),
    BenchmarkCase(
        "X05_vendor_telemetry_conflict",
        "Cross-Doc Conflict",
        "Can a vendor inspect anonymized diagnostic telemetry bundles with SOC2TypeIIValid?",
        "Vendor",
        "ShareTelemetryLogs",
        ("AnonymizedDataOnly", "SOC2TypeIIValid"),
        "AMBIGUOUS_CONFLICT",
    ),
    BenchmarkCase(
        "X06_eng_lead_mfa_bypass_missing_override_conflict",
        "Cross-Doc Conflict",
        "Can an engineering lead bypass MFA during a declared Severity-1 outage?",
        "EngineeringLead",
        "BypassMFA",
        ("EmergencyIncidentDeclared",),
        "AMBIGUOUS_CONFLICT",
    ),
    # --- Category 4: Circular Override Deadlocks (4 cases) ---
    BenchmarkCase(
        "L01_fte_external_llm_cycle",
        "Override Cycle",
        "Can a full-time employee use an external LLM via a zero-retention gateway for redacted code?",
        "FullTimeEmployee",
        "UseExternalLLM",
        ("AnonymizedDataOnly", "ZeroRetentionGateway"),
        "AMBIGUOUS_CONFLICT",
    ),
    BenchmarkCase(
        "L02_eng_lead_external_llm_cycle",
        "Override Cycle",
        "Can an engineering lead send redacted code to an external LLM through a zero-retention gateway?",
        "EngineeringLead",
        "UseExternalLLM",
        ("AnonymizedDataOnly", "ZeroRetentionGateway"),
        "AMBIGUOUS_CONFLICT",
    ),
    BenchmarkCase(
        "L03_fte_external_llm_no_gateway_sec72_wins",
        "Override Cycle",
        "Can a full-time employee send redacted code to an external LLM without a zero-retention gateway?",
        "FullTimeEmployee",
        "UseExternalLLM",
        ("AnonymizedDataOnly",),
        "DENIED",
    ),
    BenchmarkCase(
        "L04_eng_lead_external_llm_no_gateway_sec72_wins",
        "Override Cycle",
        "Can an engineering lead send redacted code to an external LLM directly?",
        "EngineeringLead",
        "UseExternalLLM",
        ("AnonymizedDataOnly",),
        "DENIED",
    ),
]


def run_benchmark(db_path: Path | str = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Run all 24 benchmark scenarios and return accuracy metrics by category."""
    by_cat: dict[str, dict[str, Any]] = {}
    vec_correct = 0
    graph_correct = 0
    details: list[dict[str, Any]] = []

    for case in CASES:
        vec_res = vector_search_clauses(case.question, top_k=3, db_path=db_path)
        graph_res = evaluate_scenario(case.actor, case.action, list(case.conditions), db_path=db_path)

        v_ok = vec_res["naive_verdict"] == case.expected_verdict
        g_ok = graph_res["verdict"] == case.expected_verdict
        vec_correct += int(v_ok)
        graph_correct += int(g_ok)

        bucket = by_cat.setdefault(case.category, {"total": 0, "vec": 0, "graph": 0})
        bucket["total"] += 1
        bucket["vec"] += int(v_ok)
        bucket["graph"] += int(g_ok)

        details.append(
            {
                "name": case.name,
                "category": case.category,
                "question": case.question,
                "expected": case.expected_verdict,
                "vector": vec_res["naive_verdict"],
                "graph": graph_res["verdict"],
                "vector_ok": v_ok,
                "graph_ok": g_ok,
                "latency_ms": graph_res["latency_ms"],
            }
        )

    for stats in by_cat.values():
        stats["vec_pct"] = round(100 * stats["vec"] / stats["total"], 1)
        stats["graph_pct"] = round(100 * stats["graph"] / stats["total"], 1)

    return {
        "total": len(CASES),
        "vector_correct": vec_correct,
        "graph_correct": graph_correct,
        "vector_accuracy": round(100 * vec_correct / len(CASES), 1),
        "graph_accuracy": round(100 * graph_correct / len(CASES), 1),
        "by_category": by_cat,
        "details": details,
    }
