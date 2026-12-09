"""Strictly grounded Graph-RAG policy & contract compliance verifier backed by Relate."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from clausegraph.baseline_vector import vector_search_clauses
from clausegraph.db import DEFAULT_DB_PATH, fetch_rows, open_readonly_db
from clausegraph.graph_engine import (
    control_blast_radius,
    evaluate_scenario,
    get_graph_overview,
    scan_conflicts_and_cycles,
)
from clausegraph.llm_client import call_chat_completion, extract_json_block, resolve_llm_config

SYSTEM_PROMPT = """You are ClauseGraph Reviewer, a deterministic policy and contract compliance auditor.
STRICT RULES:
1. SCOPE LOCK: You ONLY answer questions about the loaded policy/contract graph (`policies.rl`), clauses, actors, actions, overrides, conflicts, loops, or compliance controls.
2. OFF-TOPIC REFUSAL: If the user asks general knowledge, math (e.g., "2+2"), coding, trivia, or anything unrelated to the uploaded policy documents, reply ONLY with:
   "Out of scope: I only audit uploaded policy and contract rules in ClauseGraph. Ask about an actor, action, clause override, conflict, or compliance control."
3. ZERO HALLUCINATION: Answer strictly from the provided GRAPH_EVIDENCE JSON. If a rule or condition is missing from GRAPH_EVIDENCE, state "Not specified in loaded policies."
4. MANDATORY CITATIONS: Cite exact clause codes and file lines (e.g., [PRIV-9.3 | Privacy_Addendum.md:L18-L29]) for every claim.
5. RESPONSE VARIETY BY INTENT:
   - Verdict check -> Verdict + Winning Override Chain + Required Conditions + Missing Gaps.
   - Override trace -> Clause Lineage + Why higher-priority clause superseded base rule + Exceptions.
   - Conflict / Loop audit -> Conflicting Clauses + Document Sources + Cycle Loops + Remediation Hint.
   - Blast radius -> Affected Documents + Clauses + Actors impacted by the control change."""

OUT_OF_SCOPE_ANSWER = (
    "Out of scope: I only audit uploaded policy and contract rules in ClauseGraph. "
    "Ask about an actor, action, clause override, conflict, loop, or compliance control."
)

POLICY_KEYWORDS = {
    "allow", "allowed", "deny", "denied", "ban", "prohibit", "prohibited", "permit", "permitted",
    "override", "overrides", "overridden", "supersede", "superseded", "conflict", "conflicting",
    "contradict", "contradiction", "clash", "clashes", "loop", "loops", "cycle", "cycles", "deadlock",
    "clause", "clauses", "policy", "policies", "contract", "contracts", "sla", "addendum",
    "pii", "gdpr", "soc2", "control", "controls", "actor", "actors", "contractor", "contractors",
    "vendor", "vendors", "employee", "employees", "engineer", "subprocessor", "subprocessors",
    "auditor", "organization", "approval", "approved", "export", "database", "db", "prod",
    "audit", "rule", "rules", "exception", "exempt", "exemption", "loophole", "blast", "radius",
    "nist", "csf", "cyber", "cybersecurity", "security", "risk", "mfa", "vpn", "ciso", "dpa",
    "encrypt", "encrypted", "unencrypted", "llm", "safeguard", "safeguards", "requirement",
    "requirements", "subcontract", "telemetry", "incident", "compliance",
}

_GENERIC_POLICY_WORDS = POLICY_KEYWORDS | {
    "what", "where", "when", "which", "who", "whom", "whose", "why", "how", "does", "did", "can",
    "could", "would", "should", "may", "might", "must", "shall", "are", "was", "were", "have",
    "has", "had", "this", "that", "these", "those", "there", "their", "about", "from", "with",
    "without", "under", "into", "over", "any", "all", "for", "and", "the", "loaded", "store",
    "file", "files", "doc", "docs", "document", "documents", "pdf", "pdfs", "text", "explain",
    "summarize", "summary", "check", "tell", "show", "list", "find", "fix", "solve", "resolve",
    "break", "breaks", "affected", "missing", "happen", "happens", "change", "changes", "expired",
    "valid", "using", "keep", "run", "access", "send", "paste", "need", "needs", "require",
    "requires", "required", "work", "works", "mean", "means", "say", "says",
}

_ACTOR_ALIASES = {
    "Contractor": ["contractor", "freelancer", "external dev", "external"],
    "FullTimeEmployee": ["full-time", "full time", "employee", "staff", "fte", "engineer"],
    "Vendor": ["vendor", "supplier", "third-party", "third party", "service provider"],
    "Subprocessor": ["subprocessor", "sub-processor"],
    "EngineeringLead": ["engineering lead", "eng lead", "on-call", "oncall"],
    "SecurityAuditor": ["auditor", "security auditor"],
    "Organization": ["organization", "organizational", "enterprise", "company", "nist"],
    "Customer": ["customer", "client"],
}

_ACTION_ALIASES = {
    "ExportCustomerPII": ["export", "pii", "customer data", "eu data", "personal data", "privacy"],
    "AccessProdDB": ["prod db", "production db", "production database", "database credentials", "access prod", "credentials", "identity"],
    "DeployUnencrypted": ["unencrypted", "without encryption", "no tls", "encrypt"],
    "SubcontractProcessing": ["subcontract", "schedule c", "subprocessor", "supply chain", "third-party risk"],
    "ShareTelemetryLogs": ["telemetry", "diagnostic", "share log"],
    "UseExternalLLM": ["external llm", "chatgpt", "claude", "llm", "ai code", "generative ai"],
    "UseLocalLLM": ["local llm", "open-weights", "local model"],
    "BypassMFA": ["bypass mfa", "disable mfa", "without mfa"],
    "RotateEncryptionKeys": ["rotate", "encryption key"],
    "RespondToIncidents": ["incident planning", "incident response", "recovery"],
    "ManageCyberRisk": ["cybersecurity risk", "risk management", "nist", "csf"],
}

_COND_ALIASES = {
    "RegionIsEU": ["eu ", " eu", "europe", "gdpr", "eea"],
    "ManagerApproval": ["manager approval", "manager approves", "manager"],
    "WrittenCISOApproval": ["ciso"],
    "DPAExecuted": ["dpa", "data processing agreement"],
    "AnonymizedDataOnly": ["anonymized", "redacted", "masked"],
    "SOC2TypeIIValid": ["soc2", "soc 2"],
    "EmergencyIncidentDeclared": ["emergency", "outage", "sev-1", "severity-1", "incident"],
    "ZeroTrustVPN": ["vpn", "zero-trust", "zero trust"],
    "HardwareMFA": ["hardware mfa"],
    "DualControlApproval": ["dual-control", "dual control"],
    "ZeroRetentionGateway": ["zero-retention", "zero retention", "gateway"],
}


def _collect_known_entities(overview: dict[str, Any]) -> set[str]:
    facets = overview.get("facets", {})
    entities: set[str] = set()
    for key in ("actors", "actions", "conditions", "controls"):
        for val in facets.get(key, []):
            if val:
                entities.add(str(val))
    for n in overview.get("nodes", []):
        ntype = n.get("type")
        if ntype in ("Clause", "Control"):
            entities.add(str(n.get("id") or ""))
        elif ntype == "Document":
            for fld in (n.get("file_name"), n.get("label"), n.get("id")):
                if fld:
                    entities.add(str(fld))
    entities.discard("")
    return entities


def is_in_scope(
    question: str,
    overview: dict[str, Any],
    *,
    active_followup: bool = False,
) -> bool:
    """Layer-1 topical guardrail: reject off-topic prompts (2+2, jokes, chat) with zero tokens."""
    if active_followup:
        return True
    q_clean = question.strip()
    if len(q_clean) < 3:
        return False
    tokens = set(re.findall(r"[a-zA-Z0-9_-]+", q_clean.lower()))
    if tokens & POLICY_KEYWORDS:
        return True
    q_lower = q_clean.lower()
    known_entities = _collect_known_entities(overview)
    return any(ent.lower() in q_lower for ent in known_entities if len(ent) > 2)


def _match_specific_clause_id(question: str, clauses_by_id: dict[str, Any]) -> str | None:
    q_low = question.lower()
    for cid in sorted(clauses_by_id.keys(), key=len, reverse=True):
        if cid.lower() in q_low:
            return cid
    return None


def _match_specific_control_code(question: str, facets: dict[str, list[str]]) -> str | None:
    q_low = question.lower()
    for ctrl in sorted(facets.get("controls", []), key=len, reverse=True):
        if ctrl.lower() in q_low or ctrl.lower().replace("-", " ") in q_low:
            return ctrl
    return None


def _has_domain_or_lexical_match(
    question: str,
    overview: dict[str, Any],
    *,
    intent: str,
    active_followup: bool,
) -> bool:
    """Prevent guessing on out-of-corpus policy topics like PTO vacation on a security PDF."""
    if active_followup or intent in ("scan_conflicts", "blast_radius", "trace_override"):
        return True

    q_low = question.lower()
    facets = overview.get("facets", {})
    if any(
        a.lower() in q_low or any(k in q_low for k in _ACTOR_ALIASES.get(a, []))
        for a in facets.get("actors", [])
    ):
        return True
    if any(
        act.lower() in q_low or any(k in q_low for k in _ACTION_ALIASES.get(act, []))
        for act in facets.get("actions", [])
    ):
        return True
    if any(
        c.lower() in q_low or any(k in q_low for k in _COND_ALIASES.get(c, []))
        for c in facets.get("conditions", [])
    ):
        return True
    if any(re.search(rf"\b{re.escape(ent.lower())}\b", q_low) for ent in _collect_known_entities(overview) if len(ent) > 2):
        return True

    content_tokens = [
        tok for tok in re.findall(r"[a-zA-Z0-9]{3,}", q_low)
        if tok not in _GENERIC_POLICY_WORDS
    ]
    if not content_tokens:
        return True

    clauses = [n for n in overview.get("nodes", []) if n.get("type") == "Clause"]
    corpus_tokens = set(
        re.findall(r"[a-zA-Z0-9]{3,}", " ".join(f"{c.get('title', '')} {c.get('text', '')}".lower() for c in clauses))
    )
    return any(tok in corpus_tokens or tok.rstrip("s") in corpus_tokens for tok in content_tokens)


def _infer_scenario_without_key(
    question: str,
    facets: dict[str, list[str]],
    overview: dict[str, Any] | None = None,
    vector_hits: dict[str, Any] | None = None,
) -> tuple[str, str, list[str]]:
    """Deterministic keyword + vector-assisted mapper to exact Relate (actor, action, conditions)."""
    q = question.lower()
    matched_actor = next(
        (a for a in facets["actors"] if a.lower() in q or any(k in q for k in _ACTOR_ALIASES.get(a, []))),
        None,
    )
    matched_action = next(
        (act for act in facets["actions"] if act.lower() in q or any(k in q for k in _ACTION_ALIASES.get(act, []))),
        None,
    )

    if (matched_actor is None or matched_action is None) and overview and vector_hits:
        edges = overview.get("edges", [])
        for hit in vector_hits.get("top_hits", []):
            cid = hit.get("id")
            if not cid:
                continue
            hit_actors = [e["target"] for e in edges if e.get("source") == cid and e.get("type") == "APPLIES_TO"]
            hit_actions = [e["target"] for e in edges if e.get("source") == cid and e.get("type") == "GOVERNS"]
            if matched_actor is None and hit_actors:
                matched_actor = hit_actors[0]
            if matched_action is None and hit_actions:
                matched_action = hit_actions[0]
            if matched_actor and matched_action:
                break

    matched_actor = matched_actor or facets["actors"][0]
    matched_action = matched_action or facets["actions"][0]

    negations = ("expired", "missing", "without", "no ", "not ", "unmasked")
    matched_conds: list[str] = []
    for cond in facets["conditions"]:
        if cond.lower() in q:
            matched_conds.append(cond)
            continue
        for kw in _COND_ALIASES.get(cond, []):
            idx = q.find(kw)
            if idx != -1:
                window = q[max(0, idx - 18) : idx + len(kw) + 18]
                if not any(neg in window for neg in negations):
                    matched_conds.append(cond)
                    break

    return matched_actor, matched_action, matched_conds


def _build_resolution_steps(graph_res: dict[str, Any]) -> list[str]:
    """Generate actionable remediation next steps from the Relate graph verdict."""
    verdict = graph_res.get("verdict")
    missing = graph_res.get("missing_conditions", []) or []
    cycles = graph_res.get("cycles", []) or []
    steps: list[str] = []

    if verdict == "ALLOWED":
        winners = [c["id"] for c in graph_res.get("winning_clauses", [])]
        steps.append(f"All required safeguards satisfied ({', '.join(winners) or 'active rule'}).")
    elif verdict == "DENIED":
        if missing:
            steps.append(f"Satisfy missing condition(s): {', '.join(missing)}.")
        else:
            steps.append("Explicit prohibition applies; obtain a formal CISO override addendum.")
        if graph_res.get("override_chain"):
            top_ov = graph_res["override_chain"][0]
            steps.append(f"Override precedence: {top_ov['from']} supersedes {top_ov['to']}.")
    elif verdict == "AMBIGUOUS_CONFLICT":
        if cycles:
            steps.append(f"Break circular override cycle ({' -> '.join(cycles[0])}) before automating.")
        else:
            steps.append("Add an explicit OVERRIDES edge in policy Markdown to resolve conflicting clauses.")
    else:
        steps.append("Specify an actor and action or query a loaded clause ID / control.")
    return steps


def _build_proof_rules(graph_res: dict[str, Any]) -> list[dict[str, Any]]:
    """Build structured clause proof cards (ID, source:line, role, verbatim quote)."""
    winning_ids = {c["id"] for c in graph_res.get("winning_clauses", [])}
    overrides = graph_res.get("override_chain") or []
    overridden_by_map: dict[str, list[str]] = {}
    for ov in overrides:
        overridden_by_map.setdefault(ov["to"], []).append(ov["from"])

    ordered = list(graph_res.get("winning_clauses", [])) + list(graph_res.get("active_clauses", []))
    seen: set[str] = set()
    proofs: list[dict[str, Any]] = []
    for c in ordered:
        cid = c.get("id")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        if cid in overridden_by_map:
            role = f"Superseded by {', '.join(overridden_by_map[cid])}"
        elif cid in winning_ids:
            role = "Governing Rule"
        elif c.get("missing_conds"):
            role = f"Requires {', '.join(c['missing_conds'])}"
        else:
            role = "Evaluated Rule"
        file_name = c.get("file_name") or ""
        line_ref = c.get("line_ref") or ""
        proofs.append(
            {
                "id": cid,
                "title": c.get("title") or cid,
                "effect": c.get("effect") or "REQUIRE",
                "source": f"{file_name}:{line_ref}" if line_ref else file_name,
                "section": c.get("section") or "",
                "quote": c.get("text") or "",
                "role": role,
            }
        )
        if len(proofs) >= 4:
            break
    return proofs


def _clause_to_proof_card(clause_node: dict[str, Any], role: str) -> dict[str, Any]:
    file_name = clause_node.get("file_name") or ""
    line_ref = clause_node.get("line_ref") or ""
    return {
        "id": clause_node["id"],
        "title": clause_node.get("title") or clause_node["id"],
        "effect": clause_node.get("effect") or "REQUIRE",
        "source": f"{file_name}:{line_ref}" if line_ref else file_name,
        "section": clause_node.get("section") or "",
        "quote": clause_node.get("text") or "",
        "role": role,
    }


def _trace_clause_lineage(
    clause_id: str,
    clauses_by_id: dict[str, Any],
    db_path: Path | str,
) -> dict[str, Any]:
    """Traverse incoming/outgoing [:OVERRIDES*1..4] and edge context for a target clause."""
    cypher = """
    MATCH (target:Clause {id: $cid})
    OPTIONAL MATCH (winner:Clause)-[ov_in:OVERRIDES]->(target)
    OPTIONAL MATCH (target)-[ov_out:OVERRIDES]->(superseded:Clause)
    OPTIONAL MATCH (target)-[:APPLIES_TO]->(a:Actor)
    OPTIONAL MATCH (target)-[:GOVERNS]->(act:Action)
    OPTIONAL MATCH (target)-[:REQUIRES]->(req:Condition)
    OPTIONAL MATCH (target)-[:UNLESS]->(unl:Condition)
    RETURN target.id AS id,
           target.effect AS effect,
           target.file_name AS file_name,
           target.line_ref AS line_ref,
           target.text AS text,
           collect(DISTINCT winner.id) AS overridden_by,
           collect(DISTINCT ov_in.reason) AS override_reasons,
           collect(DISTINCT superseded.id) AS supersedes,
           collect(DISTINCT a.name) AS actors,
           collect(DISTINCT act.name) AS actions,
           collect(DISTINCT req.name) AS requires,
           collect(DISTINCT unl.name) AS unless_conds
    """
    with open_readonly_db(db_path) as db:
        rows = fetch_rows(db.execute(cypher, {"cid": clause_id}))

    row = rows[0] if rows else {"id": clause_id}
    overridden_by = [x for x in (row.get("overridden_by") or []) if x]
    supersedes = [x for x in (row.get("supersedes") or []) if x]
    actors = [x for x in (row.get("actors") or []) if x]
    actions = [x for x in (row.get("actions") or []) if x]
    requires = [x for x in (row.get("requires") or []) if x]
    unless_conds = [x for x in (row.get("unless_conds") or []) if x]

    proof_rules: list[dict[str, Any]] = []
    for wid in overridden_by:
        if wid in clauses_by_id:
            proof_rules.append(_clause_to_proof_card(clauses_by_id[wid], f"Overrides {clause_id}"))
    if clause_id in clauses_by_id:
        role = f"Overridden by {', '.join(overridden_by)}" if overridden_by else "Target Clause"
        proof_rules.append(_clause_to_proof_card(clauses_by_id[clause_id], role))
    for sid in supersedes:
        if sid in clauses_by_id and len(proof_rules) < 4:
            proof_rules.append(_clause_to_proof_card(clauses_by_id[sid], f"Superseded by {clause_id}"))

    # If the clause ties cleanly to an (actor, action), also run evaluate_scenario so the graph canvas updates.
    graph_res = (
        evaluate_scenario(actors[0], actions[0], [], db_path=db_path)
        if actors and actions
        else None
    )

    src = f"{row.get('file_name', '')}:{row.get('line_ref', '')}"
    if overridden_by:
        summary = (
            f"[{clause_id} | {src}] ({row.get('effect')}) is overridden by "
            f"{', '.join(overridden_by)} for ({', '.join(actors) or 'All'}, {', '.join(actions) or 'Action'})."
        )
    elif supersedes:
        summary = (
            f"[{clause_id} | {src}] ({row.get('effect')}) supersedes {', '.join(supersedes)} "
            f"when evaluating ({', '.join(actors) or 'Actor'}, {', '.join(actions) or 'Action'})."
        )
    else:
        summary = f"[{clause_id} | {src}] ({row.get('effect')}): {row.get('text', '')}"

    steps: list[str] = []
    if overridden_by:
        steps.append(f"Higher-precedence override: {', '.join(overridden_by)} ──▶ {clause_id}.")
    if requires:
        steps.append(f"Requires condition(s): {', '.join(requires)}.")
    if unless_conds:
        steps.append(f"Exception trigger (UNLESS): {', '.join(unless_conds)}.")

    return {
        "intent": "trace_override",
        "evidence": {
            "clause_id": clause_id,
            "source": src,
            "effect": row.get("effect"),
            "overridden_by": overridden_by,
            "supersedes": supersedes,
            "actors": actors,
            "actions": actions,
            "requires": requires,
            "unless": unless_conds,
            "clauses": proof_rules,
        },
        "answer": summary,
        "resolution_steps": steps,
        "proof_rules": proof_rules,
        "cypher": cypher.strip(),
        "cited_clauses": [p["id"] for p in proof_rules],
        "quotes": [p["quote"] for p in proof_rules if p.get("quote")],
        "graph_result": graph_res,
        "inferred_scenario": {"actor": actors[0], "action": actions[0], "conditions": []} if actors and actions else None,
    }


def _synthesize_grounded_answer(
    question: str,
    graph_res: dict[str, Any],
    vector_hits: dict[str, Any] | None = None,
) -> str:
    """Produce a clear citation-backed summary strictly grounded in Relate Cypher evidence."""
    parts: list[str] = [graph_res.get("summary", "")]

    overrides = graph_res.get("override_chain") or []
    if overrides:
        chain_txt = " → ".join([overrides[0]["from"]] + [ov["to"] for ov in overrides])
        parts.append(f"Override chain: {chain_txt}.")

    missing = graph_res.get("missing_conditions") or []
    if missing:
        parts.append(f"Missing safeguards: {', '.join(missing)}.")

    winners = graph_res.get("winning_clauses") or []
    if winners:
        w = winners[0]
        parts.append(f"Proof: [{w['id']} | {w.get('file_name')}:{w.get('line_ref')}].")

    return " ".join(p for p in parts if p).strip()


def _route_intent_deterministically(
    question: str,
    overview: dict[str, Any],
    clauses_by_id: dict[str, Any],
    vector_hits: dict[str, Any],
    *,
    active_actor: str | None,
    active_action: str | None,
    active_conditions: list[str] | None,
    active_followup: bool,
) -> tuple[str, dict[str, Any]]:
    facets = overview["facets"]
    q_low = question.lower()

    ctrl = _match_specific_control_code(question, facets)
    if ctrl or any(w in q_low for w in ("blast", "radius", "impact", "breaks", "affected")):
        target_ctrl = ctrl or (facets.get("controls") or ["GDPR-Art28"])[0]
        return "blast_radius", {"control_code": target_ctrl}

    if not active_followup and any(
        w in q_low for w in ("conflict", "contradict", "clash", "loop", "cycle", "deadlock", "loophole", "scan")
    ):
        return "scan_conflicts", {}

    cid = _match_specific_clause_id(question, clauses_by_id)
    if cid and any(w in q_low for w in ("why", "override", "overridden", "supersede", "explain", "trace", "what does")):
        return "trace_override", {"clause_id": cid}

    if active_followup and active_actor and active_action:
        return "evaluate_rule", {
            "actor": active_actor,
            "action": active_action,
            "conditions": list(active_conditions or []),
        }

    actor, action, conds = _infer_scenario_without_key(
        question, facets, overview=overview, vector_hits=vector_hits
    )
    return "evaluate_rule", {"actor": actor, "action": action, "conditions": conds}


def _execute_intent_plan(
    question: str,
    intent: str,
    params: dict[str, Any],
    overview: dict[str, Any],
    clauses_by_id: dict[str, Any],
    vector_hits: dict[str, Any],
    db_path: Path | str,
) -> dict[str, Any]:
    facets = overview["facets"]

    if intent == "scan_conflicts":
        scan = scan_conflicts_and_cycles(db_path=db_path)
        proof_rules: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for cf in scan.get("conflicts", [])[:2]:
            for key in ("clause_a", "clause_b"):
                cid = cf.get(key)
                if cid and cid not in seen_ids and cid in clauses_by_id:
                    seen_ids.add(cid)
                    proof_rules.append(_clause_to_proof_card(clauses_by_id[cid], f"Conflicts in ({cf['actor']}, {cf['action']})"))
        for cyc in scan.get("cycles", [])[:1]:
            for cid in cyc.get("cycle_ids", [])[:3]:
                if cid not in seen_ids and cid in clauses_by_id:
                    seen_ids.add(cid)
                    proof_rules.append(_clause_to_proof_card(clauses_by_id[cid], "Override Deadlock Cycle"))

        cnt = scan["counts"]
        top_cf = f" Top clash: {scan['conflicts'][0]['clause_a']} vs {scan['conflicts'][0]['clause_b']}." if scan["conflicts"] else ""
        top_cyc = f" Cycle: {' -> '.join(scan['cycles'][0]['cycle_ids'])}." if scan["cycles"] else ""
        steps = [
            f"Detected {cnt['conflicts']} cross-document conflict(s), {cnt['cycles']} override loop(s), and {cnt['loopholes']} exemption loophole(s).",
            "Add explicit OVERRIDES edges or break circular override loops in source Markdown.",
        ]
        return {
            "intent": "scan_conflicts",
            "evidence": {"counts": cnt, "conflicts": scan["conflicts"][:4], "cycles": scan["cycles"][:3], "loopholes": scan["loopholes"][:2]},
            "answer": f"Audit found {cnt['conflicts']} unresolved conflicts, {cnt['cycles']} circular override loops, and {cnt['loopholes']} exemption loopholes.{top_cf}{top_cyc}",
            "resolution_steps": steps,
            "proof_rules": proof_rules[:4],
            "cypher": scan["cypher"]["conflicts"],
            "cited_clauses": [p["id"] for p in proof_rules[:4]],
            "quotes": [p["quote"] for p in proof_rules[:4] if p.get("quote")],
            "graph_result": None,
            "inferred_scenario": None,
            "latency_ms": scan["latency_ms"],
        }

    if intent == "blast_radius":
        ctrl = params.get("control_code") or (facets.get("controls") or ["GDPR-Art28"])[0]
        if ctrl not in facets.get("controls", []):
            ctrl = (facets.get("controls") or [ctrl])[0]
        blast = control_blast_radius(ctrl, db_path=db_path)
        rows = blast.get("affected_clauses", [])
        proof_rules = [
            _clause_to_proof_card(clauses_by_id[r["clause_id"]], f"Satisfies {ctrl}")
            for r in rows[:4]
            if r.get("clause_id") in clauses_by_id
        ]
        docs_hit = sorted({r.get("file_name") or r.get("doc_title") for r in rows if r.get("file_name") or r.get("doc_title")})
        actors_hit = sorted({a for r in rows for a in (r.get("actors") or []) if a})
        return {
            "intent": "blast_radius",
            "evidence": {"control": ctrl, "affected_clauses": rows},
            "answer": (
                f"Changing {ctrl} impacts {len(rows)} clause(s) across {len(docs_hit)} document(s) "
                f"({', '.join(docs_hit) or 'none'}), governing actor(s): {', '.join(actors_hit) or 'none'}."
            ),
            "resolution_steps": [
                f"Review affected clause(s): {', '.join(r['clause_id'] for r in rows[:6]) or 'none'}."
            ],
            "proof_rules": proof_rules,
            "cypher": blast["cypher"],
            "cited_clauses": [p["id"] for p in proof_rules],
            "quotes": [p["quote"] for p in proof_rules if p.get("quote")],
            "graph_result": None,
            "inferred_scenario": None,
            "latency_ms": blast["latency_ms"],
        }

    if intent == "trace_override":
        cid = params.get("clause_id") or _match_specific_clause_id(question, clauses_by_id)
        if cid and cid in clauses_by_id:
            return _trace_clause_lineage(cid, clauses_by_id, db_path)

    actor = params.get("actor") if params.get("actor") in facets["actors"] else facets["actors"][0]
    action = params.get("action") if params.get("action") in facets["actions"] else facets["actions"][0]
    conditions = [c for c in (params.get("conditions") or []) if c in facets["conditions"]]
    graph_res = evaluate_scenario(actor, action, conditions, db_path=db_path)
    proof_rules = _build_proof_rules(graph_res)
    return {
        "intent": "evaluate_rule",
        "evidence": {
            "verdict": graph_res["verdict"],
            "summary": graph_res["summary"],
            "override_chain": graph_res["override_chain"],
            "missing_conditions": graph_res["missing_conditions"],
            "blind_spots": graph_res["blind_spots"],
            "clauses": proof_rules,
        },
        "answer": _synthesize_grounded_answer(question, graph_res, vector_hits),
        "resolution_steps": _build_resolution_steps(graph_res),
        "proof_rules": proof_rules,
        "cypher": graph_res.get("cypher"),
        "cited_clauses": [c["id"] for c in graph_res["winning_clauses"]],
        "quotes": [c["text"] for c in graph_res["winning_clauses"]],
        "graph_result": graph_res,
        "inferred_scenario": {"actor": actor, "action": action, "conditions": conditions},
        "latency_ms": graph_res.get("latency_ms", 0),
    }


def ask_policy_agent(
    question: str,
    provider: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    active_actor: str | None = None,
    active_action: str | None = None,
    active_conditions: list[str] | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Strictly grounded Graph-RAG verifier with 2-layer guardrails and 4-intent Cypher routing."""
    overview = get_graph_overview(db_path)
    facets = overview["facets"]
    clauses_by_id = {n["id"]: n for n in overview["nodes"] if n["type"] == "Clause"}
    q_clean = question.strip()
    q_low = q_clean.lower()

    active_followup = bool(
        active_actor
        and active_action
        and any(w in q_low for w in ("fix", "solve", "resolve", "this", "why", "explain", "conflict", "denied", "allow", "missing"))
    )

    # Layer 1: Deterministic topical guardrail (refuses "2+2", jokes, casual chatter with 0 LLM tokens).
    if not is_in_scope(q_clean, overview, active_followup=active_followup):
        return {
            "status": "REFUSED_OUT_OF_SCOPE",
            "mode": "refused_out_of_scope",
            "intent": "out_of_scope",
            "provider": "guardrail",
            "model": None,
            "question": question,
            "inferred_scenario": None,
            "answer": OUT_OF_SCOPE_ANSWER,
            "resolution_steps": [],
            "proof_rules": [],
            "cypher": None,
            "vector_matches": [],
            "cited_clauses": [],
            "quotes": [],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": None,
            "suggestions": [
                "Can a contractor export EU customer PII with manager approval?",
                "Why was SEC-2.4 overridden?",
                "Are there any conflicting SLA rules or loops?",
                "What breaks if GDPR-Art28 changes?",
            ],
        }

    vector_hits = vector_search_clauses(question, top_k=5, db_path=db_path)
    det_intent, det_params = _route_intent_deterministically(
        question,
        overview,
        clauses_by_id,
        vector_hits,
        active_actor=active_actor,
        active_action=active_action,
        active_conditions=active_conditions,
        active_followup=active_followup,
    )

    # Graceful "No Clause Found" gate for policy-phrased prompts whose topic isn't in loaded documents.
    if not _has_domain_or_lexical_match(q_clean, overview, intent=det_intent, active_followup=active_followup):
        docs_count = int(overview.get("stats", {}).get("documents", 0))
        clauses_count = int(overview.get("stats", {}).get("clauses", 0))
        return {
            "status": "NO_CLAUSE_FOUND",
            "mode": "no_clause_found",
            "intent": "no_clause_found",
            "provider": "relate",
            "model": None,
            "question": question,
            "inferred_scenario": None,
            "answer": f"No clauses in the loaded policies.rl store govern \"{q_clean}\" (checked {docs_count} documents, {clauses_count} rules).",
            "resolution_steps": [],
            "proof_rules": [],
            "cypher": None,
            "vector_matches": [],
            "cited_clauses": [],
            "quotes": [],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": None,
        }

    chosen_provider, resolved_key, chosen_model, base_url = resolve_llm_config(provider, api_key, model)

    if not resolved_key:
        plan_out = _execute_intent_plan(question, det_intent, det_params, overview, clauses_by_id, vector_hits, db_path)
        return {
            "status": "OK_DETERMINISTIC",
            "mode": "deterministic_no_key",
            "intent": plan_out["intent"],
            "provider": chosen_provider,
            "model": None,
            "question": question,
            "inferred_scenario": plan_out["inferred_scenario"],
            "answer": plan_out["answer"],
            "resolution_steps": plan_out["resolution_steps"],
            "proof_rules": plan_out["proof_rules"],
            "cypher": plan_out["cypher"],
            "latency_ms": plan_out.get("latency_ms", 0),
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": plan_out["cited_clauses"],
            "quotes": plan_out["quotes"],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": plan_out["graph_result"],
            "note": "Zero-key hybrid Relate Cypher verifier executed deterministically.",
        }

    def _caller(prompt_text: str, sys_prompt: str) -> str:
        return call_chat_completion(
            prompt_text,
            provider=chosen_provider,
            api_key=resolved_key,
            model=chosen_model,
            base_url=base_url,
            system_prompt=sys_prompt,
            timeout=3.0,
        )

    try:
        active_ctx = (
            {"actor": active_actor, "action": active_action, "conditions": active_conditions or []}
            if active_actor and active_action
            else None
        )
        route_prompt = (
            f"Schema Entities -> Actors: {facets['actors']} | Actions: {facets['actions']} | "
            f"Conditions: {facets['conditions']} | Controls: {facets.get('controls', [])} | "
            f"ClauseIDs: {sorted(clauses_by_id.keys())}\n"
            f"Currently viewed scenario: {json.dumps(active_ctx)}\n"
            f"Question: {question}\n\n"
            "Classify into ONE JSON object:\n"
            '- {"intent": "evaluate_rule", "actor": "...", "action": "...", "conditions": [...]}\n'
            '- {"intent": "trace_override", "clause_id": "..."}\n'
            '- {"intent": "scan_conflicts"}\n'
            '- {"intent": "blast_radius", "control_code": "..."}\n'
            '- {"intent": "out_of_scope"}'
        )
        routed = extract_json_block(_caller(route_prompt, SYSTEM_PROMPT))
        intent = str(routed.get("intent") or det_intent)

        if intent == "out_of_scope":
            return {
                "status": "REFUSED_OUT_OF_SCOPE",
                "mode": "refused_out_of_scope",
                "intent": "out_of_scope",
                "provider": chosen_provider,
                "model": chosen_model,
                "question": question,
                "inferred_scenario": None,
                "answer": OUT_OF_SCOPE_ANSWER,
                "resolution_steps": [],
                "proof_rules": [],
                "cypher": None,
                "vector_matches": [],
                "cited_clauses": [],
                "quotes": [],
                "citations_verified": True,
                "quotes_verified": True,
                "graph_result": None,
            }

        plan_out = _execute_intent_plan(question, intent, routed, overview, clauses_by_id, vector_hits, db_path)

        synth_prompt = (
            f"USER_QUESTION: {question}\n"
            f"INTENT: {plan_out['intent']}\n\n"
            f"GRAPH_EVIDENCE:\n{json.dumps(plan_out['evidence'], indent=2)}\n\n"
            "Write a concise, varied 2-3 sentence answer grounded strictly in GRAPH_EVIDENCE. "
            "Cite exact [ClauseID | file:line] and include at least one verbatim substring quote.\n"
            'Return ONLY JSON: {"answer": "...", "cited_clauses": ["..."], "quotes": ["..."]}'
        )
        synth = extract_json_block(_caller(synth_prompt, SYSTEM_PROMPT))
        cited = synth.get("cited_clauses") or plan_out["cited_clauses"]
        quotes = synth.get("quotes") or plan_out["quotes"]

        citations_verified = bool(cited) and all(cid in clauses_by_id for cid in cited)
        all_texts = " ".join(c["text"] for c in clauses_by_id.values())
        quotes_verified = bool(quotes) and all(q and (q in all_texts) for q in quotes)

        return {
            "status": "OK_GROUNDED_LLM",
            "mode": "byo_key_agent",
            "intent": plan_out["intent"],
            "provider": chosen_provider,
            "model": chosen_model,
            "question": question,
            "inferred_scenario": plan_out["inferred_scenario"],
            "answer": synth.get("answer") or plan_out["answer"],
            "resolution_steps": plan_out["resolution_steps"],
            "proof_rules": plan_out["proof_rules"],
            "cypher": plan_out["cypher"],
            "latency_ms": plan_out.get("latency_ms", 0),
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": cited,
            "quotes": quotes,
            "citations_verified": citations_verified,
            "quotes_verified": quotes_verified,
            "graph_result": plan_out["graph_result"],
        }
    except Exception as exc:
        plan_out = _execute_intent_plan(question, det_intent, det_params, overview, clauses_by_id, vector_hits, db_path)
        return {
            "status": "OK_DETERMINISTIC",
            "mode": "deterministic_fallback",
            "intent": plan_out["intent"],
            "provider": chosen_provider,
            "model": chosen_model,
            "question": question,
            "inferred_scenario": plan_out["inferred_scenario"],
            "answer": plan_out["answer"],
            "resolution_steps": plan_out["resolution_steps"],
            "proof_rules": plan_out["proof_rules"],
            "cypher": plan_out["cypher"],
            "latency_ms": plan_out.get("latency_ms", 0),
            "vector_matches": vector_hits.get("top_hits", [])[:3],
            "cited_clauses": plan_out["cited_clauses"],
            "quotes": plan_out["quotes"],
            "citations_verified": True,
            "quotes_verified": True,
            "graph_result": plan_out["graph_result"],
            "note": f"LLM endpoint unavailable ({type(exc).__name__}); answered deterministically via Relate Cypher.",
        }
